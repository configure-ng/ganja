"""Songs as files to hand to someone else, and taking in the files they hand over.

A karaoke song is one file that holds everything (karaoke_file.py), so a song is
shared as that file and the library as a ZIP of them. A song of several files (an
MP3 with its CDG, a video with its subtitles) travels as a ZIP of its own.
"""

import io
import logging
import os
import shutil
import zipfile
import zlib
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from ganja.lib.library_scanner import extract_youtube_id
from ganja.lib.metadata_parser import sanitize_filename
from ganja.lib.song_list import SongList
from ganja.lib.song_manager import COMPANION_EXTENSIONS

# An MP3 is only a song together with its CDG, so it has to come in a ZIP.
UPLOAD_EXTENSIONS = SongList.VALID_EXTENSIONS - {".mp3"}

# The library scan passes this ending by, so it never sees a half-written song.
PART = ".part"

_CHUNK = 256 * 1024


class SharedFileError(ValueError):
    """Why a file could not be taken in: it holds no songs, say, or is damaged."""


@dataclass
class TakenIn:
    """What came of a file: the songs now in the library, and the names of those
    left out because the library had them."""

    added: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


# --- Handing over ---


class _Outbox(io.RawIOBase):
    """Where a ZIP is written to when it is sent as it is made. It cannot seek,
    which tells ZipFile to put each file's checksum after it."""

    def __init__(self) -> None:
        super().__init__()
        self._written: list[bytes] = []

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        self._written.append(bytes(data))
        return len(data)

    def take(self) -> bytes:
        data = b"".join(self._written)
        self._written.clear()
        return data


def zip_files(files: Iterable[tuple[str, str]]) -> Iterator[bytes]:
    """A ZIP of (path, name in the ZIP) pairs, a piece at a time: a library can be
    larger than the disk space or memory left. Nothing is compressed, as media
    hardly shrinks. A file gone since it was listed is left out."""
    out = _Outbox()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as archive:
        for path, name in files:
            # A name that is not valid Unicode cannot be written to a ZIP.
            name = name.encode("utf-8", "replace").decode()
            try:
                source = open(path, "rb")
            except OSError as e:
                logging.warning(f"Export: left out {path}: {e}")
                continue
            with source:
                entry = zipfile.ZipInfo.from_file(path, name, strict_timestamps=False)
                with archive.open(entry, "w") as target:
                    while chunk := source.read(_CHUNK):
                        target.write(chunk)
                        yield out.take()
    yield out.take()


# --- Taking in ---


def take_in(upload: str, name: str, library: str, videos: set[str]) -> Iterator[TakenIn]:
    """Move an uploaded song, or the songs in an uploaded ZIP, into the library
    folder. Yields what came of each song, so those before a failure count.

    ``name`` is what the file was called, and ``videos`` the ids of the
    YouTube videos in the library. Nothing in the library is ever written over.
    """
    name = sanitize_filename(name)
    extension = _extension(name)
    if extension not in UPLOAD_EXTENSIONS:
        raise SharedFileError("it is not a song")
    if extension == ".zip":
        try:
            with zipfile.ZipFile(upload) as archive:
                if not _is_one_song(archive):
                    yield from _unpack(archive, library, videos)
                    return
        except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError) as e:
            raise SharedFileError(f"it is damaged ({e})") from e
    target = os.path.join(library, name)
    if _is_known([target], videos):
        yield TakenIn(skipped=[name])
        return
    os.replace(upload, target)
    yield TakenIn(added=[target])


def _extension(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def _is_one_song(archive: zipfile.ZipFile) -> bool:
    """Whether a ZIP is itself a song to play: an MP3 and its CDG, in no folder."""
    media = [n for n in archive.namelist() if _is_song_part(n)]
    return sorted(map(_extension, media)) == [".cdg", ".mp3"] and not any("/" in n for n in media)


def _is_song_part(name: str) -> bool:
    # macOS adds a "._" file of its own for each file it zips.
    if name.rsplit("/", 1)[-1].startswith("._"):
        return False
    return _extension(name) in SongList.VALID_EXTENSIONS | COMPANION_EXTENSIONS


def _is_known(targets: list[str], videos: set[str]) -> bool:
    return any(os.path.exists(t) or extract_youtube_id(t) in videos for t in targets)


def _path_in(library: str, name: str) -> str | None:
    """Where a file in a ZIP goes, keeping its folders; None if the name leads
    out of the library."""
    parts = [sanitize_filename(part) for part in name.split("/") if part]
    if any(part in ("", ".", "..") for part in parts):
        return None
    return os.path.join(library, *parts)


def _unpack(archive: zipfile.ZipFile, library: str, videos: set[str]) -> Iterator[TakenIn]:
    # The files of a song share their name but for the extension.
    songs: dict[str, dict[str, zipfile.ZipInfo]] = defaultdict(dict)
    for entry in archive.infolist():
        if entry.is_dir() or not _is_song_part(entry.filename):
            continue
        target = _path_in(library, entry.filename)
        if target:
            songs[os.path.splitext(target)[0].lower()][target] = entry
    found = False
    for files in songs.values():
        # Companions first, so a scan passing by sees a song only once it is whole.
        targets = sorted(files, key=lambda t: _extension(t) in SongList.VALID_EXTENSIONS)
        if _extension(targets[-1]) not in SongList.VALID_EXTENSIONS:
            continue
        found = True
        if _is_known(targets, videos):
            yield TakenIn(skipped=[os.path.basename(targets[-1])])
            continue
        for target in targets:
            _extract(archive, files[target], target)
        yield TakenIn(added=[t for t in targets if _extension(t) in SongList.VALID_EXTENSIONS])
    if not found:
        raise SharedFileError("there are no songs in it")


def _extract(archive: zipfile.ZipFile, entry: zipfile.ZipInfo, target: str) -> None:
    os.makedirs(os.path.dirname(target), exist_ok=True)
    part = target + PART
    try:
        with archive.open(entry) as source, open(part, "wb") as out:
            shutil.copyfileobj(source, out, _CHUNK)
        os.replace(part, target)
    finally:
        if os.path.exists(part):
            os.remove(part)
