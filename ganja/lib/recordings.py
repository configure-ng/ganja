"""Recordings of singing, kept only when someone asks for one.

What the mics hear is written to a temporary folder as a song plays. When the song
is over the recording can be saved, until the next one that was sung is over; left
alone, it is thrown away. A saved one is the music and the voices in one file, kept
under the id of its play, and goes when that play is deleted from the history.
"""

import logging
import os
import shutil
import subprocess
import tempfile
import threading
import weakref
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import BinaryIO

import numpy as np

from ganja.lib.events import EventSystem
from ganja.lib.ffmpeg import RecordedVoice, Stretch, build_recording_cmd
from ganja.lib.file_resolver import FileResolver, delete_stream_files
from ganja.lib.karaoke_file import Stems

# Sound of a mic that belongs this close to the end of what it has so far carries
# straight on from it: when it was sung is not known to the sample.
_CARRIES_ON_S = 0.1
# Song skipped by more than this parts the recording.
_JUMP_S = 0.5
# The song this far back is the song started over.
_STARTED_OVER_S = 3.0
# How loud a voice is made in a recording (RMS where it is sung, full scale = 1.0),
# and the most a quiet mic is turned up.
_VOICE_LEVEL = 0.13
_MOST_GAIN = 30.0
_RENDER_TIMEOUT_S = 600


@dataclass
class Moment:
    """Where in the song, how fast and in what key a piece of audio was sung."""

    position: float
    tempo: float
    key: int


