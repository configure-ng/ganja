"""Scores singing from the mics against the song that is playing.

Mic audio is pitch-tracked while a song plays, streamed to the TV as it comes
(for the note guide), and scored when the song ends. A song with a note chart
is scored by the notes of its melody hit, in a duet by those of the part a mic
kept to; one without, by how well the singing
fits the backing track's harmony, analysed when the song starts (see pitch.py).
How it was sung (singing_analysis.py) earns a few points more. Nothing is
scored without a mic, so the score screen is skipped.
"""

import logging
import os
import subprocess
import time
import zipfile
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field

import numpy as np
from gevent import spawn

from ganja.lib import pitch
from ganja.lib.chart import MelodyIndex, Note
from ganja.lib.duet import BOTH, FIRST, SECOND, Cast
from ganja.lib.events import EventSystem
from ganja.lib.note_match import NoteMatch, split_sections, sung_line
from ganja.lib.recordings import Moment
from ganja.lib.singing_analysis import Voice, analyse

_FRAME_HOP_S = 0.02
# Each frame's harmony is the backing averaged over this many chroma rows
# either side, smoothing over single-frame drum hits and note onsets.
_HARMONY_CONTEXT_ROWS = 3

# A note begins where the mic is louder than this (full scale = 1.0), and than
# its own quiet moments of late by _GATE_OVER_FLOOR: the room, and the speakers
# heard by a mic left on the table, never count as singing.
_MIN_LEVEL = 0.0008
_GATE_OVER_FLOOR = 4.0
# Louder than this is singing for certain, though it be from the song's first
# moment, with nothing quiet heard yet to tell the room from the voice.
_SURELY_SUNG = 0.05
_FLOOR_PERCENTILE = 10
# About 30 s: long enough to have breaths in it, however little the singer rests.
_FLOOR_FRAMES = 1500
# ...and where the pitch is this clear (YIN's aperiodicity).
_CLEAR = 0.2
# Once begun, a note is followed through frames as soft as this share of that
# level, and this rough: a low note, a soft ending, a breathy vowel...
_HOLD_LEVEL_SHARE = 0.4
_HOLD_ROUGHNESS = 0.5
# ...while they stay this near it in pitch, no other pitch is clearer by
# _HOLD_FAVOUR, and the last frame on it was this recent.
_HOLD_SEMITONES = 1.5
_HOLD_FAVOUR = 0.25
_HOLD_GAP_S = 0.15

# Songs are mostly sung, with breaths, gaps and solos: a singer voicing this
# share of the song has sung all of it.
_FULL_PARTICIPATION = 0.35
# A mic must carry this much singing to be scored as a singer of its own,
# so a second mic left on but unused does not drag a duet down...
_MIN_SUNG_S = 3.0
# ...and at least this share of the most any mic did: one left by the speakers
# picks up some 7 s of the song's own voices and instruments.
_MIN_SUNG_SHARE = 0.2
# Mean harmony fit mapped to 0-1 accuracy. Calibrated on synthetic singing:
# random pitches average ~0.2, a melody a semitone off ~0.1, and the melody
# sung in tune, with vibrato and drift, ~0.55.
_FIT_OF_NO_SKILL = 0.15
_FIT_OF_FULL_SKILL = 0.5
# Share of the score that showing up and singing earns, accuracy the rest.
_EFFORT_SHARE = 0.15
# In a duet a mic is held to its own part, unless it sang another this much better
# (accuracy, 0-1): the singers may have taken each other's without a swap.
_OTHER_PART_BETTER = 0.1
# The TV hears this often how the section being sung goes.
_MATCH_EVERY_S = 1.0
# Points a singer in tune earns on top, for full marks in each quality.
_BONUS_POINTS = {"stability": 2, "vibrato": 2, "expression": 2}

# Audio is this old at best when it gets here from the mic: its driver and the
# sound server.
_CAPTURE_DELAY_S = 0.02
# How late audio gets here beyond that varies from one delivery to the next. The
# least late of this many (some seconds) tells when each sample was really sung.
_DELIVERIES = 250

