"""Scores singing from the mics against the song that is playing.

Mic audio is pitch-tracked while a song plays, streamed to the TV as it comes
(for the note guide), and scored when the song ends. A song with a note chart
is scored by the notes of its melody hit; one without, by how well the singing
fits the backing track's harmony, analysed when the song starts (see pitch.py).
How it was sung (singing_analysis.py) earns a few points more. Nothing is
scored without a mic, so the score screen is skipped.
"""

import logging
import os
import subprocess
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
from gevent import spawn

from pikaraoke.lib import pitch
from pikaraoke.lib.chart import MelodyIndex, Note, fold_octave
from pikaraoke.lib.events import EventSystem
from pikaraoke.lib.singing_analysis import Voice, analyse

_FRAME_HOP_S = 0.02
# Each frame's harmony is the backing averaged over this many chroma rows
# either side, smoothing over single-frame drum hits and note onsets.
_HARMONY_CONTEXT_ROWS = 3

# Louder than this (full scale = 1.0), else it is room noise or the speakers
# leaking into a mic left on the table; and louder than the mic's own quiet
# moments by _GATE_OVER_FLOOR, so steady bleed never counts as singing.
_MIN_LEVEL = 0.008
_GATE_OVER_FLOOR = 4.0
_FLOOR_PERCENTILE = 10
_GATE_UNDER_LOUD = 0.25
_LOUD_PERCENTILE = 95

# Songs are mostly sung, with breaths, gaps and solos: a singer voicing this
# share of the song has sung all of it.
_FULL_PARTICIPATION = 0.35
# A mic must carry this much singing to be scored as a singer of its own,
# so a second mic left on but unused does not drag a duet down.
_MIN_SUNG_S = 3.0
# Mean harmony fit mapped to 0-1 accuracy. Calibrated on synthetic singing:
# random pitches average ~0.2, a melody a semitone off ~0.1, and the melody
# sung in tune, with vibrato and drift, ~0.55.
_FIT_OF_NO_SKILL = 0.15
_FIT_OF_FULL_SKILL = 0.5
# Share of the score that showing up and singing earns, accuracy the rest.
_EFFORT_SHARE = 0.15
# Points a singer in tune earns on top, for full marks in each quality.
_BONUS_POINTS = {"stability": 2, "vibrato": 2, "expression": 2}

# A chart note counts as sung in full when this share of it carries singing on
# the note: consonants, breaths and onsets take the rest.
_FULL_NOTE_SHARE = 0.6
# Singing within _NOTE_SLACK of a chart note, in semitones, is on it; beyond,
# credit falls away with _NOTE_TOLERANCE, to a tenth at a semitone off.
_NOTE_SLACK = 0.25
_NOTE_TOLERANCE = 0.35
# Mean note score mapped to 0-1 accuracy, as for harmony: calibrated on
# synthetic singing, the melody sung with vibrato and drift scores ~0.8, the
# melody a semitone off ~0.25 and random notes ~0.1.
_NOTES_OF_NO_SKILL = 0.15
_NOTES_OF_FULL_SKILL = 0.7

# Live pitch for the TV: a mic's recent loudness levels, from which its quiet
# floor is judged as for scoring.
_LIVE_LEVELS = 250
# For the TV, singing need only reach this share of the mic's loud moments
# (about -20 dB), so soft and low singing shows; the quiet floor still keeps
# out the room and the speakers.
_LIVE_GATE_UNDER_LOUD = 0.1
# A note being sung is followed through frames down to this share of the
# gate, and with YIN's looser threshold, if they stay near it in pitch...
_HOLD_LEVEL_SHARE = 0.4
_HOLD_SEMITONES = 1.5
# ...as long as the last frame on it was this recent.
_HOLD_GAP_S = 0.1
# A frame an octave off the note being sung, for no longer than this many
# frames running, is YIN slipping an octave, and is moved back onto it; any
# longer and the singer really did change octave.
_OCTAVE_SLIP_FRAMES = 3

# Mic audio reaches the scorer this long after it was sung (the capture
# buffer and its delivery), so frames are placed this much earlier.
_CAPTURE_DELAY_S = 0.05

# Ahead of the last position report, playback is assumed to run on at most
# this far; reports come each second, so a stall shows within a beat.
_MAX_EXTRAPOLATION_S = 1.5
# A report this far before the last is the song started over, not jitter.
_STARTED_OVER_S = 3.0


