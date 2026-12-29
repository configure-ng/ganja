"""Tests for the recordings of singing a singer may choose to save."""

import os
from types import SimpleNamespace

import numpy as np
import pytest

from ganja.lib import recordings
from ganja.lib.events import EventSystem
from ganja.lib.recordings import Moment, Recordings

RATE = 48000


class _Night:
    """Recordings over a fake song and a fake history."""

    def __init__(self, tmp_path, monkeypatch):
        self.events = EventSystem()
        self.singing = ["mic"]
        self.on_record = {1, 2, 3}
        self.commands = []
        self.saved = tmp_path / "recordings"
        monkeypatch.setattr(
            recordings, "FileResolver", lambda path: SimpleNamespace(file_path=path, stream_uid="u")
        )
        monkeypatch.setattr(recordings.subprocess, "run", self._ffmpeg)
        self.recordings = Recordings(
            events=self.events,
            directory=str(self.saved),
            get_song=lambda: ("/songs/a.mp4", "A Song"),
            get_singing_mics=lambda: self.singing,
            get_stems=lambda path: None,
            get_avsync=lambda: 0,
            plays_on_record=lambda ids: self.on_record & set(ids),
        )

    def _ffmpeg(self, command, **_kwargs):
        self.commands.append(command)
        # The output comes last, but for -y.
        with open(command[-2], "wb") as f:
            f.write(b"m4a")
        return SimpleNamespace(returncode=0, stderr=b"")

    def hear(self, start, seconds, tempo=1.0, key=0, mic="mic"):
        """A mic singing on from a moment of the song, in tenths of a second."""
        for i in range(round(seconds * 10)):
            pcm = np.full(RATE // 10, 3000, np.int16).tobytes()
            self.recordings.hear(mic, pcm, RATE, Moment(start + i * tempo / 10, tempo, key))

    def sing(self, play_id):
        self.events.emit("playback_started")
        self.hear(0, 2)
        self.events.emit("play_finished", play_id)


@pytest.fixture
def night(tmp_path, monkeypatch):
    return _Night(tmp_path, monkeypatch)


def test_nothing_is_kept_unless_asked_for(night):
    night.sing(1)

    assert night.recordings.offer() == {"play_id": 1, "title": "A Song", "saved": False}
    assert not night.saved.exists()

    assert night.recordings.save(1)
    assert night.recordings.offer()["saved"]
    assert night.recordings.path(1) == str(night.saved / "1.m4a")


def test_only_the_last_song_can_be_saved_and_the_one_before_is_gone(night):
    night.sing(1)
    folder = night.recordings._last._folder
    night.sing(2)

    assert not night.recordings.save(1)
    assert not os.path.exists(folder)
    assert night.recordings.save(2)


def test_a_song_nobody_sang_leaves_the_last_offer_standing(night):
    night.sing(1)
    night.singing = []
    night.sing(2)

    assert night.recordings.offer()["play_id"] == 1


def test_the_music_follows_each_change_of_key_and_tempo(night):
    night.events.emit("playback_started")
    night.hear(0, 2)
    night.hear(2, 2, key=3)
    night.hear(4, 2, tempo=0.8, key=3)

    stretches = night.recordings._current.stretches
    assert [(s.tempo, s.key) for s in stretches] == [(1.0, 0), (1.0, 3), (0.8, 3)]
    assert [s.start for s in stretches] == pytest.approx([0, 2, 4])
    assert sum(s.duration for s in stretches) == pytest.approx(6)
    night.events.emit("play_finished", 1)
    (voice,) = night.recordings._last.voices.values()
    assert os.path.getsize(voice.path) == 6 * RATE * 2


def test_a_mic_switched_on_late_comes_in_at_its_moment(night):
    night.events.emit("playback_started")
    night.hear(0, 3)
    night.hear(2, 1, mic="late")

    voice = night.recordings._current.voices["late"]
    night.recordings._current.close()
    samples = np.fromfile(voice.path, np.int16)
    assert not samples[: 2 * RATE].any() and samples[2 * RATE :].all()


def test_a_song_started_over_is_recorded_from_the_top(night):
    night.events.emit("playback_started")
    night.hear(0, 8)
    night.hear(0, 2)

    assert [(s.start, s.end) for s in night.recordings._current.stretches] == [
        pytest.approx((0, 2))
    ]


def test_a_failed_save_leaves_nothing_behind(night, monkeypatch):
    night.sing(1)
    monkeypatch.setattr(
        recordings.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stderr=b"no")
    )

    assert not night.recordings.save(1)
    assert not list(night.saved.iterdir())
    assert night.recordings.offer()["saved"] is False


def test_a_recording_goes_with_its_play(night):
    night.sing(1)
    night.recordings.save(1)
    night.sing(2)
    night.recordings.save(2)

    night.on_record = {2}
    night.events.emit("plays_deleted")
    assert (night.recordings.path(1), night.recordings.offer()["play_id"]) == (None, 2)

    night.on_record = set()
    night.events.emit("plays_deleted")
    assert night.recordings.path(2) is None and night.recordings.offer() is None


def test_every_voice_is_brought_to_the_same_level(night):
    night.events.emit("playback_started")
    night.hear(0, 2)
    night.events.emit("play_finished", 1)
    (voice,) = night.recordings._last.voices.values()

    assert voice.gain() * 3000 / 32768 == pytest.approx(recordings._VOICE_LEVEL, rel=0.01)