class _Voice:
    """The sound of one mic, laid out in time as the recording will be."""

    def __init__(self, path: str, samplerate: int) -> None:
        self.path = path
        self.samplerate = samplerate
        self._file: BinaryIO = open(path, "wb")  # closed when its performance is over
        self._end = 0.0

    def write(self, pcm: bytes, at: float) -> None:
        if abs(at - self._end) < _CARRIES_ON_S:
            at = self._end
        self._file.seek(2 * int(round(max(0.0, at) * self.samplerate)))
        self._file.write(pcm)
        self._end = self._file.tell() / (2 * self.samplerate)

    def close(self) -> None:
        self._file.close()

    def gain(self) -> float:
        """What brings the voice to the level of every other."""
        samples = np.memmap(self.path, dtype=np.int16, mode="r")
        frame = self.samplerate // 20
        frames = samples[: len(samples) // frame * frame].reshape(-1, frame) / 32768
        levels = np.sqrt((frames**2).mean(axis=1))
        # The rests between the lines say nothing about how loud the voice is.
        sung = levels[levels > 0.25 * np.percentile(levels, 95)]
        return min(_MOST_GAIN, _VOICE_LEVEL / float(sung.mean())) if len(sung) else 1.0


class _Performance:
    """One song as it is sung: what each mic heard, and the stretches of song under it."""

    def __init__(self, song_path: str, title: str) -> None:
        self.song_path = song_path
        self.title = title
        self.play_id: int | None = None
        self.voices: dict[str, _Voice] = {}
        self.stretches: list[Stretch] = []
        self._folder = tempfile.mkdtemp(prefix="ganja-singing-")
        # Not before a save under way has let go of it.
        weakref.finalize(self, shutil.rmtree, self._folder, ignore_errors=True)

    @property
    def song_end(self) -> float:
        """How far the song has got."""
        return self.stretches[-1].end if self.stretches else 0.0

    def add(self, mic: str, pcm: bytes, samplerate: int, moment: Moment) -> None:
        length = len(pcm) / 2 / samplerate
        last = self.stretches[-1] if self.stretches else None
        if (
            last is None
            or (last.tempo, last.key) != (moment.tempo, moment.key)
            or moment.position > last.end + _JUMP_S
        ):
            start = max(0.0, moment.position)
            last = Stretch(start=start, end=start, tempo=moment.tempo, key=moment.key)
            self.stretches.append(last)
        before = sum(stretch.duration for stretch in self.stretches[:-1])
        voice = self.voices.get(mic)
        if voice is None:
            path = os.path.join(self._folder, f"{len(self.voices)}.s16")
            voice = self.voices[mic] = _Voice(path, samplerate)
        voice.write(pcm, before + (moment.position - last.start) / last.tempo)
        last.end = max(last.end, moment.position + length * last.tempo)

    def close(self) -> None:
        for voice in self.voices.values():
            voice.close()


class Recordings:
    """Takes down each performance, and saves the last one if asked to."""

    def __init__(
        self,
        events: EventSystem,
        directory: str,
        get_song: Callable[[], tuple[str | None, str | None]],
        get_singing_mics: Callable[[], list[str]],
        get_stems: Callable[[str], Stems | None],
        get_avsync: Callable[[], float],
        plays_on_record: Callable[[Collection[int]], set[int]],
    ) -> None:
        self._events = events
        self._directory = directory
        # The file and title of the song playing.
        self._get_song = get_song
        self._get_singing_mics = get_singing_mics
        # The parts of a song made karaoke; None for one that plays as it is.
        self._get_stems = get_stems
        self._get_avsync = get_avsync
        self._plays_on_record = plays_on_record
        self._current: _Performance | None = None
        self._last: _Performance | None = None
        self._saving = threading.Lock()
        events.on("playback_started", self._begin)
        events.on("play_finished", self.finish)
        events.on("plays_deleted", self._delete_orphans)

    def _begin(self) -> None:
        song_path, title = self._get_song()
        self._drop_current()
        if song_path:
            self._current = _Performance(song_path, title or "")

    def _drop_current(self) -> None:
        if self._current is not None:
            self._current.close()
            self._current = None

    def hear(self, mic: str, pcm: bytes, samplerate: int, moment: Moment) -> None:
        """Take down what a mic heard (mono int16) from this moment of the song on."""
        sung = self._current or self._last
        if sung is not None and moment.position < sung.song_end - _STARTED_OVER_S:
            self._begin()
        if self._current is not None:
            self._current.add(mic, pcm, samplerate, moment)

    def finish(self, play_id: int | None) -> None:
        """The song is over: offer its recording, if anyone sang, in place of the last."""
        done = self._current
        if done is None:
            return
        self._current = None
        done.close()
        singing = self._get_singing_mics()
        done.voices = {mic: voice for mic, voice in done.voices.items() if mic in singing}
        if play_id is None or not done.voices:
            return
        done.play_id = play_id
        self._last = done
        self._events.emit("now_playing_update")

    def offer(self) -> dict | None:
        """The performance that can be saved, and whether it has been; None if none can."""
        if self._last is None:
            return None
        play_id = self._last.play_id
        return {
            "play_id": play_id,
            "title": self._last.title,
            "saved": self.path(play_id) is not None,
        }

    def path(self, play_id: int) -> str | None:
        """The saved recording of a play, if it has one."""
        path = self._path(play_id)
        return path if os.path.isfile(path) else None

    def _path(self, play_id: int) -> str:
        return os.path.join(self._directory, f"{play_id}.m4a")

    def save(self, play_id: int) -> bool:
        """Mix and keep the last performance, if it is the one meant; whether it is kept."""
        with self._saving:
            if self.path(play_id):
                return True
            performance = self._last
            if performance is None or performance.play_id != play_id:
                return False
            os.makedirs(self._directory, exist_ok=True)
            if not self._render(performance, self._path(play_id)):
                return False
            # Its play may have been deleted meanwhile.
            self._delete_orphans()
            self._events.emit("now_playing_update")
            return self.path(play_id) is not None

    def _render(self, performance: _Performance, path: str) -> bool:
        song = FileResolver(performance.song_path)
        unfinished = f"{path}.part"
        try:
            voices = [
                RecordedVoice(voice.path, voice.samplerate, voice.gain())
                for voice in performance.voices.values()
            ]
            command = build_recording_cmd(
                song.file_path,
                self._get_stems(performance.song_path),
                performance.stretches,
                voices,
                float(self._get_avsync()),
                unfinished,
            )
            result = subprocess.run(
                command.compile(overwrite_output=True),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=_RENDER_TIMEOUT_S,
            )
            if result.returncode != 0:
                logging.error(f"Could not save a recording: {result.stderr.decode()[-500:]}")
                return False
            os.replace(unfinished, path)
            return True
        except (OSError, subprocess.TimeoutExpired) as e:
            logging.error(f"Could not save a recording: {e}")
            return False
        finally:
            if os.path.exists(unfinished):
                os.remove(unfinished)
            delete_stream_files(str(song.stream_uid))

    def _delete_orphans(self) -> None:
        """Delete the recordings of plays no longer in the history."""
        saved = {}
        if os.path.isdir(self._directory):
            for name in os.listdir(self._directory):
                stem, extension = os.path.splitext(name)
                if extension == ".m4a" and stem.isdigit():
                    saved[int(stem)] = os.path.join(self._directory, name)
        offered = [self._last.play_id] if self._last else []
        kept = self._plays_on_record([*saved, *offered])
        for play_id, path in saved.items():
            if play_id not in kept:
                try:
                    os.remove(path)
                except OSError as e:
                    logging.warning(f"Could not delete a recording: {e}")
        if self._last and self._last.play_id not in kept:
            self._last = None
            self._events.emit("now_playing_update")