@dataclass
class PlaybackState:
    playback_id: str | None
    file_path: str | None
    semitones: int
    position: float | None
    is_paused: bool
    # Seconds of the song played per second.
    tempo: float = 1.0


@dataclass
class _MicTrack:
    """One mic's pitch frames for the current song."""

    samplerate: int
    pending: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float32))
    positions: list[float] = field(default_factory=list)
    levels: list[float] = field(default_factory=list)
    notes: list[float | None] = field(default_factory=list)
    # How much of the song each frame covers: its length, at the song's tempo.
    spans: list[float] = field(default_factory=list)
    # What the TV is shown: the notes judged sung, frame by frame, followed
    # through soft stretches of a note already begun (see _follow).
    live: list[float | None] = field(default_factory=list)
    held_note: float | None = None
    held_at: float = float("-inf")
    slips: int = 0


@dataclass
class _Backing:
    chroma: np.ndarray
    song_profile: np.ndarray


@dataclass
class _MicScore:
    score: int
    sung_s: float
    # The qualities behind the score; None when nothing was sung.
    details: dict | None


@dataclass
class Melody:
    """A song's chart notes, in its recording's time, and the offset onto the video."""

    notes: list[Note]
    offset: float


class ScoreKeeper:
    """Turns mic audio during a song into a score for each singer."""

    def __init__(
        self,
        events: EventSystem,
        set_capture: Callable[[Callable[[str, bytes, int], None] | None], None],
        get_playback: Callable[[], PlaybackState],
        is_enabled: Callable[[], bool] = lambda: True,
        spawn: Callable = spawn,
        get_melody: Callable[[str], Melody | None] = lambda path: None,
        on_pitch: Callable[[dict], None] | None = None,
    ) -> None:
        self._set_capture = set_capture
        self._get_playback = get_playback
        # Checked per song, so the score setting applies from the next one.
        self._is_enabled = is_enabled
        self._spawn = spawn
        self._get_melody = get_melody
        self._on_pitch = on_pitch
        self._playback_id: str | None = None
        self._backing: _Backing | None = None
        self._melody: MelodyIndex | None = None
        self._mics: dict[str, _MicTrack] = {}
        self._anchor: tuple[float, float] | None = None
        self._last_report = 0.0
        self._shown: dict | None = None
        # A screen asks for the scores once the song has played to its end.
        self.is_song_over = False
        # Set to a folder to keep each song's raw mic audio, for tuning.
        self._record_dir = os.environ.get("PIKARAOKE_RECORD_MICS")
        events.on("playback_started", self._on_playback_started)
        events.on("song_ended", lambda *_: self._set_capture(None))

    def _on_playback_started(self) -> None:
        playback = self._get_playback()
        self._playback_id = playback.playback_id
        self._backing = None
        self._melody = None
        self._mics = {}
        self._anchor = None
        self._last_report = 0.0
        self._shown = None
        self.is_song_over = False
        if not self._is_enabled():
            return
        melody = self._get_melody(playback.file_path) if playback.file_path else None
        if melody and melody.notes:
            self._melody = MelodyIndex(melody.notes, melody.offset, playback.semitones)
        elif playback.file_path:
            self._spawn(
                self._analyse_backing,
                playback.playback_id,
                playback.file_path,
                playback.semitones,
            )
        self._set_capture(self.feed)

    def _analyse_backing(self, playback_id: str | None, file_path: str, semitones: int) -> None:
        pcm = decode_audio(file_path)
        if pcm is None:
            return
        chroma = pitch.backing_chroma(pcm)
        # The stream plays transposed, so the singer hears the music shifted.
        chroma = np.roll(chroma, semitones, axis=1)
        if playback_id != self._playback_id or len(chroma) == 0:
            return
        self._backing = _Backing(chroma=chroma, song_profile=chroma.mean(axis=0))
        logging.info(f"Score: analysed backing of {os.path.basename(file_path)}")

    def feed(self, mic: str, pcm: bytes, samplerate: int) -> None:
        """Take a chunk of a mic's audio (mono int16) and pitch-track it."""
        position = self._position()
        track = self._mics.setdefault(mic, _MicTrack(samplerate=samplerate))
        if position is None:
            # Paused or not yet playing: the audio belongs to no moment of the song.
            track.pending = track.pending[:0]
            return

        if self._record_dir:
            self._record(mic, pcm, samplerate, position)
        frame_len = pitch.pitch_frame_length(samplerate)
        hop = int(samplerate * _FRAME_HOP_S)
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768
        buffered = np.concatenate((track.pending, samples))
        # Frames end at the newest sample, sung a moment before `position`.
        tempo = self._get_playback().tempo
        newest = position - _CAPTURE_DELAY_S * tempo
        n_frames = max(0, 1 + (len(buffered) - frame_len) // hop)
        first = len(track.notes)
        live_gate = _gate(np.array(track.levels[-_LIVE_LEVELS:]), _LIVE_GATE_UNDER_LOUD)
        for i in range(n_frames):
            frame = buffered[i * hop : i * hop + frame_len]
            at = newest - (len(buffered) - i * hop - frame_len) / samplerate * tempo
            level = float(np.sqrt(np.mean(frame * frame)))
            frequency = pitch.detect_pitch(frame, samplerate)
            note = None if frequency is None else pitch.midi_note(frequency)
            track.positions.append(at)
            track.levels.append(level)
            track.notes.append(note)
            track.spans.append(_FRAME_HOP_S * tempo)
            track.live.append(_follow(track, frame, samplerate, at, level, note, live_gate))
        track.pending = buffered[n_frames * hop :]
        if self._on_pitch is not None and n_frames:
            self._send_pitch(mic, track, first)

    def _send_pitch(self, mic: str, track: _MicTrack, first: int) -> None:
        """Tell the TV what a mic just sang: [song position, note or None] per frame."""
        frames = [
            [round(position, 3), None if note is None else round(float(note), 2)]
            for position, note in zip(track.positions[first:], track.live[first:])
        ]
        self._on_pitch({"mic": self.mic_number(mic), "frames": frames})

    def _record(self, mic: str, pcm: bytes, samplerate: int, position: float) -> None:
        """Keep a mic's raw audio and the song position of each chunk, for tuning."""
        try:
            os.makedirs(self._record_dir, exist_ok=True)
            name = "".join(c if c.isalnum() else "_" for c in f"{self._playback_id}-{mic}")
            base = os.path.join(self._record_dir, name)
            with open(base + ".s16", "ab") as f:
                f.write(pcm)
            with open(base + ".txt", "a") as f:
                f.write(f"{position:.4f} {len(pcm) // 2} {samplerate}\n")
        except OSError as e:
            logging.warning(f"Score: cannot record mic audio: {e}")
            self._record_dir = None

    def mic_number(self, mic: str) -> int:
        """Mics are numbered in name order, as on the score screen."""
        return sorted(self._mics).index(mic) + 1

    def _position(self) -> float | None:
        """Current song position, interpolated between the once-a-second reports."""
        playback = self._get_playback()
        if playback.is_paused or playback.position is None:
            self._anchor = None
            return None
        if playback.position < self._last_report - _STARTED_OVER_S:
            # Restarted in place: what was sung before no longer counts.
            self._mics = {}
            self._shown = None
            self.is_song_over = False
        self._last_report = playback.position
        now = time.monotonic()
        if self._anchor is None or self._anchor[0] != playback.position:
            self._anchor = (playback.position, now)
        since = min(now - self._anchor[1], _MAX_EXTRAPOLATION_S)
        return playback.position + since * playback.tempo

    def result(self, playback_id: str | None) -> dict | None:
        """Scores for the song with this playback id, or None if there is nothing to score.

        One {"number", "score", "details"} per singing mic, numbered in mic-name
        order so a mic keeps its number whoever sings, and their average when
        there are several. Mics on but silent show only if nobody sang.
        """
        if playback_id is None or playback_id != self._playback_id:
            return None
        self.is_song_over = True
        if (self._backing is None and self._melody is None) or not self._mics:
            return None

        scored = [
            (number, mic, self._score(track))
            for number, (mic, track) in enumerate(sorted(self._mics.items()), start=1)
        ]
        shown = [entry for entry in scored if entry[2].sung_s >= _MIN_SUNG_S] or scored
        logging.info(f"Score: {', '.join(f'{mic}={result.score}' for _, mic, result in shown)}")
        scores = [result.score for _, _, result in shown]
        self._shown = {
            "mics": [
                {"number": number, "score": result.score, "details": result.details}
                for number, _, result in shown
            ],
            "combined": round(sum(scores) / len(scores)) if len(scores) > 1 else None,
        }
        return self._shown

    def final_result(self) -> dict | None:
        """The scores to keep for the song that just ended: those its score screen
        showed, or worked out now if it had none. None if nobody sang."""
        result = self._shown or self.result(self._playback_id)
        if result is None or all(mic["details"] is None for mic in result["mics"]):
            return None
        return result

    def _score(self, track: _MicTrack) -> _MicScore:
        """A mic's score from 0 to 100, and how it was reached."""
        if not track.levels:
            return _MicScore(0, 0.0, None)
        if self._melody is not None:
            accuracy, participation, sung_s = self._judge_notes(track, self._melody)
        else:
            accuracy, participation, sung_s = self._judge_harmony(track, self._backing)
        if sung_s < _MIN_SUNG_S:
            return _MicScore(self._points(accuracy, participation), sung_s, None)
        voice = Voice(
            positions=np.array(track.positions),
            notes=np.array([np.nan if n is None else n for n in track.live]),
            levels=np.array(track.levels),
            hop=_FRAME_HOP_S,
        )
        details = {"pitch": int(round(100 * accuracy)), **analyse(voice, self._melody)}
        bonus = accuracy * sum(details[k] / 100 * points for k, points in _BONUS_POINTS.items())
        return _MicScore(self._points(accuracy, participation, bonus), sung_s, details)

    @staticmethod
    def _points(accuracy: float, participation: float, bonus: float = 0.0) -> int:
        base = 99 * (_EFFORT_SHARE + (1 - _EFFORT_SHARE) * accuracy)
        return min(100, int(round((base + bonus) * participation)))

    def _judge_notes(self, track: _MicTrack, melody: MelodyIndex) -> tuple[float, float, float]:
        """Accuracy by the chart: how much of each note was sung on it, octave aside.

        With it, how much of the song was taken part in (notes left out already
        cost accuracy, so all of it), and the seconds sung.
        """
        levels = np.array(track.levels)
        gate = _gate(levels)
        sung = np.zeros(len(melody))
        sung_s = 0.0
        for position, level, note, span in zip(track.positions, levels, track.notes, track.spans):
            if note is None or level < gate:
                continue
            sung_s += span
            i = melody.at(position)
            if i is None:
                continue
            target = melody.pitch(i)
            off = abs(fold_octave(note, target) - target)
            sung[i] += span * np.exp(-0.5 * (max(0.0, off - _NOTE_SLACK) / _NOTE_TOLERANCE) ** 2)

        # Only the notes in the stretch the mic listened to count.
        start, end = min(track.positions), max(track.positions)
        heard = [i for i in range(len(melody)) if start <= melody.start(i) < end]
        if not heard or sung_s == 0:
            return 0.0, 0.0, sung_s
        lengths = np.array([melody.length(i) for i in heard])
        shares = np.minimum(1.0, sung[heard] / (_FULL_NOTE_SHARE * lengths))
        hit = float(np.average(shares, weights=lengths))
        span = _NOTES_OF_FULL_SKILL - _NOTES_OF_NO_SKILL
        return float(np.clip((hit - _NOTES_OF_NO_SKILL) / span, 0, 1)), 1.0, sung_s

    def _judge_harmony(self, track: _MicTrack, backing: _Backing) -> tuple[float, float, float]:
        """Accuracy by the backing track: how well the notes sung fit its chords.

        With it, how much of the song was taken part in, and the seconds sung.
        """
        levels = np.array(track.levels)
        gate = _gate(levels)

        fits = []
        sung_s = 0.0
        for position, level, note, span in zip(track.positions, levels, track.notes, track.spans):
            if note is None or level < gate:
                continue
            row = int(position / pitch.CHROMA_HOP_S)
            if not 0 <= row < len(backing.chroma):
                continue
            local = backing.chroma[
                max(0, row - _HARMONY_CONTEXT_ROWS) : row + _HARMONY_CONTEXT_ROWS + 1
            ].mean(axis=0)
            sung_s += span
            fits.append(pitch.harmony_fit(note, pitch.harmony_profile(local, backing.song_profile)))

        if not fits:
            return 0.0, 0.0, 0.0
        listened_s = max(track.positions) - min(track.positions)
        participation = min(1.0, sung_s / max(_FULL_PARTICIPATION * listened_s, _MIN_SUNG_S))
        span = _FIT_OF_FULL_SKILL - _FIT_OF_NO_SKILL
        accuracy = float(np.clip((np.mean(fits) - _FIT_OF_NO_SKILL) / span, 0, 1))
        return accuracy, participation, sung_s


def _gate(levels: np.ndarray, under_loud: float = _GATE_UNDER_LOUD) -> float:
    """The level a frame must reach to count as singing on this mic.

    Over the mic's quiet floor, but never over a share of its loud moments: a
    singer who has not paused yet has no quiet floor to measure.
    """
    if len(levels) == 0:
        return _MIN_LEVEL
    floor = _GATE_OVER_FLOOR * float(np.percentile(levels, _FLOOR_PERCENTILE))
    loud = under_loud * float(np.percentile(levels, _LOUD_PERCENTILE))
    return max(_MIN_LEVEL, min(floor, loud))


def _follow(
    track: _MicTrack,
    frame: np.ndarray,
    samplerate: int,
    at: float,
    level: float,
    note: float | None,
    gate: float,
) -> float | None:
    """The note to show for one frame, or None: a clear, loud enough note, or
    the note already being sung carried on through a softer or rougher frame.

    Judging each frame alone breaks a note up wherever it dips: a low note, a
    soft ending, a breathy vowel. Once a note has begun, a frame near it in
    pitch counts at a lower level and a looser periodicity, and an octave slip
    of YIN's is moved back onto it.
    """
    held = track.held_note is not None and at - track.held_at <= _HOLD_GAP_S
    shown = None
    if note is not None and level >= gate:
        shown = note
    elif held and level >= gate * _HOLD_LEVEL_SHARE:
        loose = pitch.detect_pitch(frame, samplerate, pitch.YIN_HOLD_THRESHOLD)
        if loose is not None:
            candidate = pitch.midi_note(loose)
            folded = fold_octave(candidate, track.held_note)
            if abs(folded - track.held_note) <= _HOLD_SEMITONES:
                shown = folded
    slipped = (
        shown is not None and held and abs(abs(shown - track.held_note) - 12) <= _HOLD_SEMITONES
    )
    track.slips = track.slips + 1 if slipped else 0
    if slipped and track.slips <= _OCTAVE_SLIP_FRAMES:
        shown = fold_octave(shown, track.held_note)
    if shown is not None:
        track.held_note, track.held_at = shown, at
    return shown


def decode_audio(file_path: str) -> np.ndarray | None:
    """A song's audio as mono float samples at pitch.BACKING_SAMPLERATE.

    A zipped CDG's audio is the mp3 inside the archive, streamed to ffmpeg.
    """
    source, stdin_data = file_path, None
    if os.path.splitext(file_path)[1].casefold() == ".zip":
        try:
            with zipfile.ZipFile(file_path) as archive:
                mp3 = next(n for n in archive.namelist() if n.casefold().endswith(".mp3"))
                stdin_data = archive.read(mp3)
        except (OSError, zipfile.BadZipFile, StopIteration) as e:
            logging.warning(f"Score: no audio in {file_path}: {e}")
            return None
        source = "pipe:0"

    # -nostdin keeps ffmpeg off the server's stdin, except where stdin is the input.
    cmd = ["ffmpeg"] + (["-nostdin"] if stdin_data is None else [])
    cmd += ["-v", "error", "-i", source, "-vn", "-ac", "1"]
    cmd += ["-ar", str(pitch.BACKING_SAMPLERATE), "-f", "s16le", "-"]
    try:
        result = subprocess.run(cmd, input=stdin_data, capture_output=True, timeout=120)
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        logging.warning(f"Score: could not decode {file_path}: {e}")
        return None
    if result.returncode != 0:
        logging.warning(f"Score: ffmpeg failed on {file_path}: {result.stderr.decode()[-300:]}")
        return None
    return np.frombuffer(result.stdout, dtype=np.int16).astype(np.float32) / 32768