# Ahead of the last position report, playback is assumed to run on at most
# this far; reports come each second, so a stall shows within a beat.
_MAX_EXTRAPOLATION_S = 1.5
# Reports reach the server a little late, some more than others: the least late
# of this many is gone by, until one is off by more than a late report would be.
_REPORTS = 8
_REPORT_JUMP_S = 0.15
# A report this far before the last is the song started over, not jitter.
_STARTED_OVER_S = 3.0


@dataclass
class PlaybackState:
    playback_id: str | None
    file_path: str | None
    # The key the song is heard in, in semitones from its own.
    semitones: int
    position: float | None
    is_paused: bool
    # Seconds of the song played per second.
    tempo: float = 1.0


class _MicTrack:
    """One mic's pitch frames for the current song."""

    def __init__(self, samplerate: int, melodies: dict[int | None, MelodyIndex]) -> None:
        self.samplerate = samplerate
        # Against the whole melody (None), and each part of a duet.
        self.matches = {part: NoteMatch(melody) for part, melody in melodies.items()}
        self.sung_s = 0.0
        self.voice = pitch.VoiceFilter(samplerate)
        self.pending = np.zeros(0)
        self.positions: list[float] = []
        self.levels: list[float] = []
        # The note sung in each frame, None where nothing is.
        self.notes: list[float | None] = []
        # How much of the song each frame covers: its length, at the song's tempo.
        self.spans: list[float] = []
        # The key the song was heard in, which may change as it plays.
        self.keys: list[int] = []
        self.held_note: float | None = None
        self.held_at = float("-inf")
        self._received = 0
        self._lateness: deque[float] = deque(maxlen=_DELIVERIES)

    def add(self, note: float | None, span: float, key: int) -> None:
        """Take a frame's note, how much of the song it covers, and the song's key."""
        self.notes.append(note)
        self.spans.append(span)
        self.keys.append(key)
        if note is None:
            return
        self.sung_s += span
        for match in self.matches.values():
            match.add(self.positions[-1], note - key, span)

    def notes_in_own_key(self) -> np.ndarray:
        """The note sung in each frame in the song's own key, NaN where nothing is."""
        return np.array([np.nan if n is None else n - k for n, k in zip(self.notes, self.keys)])

    def frames(self) -> Iterator[tuple[float, float, int, float]]:
        """Each frame sung: its moment of the song, note, the song's key and its span."""
        for position, note, key, span in zip(self.positions, self.notes, self.keys, self.spans):
            if note is not None:
                yield position, note, key, span

    def sung_at(self, samples: int, now: float) -> float:
        """When the newest of the samples just delivered was sung.

        Samples are evenly spaced however unevenly they are delivered, so they
        are timed by their count, against the least late delivery of late.
        """
        self._received += samples
        delivered = self._received / self.samplerate
        self._lateness.append(now - delivered)
        return min(self._lateness) + delivered - _CAPTURE_DELAY_S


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
    # Where no voice leads, as [start, end]: what is sung there is not judged.
    free: list[list[float]] = field(default_factory=list)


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
        on_match: Callable[[dict], None] | None = None,
        on_audio: Callable[[str, bytes, int, Moment], None] | None = None,
        get_cast: Callable[[], Cast | None] = lambda: None,
    ) -> None:
        self._set_capture = set_capture
        self._get_playback = get_playback
        # Checked per song, so the score setting applies from the next one.
        self._is_enabled = is_enabled
        self._spawn = spawn
        self._get_melody = get_melody
        self._on_pitch = on_pitch
        self._on_match = on_match
        self._on_audio = on_audio
        self._get_cast = get_cast
        self._playback_id: str | None = None
        self._backing: _Backing | None = None
        # The song's melody, if it has a chart, and in a duet what each singer has to
        # sing of it, by their number; the whole melody is under None.
        self._melodies: dict[int | None, MelodyIndex] = {}
        # Who takes which part of a duet; None for a song that is not known to be one.
        self._cast: Cast | None = None
        self._sections: list[tuple[float, float]] = []
        self._matched_at = 0.0
        self._free: list[tuple[float, float]] = []
        self._mics: dict[str, _MicTrack] = {}
        self._clock = _SongClock()
        self._key = 0
        self._last_report = 0.0
        self._shown: dict | None = None
        # A screen asks for the scores once the song has played to its end.
        self.is_song_over = False
        # Set to a folder to keep each song's raw mic audio, for tuning.
        self._record_dir = os.environ.get("GANJA_RECORD_MICS")
        events.on("playback_started", self._on_playback_started)
        events.on("song_ended", lambda *_: self._set_capture(None))

    def _on_playback_started(self) -> None:
        playback = self._get_playback()
        self._playback_id = playback.playback_id
        self._backing = None
        self._melodies = {}
        self._cast = None
        self._sections = []
        self._free = []
        self._mics = {}
        self._clock = _SongClock()
        self._last_report = 0.0
        self._shown = None
        self.is_song_over = False
        if not self._is_enabled():
            return
        melody = self._get_melody(playback.file_path) if playback.file_path else None
        if melody and melody.notes:
            self._free = [(a + melody.offset, b + melody.offset) for a, b in melody.free]
            whole = MelodyIndex(melody.notes, melody.offset)
            self._sections = split_sections(whole)
            self._melodies = {None: whole} | {
                singer: MelodyIndex(notes, melody.offset)
                for singer in (FIRST, SECOND)
                if (notes := [n for n in melody.notes if n.singer in (singer, BOTH, None)])
                and len(notes) < len(melody.notes)
            }
        elif playback.file_path:
            self._spawn(self._analyse_backing, playback.playback_id, playback.file_path)
        self._set_capture(self.feed)

    def _analyse_backing(self, playback_id: str | None, file_path: str) -> None:
        pcm = decode_audio(file_path)
        if pcm is None:
            return
        chroma = pitch.backing_chroma(pcm)
        if playback_id != self._playback_id or len(chroma) == 0:
            return
        self._backing = _Backing(chroma=chroma, song_profile=chroma.mean(axis=0))
        logging.info(f"Score: analysed backing of {os.path.basename(file_path)}")

    def feed(self, mic: str, pcm: bytes, samplerate: int) -> None:
        """Take a chunk of a mic's audio (mono int16) and pitch-track it."""
        now = time.monotonic()
        playing = self._follow_playback(now)
        track = self._mics.setdefault(mic, _MicTrack(samplerate, self._melodies))
        samples = np.frombuffer(pcm, dtype=np.int16) / 32768
        sung_at = track.sung_at(len(samples), now)
        voice = track.voice(samples)
        if not playing:
            # Paused or not yet playing: the audio belongs to no moment of the song.
            track.pending = track.pending[:0]
            return

        if self._record_dir:
            self._record(mic, pcm, samplerate, self._clock.position(now))
        if self._on_audio is not None:
            begun = self._clock.position(sung_at - len(samples) / samplerate)
            self._on_audio(mic, pcm, samplerate, Moment(begun, self._clock.tempo, self._key))
        rate = track.voice.samplerate
        frame_len = pitch.pitch_frame_length(rate)
        hop = int(rate * _FRAME_HOP_S)
        buffered = np.concatenate((track.pending, voice))
        n_frames = max(0, 1 + (len(buffered) - frame_len) // hop)
        first = len(track.notes)
        gate = _gate(np.array(track.levels[-_FLOOR_FRAMES:]))
        for i in range(n_frames):
            frame = buffered[i * hop : i * hop + frame_len]
            # A frame's pitch is that of its middle.
            behind = (len(buffered) - i * hop - frame_len / 2) / rate + track.voice.delay
            at = self._clock.position(sung_at - behind)
            level = float(np.sqrt(np.mean(frame * frame)))
            track.positions.append(at)
            track.levels.append(level)
            free = any(start <= at < end for start, end in self._free)
            note = None if free else _follow(track, frame, rate, at, level, gate)
            track.add(note, _FRAME_HOP_S * self._clock.tempo, self._key)
        track.pending = buffered[n_frames * hop :]
        if self._on_pitch is not None and n_frames:
            self._send_pitch(mic, track, first)
        if self._on_match is not None and now - self._matched_at >= _MATCH_EVERY_S:
            self._matched_at = now
            self._send_match(self._clock.position(now))

    def _send_match(self, position: float) -> None:
        """Tell the TV how well each mic is singing, a section of the song at a time."""
        self._cast = self._get_cast() or self._cast
        begun = [section for section in self._sections if section[0] <= position]
        mics = []
        for number, (_mic, track) in enumerate(sorted(self._mics.items()), start=1):
            if track.matches and track.sung_s >= _MIN_SUNG_S:
                match, _accuracy = self._judged_match(track, number)
                over = match.last_ended(position)
                values = [match.hit(start, min(end, over)) for start, end in begun]
                sections = [_percent(v) for v in values]
                mics.append({"number": number, "part": self._part(number), "sections": sections})
        if mics:
            self._on_match({"count": len(self._sections), "mics": mics})

    def _part(self, number: int) -> int | None:
        """Which part of a duet a mic takes; None of a lone singer, who may take them all."""
        if self._cast is None or len(self.singing_mics()) < 2:
            return None
        return self._cast.part(number)

    def _send_pitch(self, mic: str, track: _MicTrack, first: int) -> None:
        """Tell the TV what a mic just sang: [song position, note or None] per frame."""
        frames = [
            [round(position, 3), None if note is None else round(float(note), 2)]
            for position, note in zip(track.positions[first:], track.notes[first:])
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

    def singing_mics(self) -> list[str]:
        """The mics sung into so far, leaving out one that only overhears."""
        if not self._mics:
            return []
        enough = _enough_singing(track.sung_s for track in self._mics.values())
        return [mic for mic, track in self._mics.items() if track.sung_s >= enough]

    def mic_number(self, mic: str) -> int:
        """Mics are numbered in name order, as on the score screen."""
        return sorted(self._mics).index(mic) + 1

    def _follow_playback(self, now: float) -> bool:
        """Keep the song clock to the player's reports; whether a song is playing."""
        playback = self._get_playback()
        if playback.is_paused or playback.position is None:
            self._clock = _SongClock()
            return False
        if playback.position < self._last_report - _STARTED_OVER_S:
            # Restarted in place: what was sung before no longer counts.
            self._mics = {}
            self._shown = None
            self.is_song_over = False
            if self._on_match is not None:
                self._on_match({"count": len(self._sections), "mics": []})
        self._last_report = playback.position
        self._key = playback.semitones
        self._clock.report(playback.position, playback.tempo, now)
        return True

    def result(self, playback_id: str | None) -> dict | None:
        """Scores for the song with this playback id, or None if there is nothing to score.

        One {"number", "score", "details", "part", "name"} per singing mic, numbered in
        mic-name order so a mic keeps its number whoever sings, and their average when
        there are several. The part a mic took of a duet, and who sang it, are None if
        not known. Mics on but silent show only if nobody sang.
        """
        if playback_id is None or playback_id != self._playback_id:
            return None
        self.is_song_over = True
        if (self._backing is None and not self._melodies) or not self._mics:
            return None

        # Gone once the song has ended.
        self._cast = self._get_cast() or self._cast
        scored = [
            (number, mic, self._score(track, number))
            for number, (mic, track) in enumerate(sorted(self._mics.items()), start=1)
        ]
        enough = _enough_singing(result.sung_s for _, _, result in scored)
        shown = [entry for entry in scored if entry[2].sung_s >= enough] or scored
        logging.info(f"Score: {', '.join(f'{mic}={result.score}' for _, mic, result in shown)}")
        scores = [result.score for _, _, result in shown]
        self._shown = {
            "mics": [
                {
                    "number": number,
                    "score": result.score,
                    "details": result.details,
                    "part": self._part(number),
                    "name": self._cast.name(number) if self._part(number) else None,
                }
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

    def report(self) -> dict | None:
        """How the song just scored went, moment by moment; None without a chart.

        Its sections as [start, end]; its notes as [start, length, pitch], in the
        song's own key; and for each mic scored how well it sang each section and
        note (0-100, None for those of the other singer), its sung line, and how
        far its singing leans over the notes, or under.
        """
        if self._shown is None or not self._melodies:
            return None
        whole = self._melodies[None]
        tracks = [track for _mic, track in sorted(self._mics.items())]
        mics = []
        for shown in self._shown["mics"]:
            track = tracks[shown["number"] - 1]
            match, _accuracy = self._judged_match(track, shown["number"])
            hits = {id(n): _percent(hit) for n, hit in zip(match.melody.notes, match.hits())}
            mics.append(
                {
                    "number": shown["number"],
                    "sections": [_percent(match.hit(*section)) for section in self._sections],
                    "hits": [hits.get(id(note)) for note in whole.notes],
                    "line": sung_line(
                        np.array(track.positions), track.notes_in_own_key(), match.melody
                    ),
                    "lean": match.lean,
                }
            )
        return {
            "sections": [[round(start, 2), round(end, 2)] for start, end in self._sections],
            "notes": [
                [round(whole.start(i), 2), round(whole.length(i), 2), whole.pitch(i)]
                for i in range(len(whole))
            ],
            "mics": mics,
        }

    def _score(self, track: _MicTrack, number: int) -> _MicScore:
        """A mic's score from 0 to 100, and how it was reached."""
        if not track.levels:
            return _MicScore(0, 0.0, None)
        melody = None
        if track.matches:
            match, accuracy = self._judged_match(track, number)
            # Notes left out already cost accuracy, so all of the song was taken part in.
            melody, sung_s = match.melody, track.sung_s
            participation = 1.0 if sung_s else 0.0
        else:
            accuracy, participation, sung_s = self._judge_harmony(track, self._backing)
        if sung_s < _MIN_SUNG_S:
            return _MicScore(self._points(accuracy, participation), sung_s, None)
        voice = Voice(
            positions=np.array(track.positions),
            notes=np.array([np.nan if n is None else n for n in track.notes]),
            levels=np.array(track.levels),
            hop=_FRAME_HOP_S,
            keys=np.array(track.keys),
        )
        details = {"pitch": int(round(100 * accuracy)), **analyse(voice, melody)}
        bonus = accuracy * sum(details[k] / 100 * points for k, points in _BONUS_POINTS.items())
        return _MicScore(self._points(accuracy, participation, bonus), sung_s, details)

    @staticmethod
    def _points(accuracy: float, participation: float, bonus: float = 0.0) -> int:
        base = 99 * (_EFFORT_SHARE + (1 - _EFFORT_SHARE) * accuracy)
        return min(100, int(round((base + bonus) * participation)))

    def _judged_match(self, track: _MicTrack, number: int) -> tuple[NoteMatch, float]:
        """The melody a mic is judged by, the whole or a part of it, and how well it
        sang it (0-1): its own part of a duet, or what it clearly sang better.

        Only the notes in the stretch the mic listened to count.
        """
        start, end = min(track.positions), max(track.positions)
        accuracies = {part: match.accuracy(start, end) for part, match in track.matches.items()}
        best = max(accuracies, key=accuracies.get)
        own = self._part(number)
        if own in accuracies and accuracies[own] >= accuracies[best] - _OTHER_PART_BETTER:
            best = own
        return track.matches[best], accuracies[best]

    def _judge_harmony(self, track: _MicTrack, backing: _Backing) -> tuple[float, float, float]:
        """Accuracy by the backing track: how well the notes sung fit its chords.

        With it, how much of the song was taken part in, and the seconds sung.
        """
        fits = []
        sung_s = 0.0
        for position, note, key, span in track.frames():
            row = int(position / pitch.CHROMA_HOP_S)
            if not 0 <= row < len(backing.chroma):
                continue
            local = backing.chroma[
                max(0, row - _HARMONY_CONTEXT_ROWS) : row + _HARMONY_CONTEXT_ROWS + 1
            ].mean(axis=0)
            sung_s += span
            profile = pitch.harmony_profile(local, backing.song_profile)
            fits.append(pitch.harmony_fit(note - key, profile))

        if not fits:
            return 0.0, 0.0, 0.0
        listened_s = max(track.positions) - min(track.positions)
        participation = min(1.0, sung_s / max(_FULL_PARTICIPATION * listened_s, _MIN_SUNG_S))
        span = _FIT_OF_FULL_SKILL - _FIT_OF_NO_SKILL
        accuracy = float(np.clip((np.mean(fits) - _FIT_OF_NO_SKILL) / span, 0, 1))
        return accuracy, participation, sung_s


class _SongClock:
    """Where the song is at any moment, from the player's once-a-second reports."""

    def __init__(self) -> None:
        self.tempo = 1.0
        self._reported: float | None = None
        self._reported_at = 0.0
        # Where each recent report puts the song at time zero.
        self._starts: deque[float] = deque(maxlen=_REPORTS)

    def report(self, position: float, tempo: float, now: float) -> None:
        """Take the player's latest report, which may be one already taken."""
        if position == self._reported and tempo == self.tempo:
            return
        if position == self._reported:
            # Only the tempo is news: this position is up to a second old by now.
            start = self.position(now) - tempo * now
        else:
            start = position - tempo * now
        if tempo != self.tempo or (
            self._starts and abs(start - max(self._starts)) > _REPORT_JUMP_S
        ):
            self._starts.clear()
        self.tempo = tempo
        self._reported, self._reported_at = position, now
        self._starts.append(start)

    def position(self, at: float) -> float:
        # A late report puts the song behind where it is: the furthest on is right.
        return max(self._starts) + self.tempo * min(at, self._reported_at + _MAX_EXTRAPOLATION_S)


def _enough_singing(sung_s: Iterable[float]) -> float:
    """How long a mic must be sung into to count, by how long each was (seconds)."""
    return max(_MIN_SUNG_S, _MIN_SUNG_SHARE * max(sung_s))


def _percent(share: float | None) -> int | None:
    return None if share is None else int(round(100 * share))


def _gate(levels: np.ndarray) -> float:
    """The level at which a note begins on this mic, from its recent levels."""
    if len(levels) == 0:
        return _MIN_LEVEL
    floor = float(np.percentile(levels, _FLOOR_PERCENTILE))
    return min(_SURELY_SUNG, max(_MIN_LEVEL, _GATE_OVER_FLOOR * floor))


def _follow(
    track: _MicTrack, frame: np.ndarray, samplerate: int, at: float, level: float, gate: float
) -> float | None:
    """The note sung in one frame, or None.

    Judging each frame alone breaks a note up wherever it dips and slips an
    octave where a harmonic is strong, so the note being sung is favoured.
    """
    held = track.held_note if at - track.held_at <= _HOLD_GAP_S else None
    if level < (gate if held is None else gate * _HOLD_LEVEL_SHARE):
        return None
    notes, roughness = pitch.pitch_candidates(frame, samplerate)
    if len(notes) == 0:
        return None
    sung = None
    if held is not None:
        nearest = int(np.argmin(np.abs(notes - held)))
        if abs(notes[nearest] - held) <= _HOLD_SEMITONES and roughness[nearest] <= min(
            _HOLD_ROUGHNESS, roughness[0] + _HOLD_FAVOUR
        ):
            sung = float(notes[nearest])
    if sung is None and level >= gate and roughness[0] < _CLEAR:
        sung = float(notes[0])
    if sung is not None:
        track.held_note, track.held_at = sung, at
    return sung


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
