"""Tests for karaoke files: a real MP4 written and read back, and kept in step with the library."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import ffmpeg
import pytest

from ganja.lib import karaoke_file
from ganja.lib.events import EventSystem
from ganja.lib.karaoke_database import KaraokeDatabase
from ganja.lib.karaoke_file import Contents
from ganja.lib.karaoke_files import KaraokeFiles

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")

LYRICS = {
    "japanese": False,
    "lines": [
        {
            "t": 1.0,
            "end": 2.0,
            "text": "Hello big world",
            # Timed in pieces that are not the words between the spaces.
            "words": [[1.0, 1.2, "Hel"], [1.2, 1.4, "lo"], [1.5, 2.0, "big world"]],
        },
        {"t": 2.5, "text": "Bye"},
    ],
}
CHART = {"version": 2, "source": "generated", "notes": [[1.0, 0.4, 60.25], [1.5, 0.5, 63.9]]}


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


def _tone(path, hz):
    _ffmpeg("-f", "lavfi", "-t", 3, "-i", f"sine={hz}", "-ac", 2, "-c:a", "aac", path)


@pytest.fixture
def song(tmp_path):
    """A music video and its separated audio."""
    path = tmp_path / "Song---abcdefghijk.mp4"
    video = ["-f", "lavfi", "-t", 3, "-i", "color=s=64x64:r=5"]
    _ffmpeg(*video, "-f", "lavfi", "-t", 3, "-i", "sine=300", "-c:a", "aac", path)
    files = tmp_path / "files"
    files.mkdir()
    _tone(files / karaoke_file.VOCALS_FILE, 500)
    _tone(files / karaoke_file.KARAOKE_FILE, 700)
    return str(path)


def _contents(**changes):
    return Contents(
        **{
            "title": "Song",
            "artist": "Singer",
            "status": "ready",
            "lyrics": LYRICS,
            "lyrics_offset": 0.5,
            "chart": CHART,
            **changes,
        }
    )


def _packed(song, contents=None):
    out = song + ".part"
    loose = karaoke_file.loose_stems(Path(song).parent / "files")
    karaoke_file.pack(song, *loose, contents or _contents(), out)
    shutil.move(out, song)
    return song


def _samples(path, stream):
    cmd = ["ffmpeg", "-v", "error", "-i", path, "-map", f"0:{stream}", "-f", "s16le", "-"]
    return subprocess.run([str(c) for c in cmd], capture_output=True, check=True).stdout


def test_a_song_and_its_stems_go_into_one_file_untouched(song):
    files = Path(song).parent / "files"
    tracks = [(song, 0), (files / "karaoke.m4a", 3), (files / "vocals.m4a", 4)]
    before = [_samples(path, "a:0") for path, _ in tracks]

    _packed(song)

    assert [_samples(song, f"a:{track}") for _, track in tracks] == before
    kinds = [s["codec_type"] for s in ffmpeg.probe(song)["streams"]]
    assert kinds == ["audio"] * 5 + ["video"]
    on = [s["disposition"]["default"] for s in ffmpeg.probe(song)["streams"][:5]]
    assert on == [1, 0, 0, 0, 0]


def test_a_files_contents_and_stems_read_back(song):
    assert karaoke_file.read(song) is None and karaoke_file.stem_names(song) == ()

    _packed(song)

    assert karaoke_file.read(song) == _contents()
    assert karaoke_file.stem_names(song) == ("drums", "bass", "other", "vocals")
    stems = karaoke_file.find_stems(song, Path("/nowhere"))
    assert stems.vocals == (song, "a:4") and stems.music[-1] == (song, "a:3")


def test_the_lyrics_are_readable_by_other_players(song):
    kara = karaoke_file._json_tag(karaoke_file._tags(_packed(song)), "----:com.stems:kara")

    first, last = kara["lines"]
    # In the file's own time, with one timing per word between spaces.
    assert (first["start"], first["end"]) == (1.5, 2.5)
    assert first["words"]["timings"] == [[0.0, 0.4], [0.5, 1.0], [0.5, 1.0]]
    assert last == {"start": 3.0, "end": 8.0, "text": "Bye"}


def test_the_melody_is_readable_by_other_players(song):
    pitch = bytes(karaoke_file._tags(_packed(song))["----:com.stems:vpch"][0])

    frames = pitch[9:]
    assert pitch[:9] == bytes([1, 0, 0, 0, 25, 0, 0, 0, len(frames) // 2])
    assert frames[2 * 30] == 0  # 1.2 s: not singing yet
    assert (frames[2 * 40], frames[2 * 40 + 1]) == (60, 25)  # 1.6 s
    assert (frames[2 * 55], frames[2 * 55 + 1]) == (64, 256 - 10)  # 2.2 s


def test_new_contents_leave_the_audio_and_stems_alone(song):
    _packed(song)
    audio = _samples(song, "a:4")

    karaoke_file.retag(song, _contents(chart=None, lyrics_offset=0.0), song + ".part")

    shutil.move(song + ".part", song)
    assert karaoke_file.read(song) == _contents(chart=None, lyrics_offset=0.0)
    assert _samples(song, "a:4") == audio and len(karaoke_file.stem_names(song)) == 4


def test_a_song_with_two_audio_tracks_is_not_packed(song, tmp_path):
    two = tmp_path / "Two.mp4"
    _ffmpeg("-i", song, "-map", "0:a", "-map", "0:a", "-map", "0:v", "-c", "copy", two)
    loose = karaoke_file.loose_stems(tmp_path / "files")
    with pytest.raises(ValueError):
        karaoke_file.pack(str(two), *loose, _contents(), str(two) + ".part")


# --- Kept in step with the library ---


class _Library:
    def __init__(self, tmp_path, song):
        self.db = KaraokeDatabase(str(tmp_path / f"{len(list(tmp_path.glob('*.db')))}.db"))
        self.events = EventSystem()
        self.busy = False
        self.playing = None
        self.song = song
        self.db.insert_songs([{"file_path": song, "youtube_id": None, "format": "mp4"}])
        self.files = KaraokeFiles(
            db=self.db,
            events=self.events,
            display_name=lambda path: "Song",
            get_now_playing=lambda: self.playing,
            is_busy=lambda path: self.busy,
            files_dir=lambda song_id: str(tmp_path / "files"),
            spawn=lambda f: f(),
            run=lambda f, *args: f(*args),
        )

    def process(self):
        self.db.set_karaoke(self.song)
        self.db.set_processing_status(self.song, "ready")
        self.db.set_lyrics(self.song, json.dumps(LYRICS), 0.5)
        self.db.set_chart(self.song, json.dumps(CHART), "found")
        self.events.emit("song_processed", self.song)


def test_a_processed_song_becomes_one_file(tmp_path, song):
    library = _Library(tmp_path, song)
    library.process()

    assert karaoke_file.read(song) == _contents(artist=None)
    assert list((tmp_path / "files").iterdir()) == []
    assert not list(tmp_path.glob("*.part"))


def test_lyrics_moved_during_a_song_are_kept_in_its_file(tmp_path, song):
    library = _Library(tmp_path, song)
    library.process()
    library.playing = song
    library.events.emit("playback_started")
    library.db.set_lyrics_display(song, "on", 1.5)

    library.playing = None
    library.events.emit("song_ended", "complete")

    assert karaoke_file.read(song).lyrics_offset == 1.5


def test_a_song_still_being_processed_is_left_alone(tmp_path, song):
    library = _Library(tmp_path, song)
    library.busy = True
    library.process()
    assert karaoke_file.read(song) is None and (tmp_path / "files" / "vocals.m4a").exists()


def test_a_failed_write_leaves_the_song_and_its_stems(tmp_path, song, monkeypatch):
    before = Path(song).read_bytes()
    library = _Library(tmp_path, song)

    def fail(*args):
        raise RuntimeError("the disk is full")

    monkeypatch.setattr(karaoke_file, "_verify", fail)
    library.process()

    assert Path(song).read_bytes() == before
    assert (tmp_path / "files" / "vocals.m4a").exists() and not list(tmp_path.glob("*.part"))
    assert library.files.failed == {song}

    monkeypatch.undo()
    library.files.request(song)
    assert not library.files.failed and karaoke_file.read(song)


def test_a_song_renamed_while_it_was_written_is_saved_under_its_new_name(
    tmp_path, song, monkeypatch
):
    library = _Library(tmp_path, song)
    renamed = str(tmp_path / "Renamed.mp4")
    pack = karaoke_file.pack

    def pack_then_rename(*args):
        pack(*args)
        if Path(song).exists():
            Path(song).rename(renamed)
            library.db.update_path(song, renamed)
            library.events.emit("song_path_changed", song, renamed)

    monkeypatch.setattr(karaoke_file, "pack", pack_then_rename)
    library.process()

    assert karaoke_file.read(renamed) and not Path(song).exists()


def test_a_song_deleted_while_it_was_written_does_not_come_back(tmp_path, song, monkeypatch):
    library = _Library(tmp_path, song)
    pack = karaoke_file.pack

    def pack_then_delete(*args):
        pack(*args)
        Path(song).unlink()
        library.db.delete_by_path(song)

    monkeypatch.setattr(karaoke_file, "pack", pack_then_delete)
    library.process()

    assert not list(tmp_path.glob("Song*"))


def test_a_file_brings_its_karaoke_track_to_another_library(tmp_path, song):
    _packed(song)
    other = _Library(tmp_path, song)

    assert other.files.adopt([song]) == 1

    assert other.db.is_karaoke(song) and other.db.get_processing_status(song) == "ready"
    row = other.db.get_lyrics(song)
    assert json.loads(row["lyrics"]) == LYRICS
    assert (row["offset"], row["mode"]) == (0.5, "on")
    assert json.loads(other.db.get_chart(song)["chart"]) == CHART


def test_a_file_from_before_the_rename_still_brings_its_chart(tmp_path, song):
    _packed(song)
    file = karaoke_file.MP4(song)
    file.tags["----:com.pikaraoke:song"] = file.tags.pop("----:com.ganja:song")
    file.save()
    other = _Library(tmp_path, song)

    assert other.files.adopt([song]) == 1

    assert json.loads(other.db.get_chart(song)["chart"]) == CHART


def test_a_file_from_another_player_brings_its_lyrics(tmp_path, song):
    _packed(song)
    file = karaoke_file.MP4(song)
    del file.tags["----:com.ganja:song"]
    file.save()
    other = _Library(tmp_path, song)

    assert other.files.adopt([song]) == 1

    first = json.loads(other.db.get_lyrics(song)["lyrics"])["lines"][0]
    assert (first["t"], first["text"]) == (1.5, "Hello big world")
    assert first["words"][0] == [1.5, 1.9, "Hello"]
    assert other.db.get_chart(song)["status"] is None  # made here, from its vocals


def test_a_file_without_lyrics_is_not_done_yet(tmp_path, song):
    _packed(song)
    contents = karaoke_file.read(song)
    contents.lyrics = None
    karaoke_file.retag(song, contents, song + ".part")
    os.replace(song + ".part", song)
    other = _Library(tmp_path, song)

    other.files.adopt([song])

    assert other.db.get_processing_status(song) is None


def test_an_ordinary_video_is_not_adopted(tmp_path, song):
    library = _Library(tmp_path, song)
    assert library.files.adopt([song]) == 0 and not library.db.is_karaoke(song)
