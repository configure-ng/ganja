"""One file holding everything a karaoke track needs: audio, lyrics and notes.

An MP4 in the open Stems format, which DJ software (Traktor, Mixxx) reads, with
the karaoke tags of the open source player Loukai:
https://github.com/monteslu/loukai/blob/main/docs/m4a_format.md

- audio 1 is the song as it was, so any player plays the file as an ordinary song;
  audio 2-5 are its stems: drums and bass (silent, the format asks for four),
  the music without its lead vocals, and the lead vocals
- the song's video, if it had one, comes last
- ``kara`` holds the lyrics timed by word, ``vpch`` the melody's pitch
- ``com.ganja:song`` holds both as this app stores them, with what the other
  two have no room for: furigana, romaji, the notes as cut

The database is an index of these files: one put in the song folder of another
Ganja brings its lyrics, notes and tracks along (karaoke_files.py).
"""

import json
import logging
import os
import re
import shutil
import struct
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import ffmpeg
from mutagen.mp4 import MP4, AtomDataType, MP4FreeForm, MP4StreamInfoError

from ganja.lib import chart

VOCALS_FILE = "vocals.m4a"
KARAOKE_FILE = "karaoke.m4a"

_SONG_TAG = "----:com.ganja:song"
# What files made before the app was renamed carry instead.
_OLD_SONG_TAG = "----:com.pikaraoke:song"
_KARA_TAG = "----:com.stems:kara"
_PITCH_TAG = "----:com.stems:vpch"
_VERSION = 1

# The four stems the format asks for, in its order, and their colours in DJ software.
_STEMS = (("drums", "#FF0000"), ("bass", "#00FF00"), ("other", "#0000FF"), ("vocals", "#FFFF00"))
# Players may squash the stems' mix as a mastering step; ours add up to the song already.
_NO_MASTERING = {
    "compressor": {
        "enabled": False,
        "input_gain": 0.0,
        "output_gain": 0.0,
        "threshold": 0.0,
        "dry_wet": 0,
        "attack": 0.003,
        "release": 0.3,
        "ratio": 1.0,
        "hp_cutoff": 20,
    },
    "limiter": {"enabled": False, "threshold": 0.0, "ceiling": 0.0, "release": 0.05},
}
# Pitch is written this many times a second.
_PITCH_RATE = 25
# How long a line with nothing after it is shown, when its end is not known.
_LAST_LINE_S = 5.0
# How far the written file's length may be from the song's.
_LENGTH_TOLERANCE_S = 1.0
# Far longer than writing a song takes, even on a small computer.
_PACK_TIMEOUT_S = 1800


@dataclass(frozen=True)
class Stems:
    """Where a song's separated audio is, as (file, ffmpeg stream) pairs."""

    music: tuple[tuple[str, str], ...]
    vocals: tuple[str, str]


@dataclass
class Contents:
    """What a karaoke file says about its song, besides the audio."""

    title: str
    artist: str | None = None
    # How the karaoke pipeline left it: "ready" or "instrumental".
    status: str | None = None
    # As the database stores them (lyrics.py, chart.py).
    lyrics: dict | None = None
    lyrics_offset: float = 0.0
    chart: dict | None = None
    original_url: str | None = None


def loose_stems(files_dir: Path) -> tuple[Path, Path] | None:
    """A song's (vocals, karaoke track) not yet put into its file, if any."""
    vocals, karaoke = files_dir / VOCALS_FILE, files_dir / KARAOKE_FILE
    return (vocals, karaoke) if vocals.is_file() and karaoke.is_file() else None


def find_stems(song_path: str, files_dir: Path) -> Stems | None:
    """A song's separated audio: inside its file, or beside it until it is packed."""
    names = stem_names(song_path)
    if names:
        sung = [i for i, name in enumerate(names) if re.search("vo[cx]", name, re.I)]
        vocals = sung[0] if sung else len(names) - 1
        streams = [(song_path, f"a:{i + 1}") for i in range(len(names))]
        return Stems(tuple(s for i, s in enumerate(streams) if i != vocals), streams[vocals])
    loose = loose_stems(files_dir)
    if loose is None:
        return None
    return Stems(((str(loose[1]), "a:0"),), (str(loose[0]), "a:0"))


# --- Reading ---


def stem_names(path: str) -> tuple[str, ...]:
    """The names of the stems in a Stems file, in track order; none for any other."""
    try:
        stat = os.stat(path)
    except OSError:
        return ()
    return _stem_names(path, stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=256)
def _stem_names(path: str, _mtime: int, _size: int) -> tuple[str, ...]:
    try:
        with open(path, "rb") as f:
            _, moov = _read_moov(f)
        udta = next((body for kind, body in _boxes(moov) if kind == b"udta"), b"")
        stem = next((body for kind, body in _boxes(udta) if kind == b"stem"), None)
        return tuple(str(s["name"]) for s in json.loads(stem)["stems"]) if stem else ()
    except (OSError, ValueError, KeyError, TypeError, struct.error) as e:
        logging.debug(f"No stems read from {path}: {e}")
        return ()


def _tags(path: str) -> dict:
    try:
        return MP4(path).tags or {}
    except (MP4StreamInfoError, OSError, ValueError) as e:
        logging.warning(f"Cannot read the tags of {path}: {e}")
        return {}


def _json_tag(tags: dict, name: str) -> dict | None:
    try:
        value = json.loads(bytes(tags[name][0]))
    except (KeyError, IndexError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def read(path: str) -> Contents | None:
    """What a file made by this app holds, or None for any other file."""
    tags = _tags(path)
    song = _json_tag(tags, _SONG_TAG) or _json_tag(tags, _OLD_SONG_TAG)
    if song is None or song.get("version") != _VERSION:
        return None
    return Contents(
        title=str((tags.get("\xa9nam") or [""])[0]),
        artist=(tags.get("\xa9ART") or [None])[0],
        status=song.get("status"),
        lyrics=song.get("lyrics"),
        lyrics_offset=float(song.get("lyrics_offset") or 0.0),
        chart=song.get("chart"),
        original_url=song.get("original_url"),
    )


def read_kara_lines(path: str) -> list[dict] | None:
    """The lyrics of a file from another app: lines of "t", "end", "text" and
    "words", [start, end, word] each. None if it is no karaoke file."""
    kara = _json_tag(_tags(path), _KARA_TAG)
    if kara is None:
        return None
    try:
        shift = float((kara.get("timing") or {}).get("offset_sec") or 0.0)
        return [_line_from_kara(line, shift) for line in kara.get("lines") or []]
    except (AttributeError, KeyError, TypeError, ValueError) as e:
        logging.warning(f"Cannot read the lyrics in {path}: {e}")
        return []


def _line_from_kara(line: dict, shift: float) -> dict:
    start, text = float(line["start"]) + shift, str(line["text"])
    out = {"t": round(start, 3), "end": round(float(line["end"]) + shift, 3), "text": text}
    words, timings = text.split(), (line.get("words") or {}).get("timings") or []
    if words and len(words) == len(timings):
        out["words"] = [
            [round(start + float(a), 3), round(start + float(b), 3), word]
            for word, (a, b) in zip(words, timings)
        ]
    return out


# --- Writing ---


def pack(
    song_path: str,
    vocals: Path,
    karaoke: Path,
    contents: Contents,
    out: str,
    run: Callable = lambda f, *args: f(*args),
) -> None:
    """Write a song and its separated audio to one file; raises if that failed.

    ``run`` does the work on the file itself, which may be put on a thread: the
    ffmpeg steps may not, as gevent starts programs from its main loop only.
    """
    probe = ffmpeg.probe(song_path)
    kinds = [s["codec_type"] for s in probe["streams"]]
    if kinds.count("audio") != 1:
        raise ValueError(f"it has {kinds.count('audio')} audio tracks, not one")
    audio = next(s for s in probe["streams"] if s["codec_type"] == "audio")
    length = float(probe["format"]["duration"])
    silence = ["-f", "lavfi", "-t", str(length), "-i", "anullsrc=r=44100:cl=stereo"]
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    cmd += ["-i", song_path, *silence, "-i", str(karaoke), "-i", str(vocals)]
    for source in ("0:a:0", "1:a", "1:a", "2:a:0", "3:a:0", "0:v?"):
        cmd += ["-map", source]
    cmd += ["-map_metadata", "0", "-c", "copy", "-c:a:1", "aac", "-c:a:2", "aac"]
    if audio["codec_name"] != "aac":
        cmd += ["-c:a:0", "aac", "-b:a:0", "192k"]
    # Only the song itself is on: a player that knows no stems plays it alone.
    cmd += ["-disposition:a", "0", "-disposition:a:0", "default"]
    for i, (name, _) in enumerate(_STEMS, start=1):
        cmd += [f"-metadata:s:a:{i}", f"handler_name={name}"]
    done = subprocess.run([*cmd, "-f", "mp4", out], capture_output=True, timeout=_PACK_TIMEOUT_S)
    if done.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {done.stderr.decode('utf-8', 'replace')[-500:]}")
    run(_write_tags, out, contents)
    run(_add_stem_box, out)
    _verify(out, contents, length, kinds.count("video"))
    shutil.copystat(song_path, out)


def retag(song_path: str, contents: Contents, out: str) -> None:
    """Write a copy of a song's file with these contents, its audio untouched."""
    shutil.copy2(song_path, out)
    _write_tags(out, contents)
    if read(out) != contents:
        raise RuntimeError("the lyrics and notes did not read back")
    shutil.copystat(song_path, out)


def _verify(path: str, contents: Contents, length: float, videos: int) -> None:
    """Make sure a written file is whole: it is about to replace the song."""
    probe = ffmpeg.probe(path)
    kinds = [s["codec_type"] for s in probe["streams"]]
    if kinds.count("audio") != len(_STEMS) + 1 or kinds.count("video") != videos:
        raise RuntimeError(f"it came out with the wrong tracks: {kinds}")
    if abs(float(probe["format"]["duration"]) - length) > _LENGTH_TOLERANCE_S:
        raise RuntimeError(f"it came out {probe['format']['duration']} s long, not {length}")
    if read(path) != contents or len(stem_names(path)) != len(_STEMS):
        raise RuntimeError("what was written did not read back")


def _write_tags(path: str, contents: Contents) -> None:
    file = MP4(path)
    if file.tags is None:
        file.add_tags()
    tags = file.tags
    tags["\xa9nam"] = [contents.title]
    if contents.artist:
        tags["\xa9ART"] = [contents.artist]
    song = {
        "version": _VERSION,
        "status": contents.status,
        "lyrics": contents.lyrics,
        "lyrics_offset": contents.lyrics_offset,
        "chart": contents.chart,
        "original_url": contents.original_url,
    }
    tags[_SONG_TAG] = [_json_value(song)]
    tags.pop(_OLD_SONG_TAG, None)
    tags[_KARA_TAG] = [_json_value(_kara(contents))]
    pitch = _pitch_track(contents)
    if pitch:
        tags[_PITCH_TAG] = [MP4FreeForm(pitch, dataformat=AtomDataType.IMPLICIT)]
    else:
        tags.pop(_PITCH_TAG, None)
    file.save()


def _json_value(value: dict) -> MP4FreeForm:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return MP4FreeForm(text.encode(), dataformat=AtomDataType.UTF8)


def _kara(contents: Contents) -> dict:
    """The lyrics as Loukai's ``kara`` tag has them, in the file's own time."""
    shift = contents.lyrics_offset
    lines = contents.lyrics["lines"] if contents.lyrics else []
    out = []
    for i, line in enumerate(lines):
        if not line["text"].strip():
            continue
        following = lines[i + 1]["t"] if i + 1 < len(lines) else line["t"] + _LAST_LINE_S
        entry = {
            "start": round(line["t"] + shift, 3),
            "end": round(line.get("end", following) + shift, 3),
            "text": line["text"],
        }
        timings = _word_timings(line)
        if timings:
            entry["words"] = {"timings": timings}
        out.append(entry)
    return {"timing": {"offset_sec": 0}, "lines": out}


def _word_timings(line: dict) -> list[list[float]] | None:
    """[start, end] from the line's start for each word between spaces, which is
    how the format counts words; None if the timed words do not spell the line."""
    letters = [[start, end] for start, end, word in line.get("words") or [] for _ in _dense(word)]
    words = line["text"].split()
    if not letters or len(letters) != sum(len(word) for word in words):
        return None
    out, at = [], 0
    for word in words:
        sung = letters[at : at + len(word)]
        at += len(word)
        out.append([round(sung[0][0] - line["t"], 3), round(sung[-1][1] - line["t"], 3)])
    return out


def _dense(text: str) -> str:
    return "".join(text.split())


def _pitch_track(contents: Contents) -> bytes | None:
    """The notes as Loukai's ``vpch`` tag has pitch: a MIDI note and cents from
    it per frame, 0 where nothing is sung."""
    notes = chart.from_rows(contents.chart["notes"]) if contents.chart else []
    if not notes:
        return None
    frames = bytearray(2 * (int((notes[-1].end + contents.lyrics_offset) * _PITCH_RATE) + 1))
    for note in notes:
        nearest = round(note.pitch)
        pair = struct.pack(">Bb", max(0, min(127, nearest)), round((note.pitch - nearest) * 100))
        first = round((note.start + contents.lyrics_offset) * _PITCH_RATE)
        last = round((note.end + contents.lyrics_offset) * _PITCH_RATE)
        for i in range(max(0, first), min(last, len(frames) // 2)):
            frames[2 * i : 2 * i + 2] = pair
    return struct.pack(">BII", 1, _PITCH_RATE, len(frames) // 2) + bytes(frames)


# --- MP4 boxes: what mutagen has no way to write ---


def _boxes(data: bytes) -> Iterator[tuple[bytes, bytes]]:
    """The (type, contents) of the boxes in a box."""
    at = 0
    while at + 8 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, at)
        if size < 8:
            return
        yield kind, data[at + 8 : at + size]
        at += size


def _box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", len(body) + 8, kind) + body


def _read_moov(f) -> tuple[int, bytes]:
    """Where a file's moov box starts, and its contents."""
    at = 0
    while len(header := f.read(8)) == 8:
        size, kind = struct.unpack(">I4s", header)
        used = 8
        if size == 1:
            size, used = struct.unpack(">Q", f.read(8))[0], 16
        if kind == b"moov":
            return at, f.read(size - used)
        if size < used:
            break
        at += size
        f.seek(at)
    raise ValueError("not an MP4 with a moov box")


def _add_stem_box(path: str) -> None:
    """Add the box that names the stems, where the format wants it: moov/udta."""
    stems = [{"name": name, "color": color} for name, color in _STEMS]
    body = json.dumps({"version": 1, "mastering_dsp": _NO_MASTERING, "stems": stems}).encode()
    stem = _box(b"stem", body)
    with open(path, "r+b") as f:
        start, moov = _read_moov(f)
        if f.read(1):
            # The audio's positions are counted from the top of the file: only
            # with nothing behind it can moov grow without moving any.
            raise ValueError("moov is not at the end of the file")
        boxes = list(_boxes(moov))
        if not any(kind == b"udta" for kind, _ in boxes):
            boxes.append((b"udta", b""))
        boxes = [(kind, stem + b if kind == b"udta" else b) for kind, b in boxes]
        f.seek(start)
        f.write(_box(b"moov", b"".join(_box(kind, b) for kind, b in boxes)))
        f.truncate()
