"""Cuts sung vocals into the notes a karaoke machine would draw.

Tracked pitch is not yet a melody: a singer slides up into notes, swings half
a semitone or more either side of them with vibrato, and leaves a tail of
reverb. A note here is what a person writing the chart by ear would put down:
it starts at the syllable's attack, has the pitch the voice settles on after
sliding in, and ends when the voice dies away.

The best run of notes over the whole song is found at once (a Viterbi search):
each frame costs how far the voice is from the note, each new note costs a
fixed amount, less at an attack. A wobble too short or too small to pay for a
new note stays part of the one being held.

The numbers were tuned against songs from MIR-ST500, a set of pop songs whose
sung notes were written down by hand. On ten songs kept out of the tuning,
notes match the hand-written ones (within 50 ms and half a semitone) with an
F1 of 0.65; cutting wherever the pitch moved, as before, managed 0.33.

Plain numpy, so it runs without the AI add-on.
"""

from dataclasses import dataclass

import numpy as np

from ganja.lib.chart import Note

HOP_S = 0.01
# The features below are measured from vocals at this rate.
SAMPLERATE = 16000
_HOP = int(SAMPLERATE * HOP_S)

# The notes a voice may sing, as MIDI notes.
_PITCHES = np.arange(36, 85)

# A note's first frames, where the voice may still be sliding into it, count
# this much of what later frames do for being off its pitch.
_ATTACK_FRAMES = 22
_ATTACK_WEIGHT = 0.37
_MIN_NOTE_FRAMES = 10
# Being further off than this costs no more: a tracking error is only an error.
_MAX_OFF = 1.04
# What starting a note costs, less this much at a clear attack.
_NEW_NOTE = 35.6
_ATTACK_BONUS = 19.5
# The same out of silence.
_FROM_SILENCE = 10.0
# Per frame: a note held where nothing is sung, and nothing where something is.
_UNSUNG = 1.18
_MISSED = 0.67
# Per frame, at most, for a note outside the song's key.
_OUT_OF_KEY = 0.17
# A pitch class sung this much of the most sung one is in the key.
_IN_KEY_SHARE = 0.35
_VIBRATO_FRAMES = 19

# Frames count as sung when the tracker is this sure of the pitch, and they are
# neither this far (dB) under the song's loud singing nor this far under the
# loudest of the last two seconds, which leaves out reverb tails.
_MIN_CONFIDENCE = 0.47
_QUIET_DB = -27.7
_TAIL_DB = 14.8
_TAIL_FRAMES = 214
# A voice whose octave sounds louder than its note is heard at either. Both are
# taken for sung where one is at least this share as likely as the other.
_EITHER_OCTAVE = 0.7
# Per frame, for a note at the less likely of the two.
_LESS_LIKELY_OCTAVE = 0.4
# Voices singing in harmony make the tracker jump from one to another, sure of
# none. Its likelihoods averaged over this many frames show them all.
_CHORD_FRAMES = 17
# A stretch this long is harmony when the tracker is unsure of this share of it...
_CHORD_STRETCH_FRAMES = 51
_CHORD_UNSURE_SHARE = 0.3
# ...yet the average is at least this likely somewhere: a breath or a consonant is not.
_CHORD_LIKELIHOOD = 0.12
# A voice is heard at a note from bins this near it, in semitones.
_VOICE_REACH = 0.6
# How plainly a lead can be heard over this many frames, 0-1: by the tracker's
# confidence, and in harmonies by the likelihood of the clearest voice. Choirs
# trading lines, as in Bohemian Rhapsody's opera, measure 0.2-0.4, harmonies
# moving together 0.4 up, a lone singer 0.6 up.
_LEAD_FRAMES = 801
# No lead can be followed where it falls below the first, and on either side
# while it stays below the second.
_NO_LEAD = 0.27
_FAINT_LEAD = 0.45
# Only harmonies have no lead: a lone singer the tracker fails on still has one.
_CHOIR_SHARE = 0.4
# Stretches without a lead this close are one, and shorter ones are charted.
_FREE_JOIN_S = 8.0
_FREE_MIN_S = 6.0
# Chords make the tracker hear a note far below them that nobody sings. The
# fundamental of a voice is no more than this (dB) under the loudest partial:
# sung notes measured 37 at most, one heard in a chord 82.
_PHANTOM_DB = 50.0
# A clear attack, as measure_attack hears it: songs' syllables measured about this.
_CLEAR_ATTACK = 0.37
# Stronger ones count for more, up to this many times.
_STRONGEST_ATTACK = 1.8
# Quick syllables often start on a weak attack, but the voice dips before them. A
# dip this deep (dB), between the loudest of these frames either side of it, makes
# one this strong as good as a clear one, and a deeper one better. Without a new
# attack it is only a held note fading and swelling. In six songs JOYSOUND has
# charted, this finds 44 more of its 2668 notes, and 11 it lacks.
_SYLLABLE_DIP_DB = 5.0
_DIP_REACH_FRAMES = 10
_WEAK_ATTACK = 0.35
# Shallower dips than this share of it say nothing.
_LEAST_DIP = 2 / 3
# The voice is back this long after the bottom of the dip.
_DIP_RISE_FRAMES = 4
# A note held this long pulses with vibrato: a dip there with others this deep (dB)
# this many frames before and after it starts no syllable, short of an attack this strong.
_VIBRATO_NOTE_FRAMES = 100
_PULSE_DB = 2.5
_PULSE_FRAMES = range(15, 26)
_PULSE_ATTACK = 0.8
# Notes on one pitch are one held note when they are this near each other and the
# next has no clearer attack than this (1 being a clear one) and no deeper dip (dB)
# before it: a new syllable has one or the other. Of 26 such joins in a song
# JOYSOUND has charted, it holds the note through 23 and starts anew at one.
_HELD_GAP_FRAMES = 12
_HELD_ATTACK = 0.4
_HELD_DIP_DB = 4.5
# An attack or a dip this close to where the next starts belongs to it.
_SEAM_FRAMES = 6
# A hop to the octave and back this short within a held note is another voice, or
# the tracker's mistake.
_OCTAVE_HOP_FRAMES = 30
# Bars start a touch before the attack peaks, where the consonant begins.
_LEAD_S = 0.02


@dataclass
class SungCurve:
    """The vocals, one row per HOP_S."""

    midi: np.ndarray  # pitch, as a fractional MIDI note
    confidence: np.ndarray  # how sure the tracker is of it, 0-1
    level: np.ndarray  # loudness in dB, 0 being the song's loud singing
    attack: np.ndarray  # how sharply the sound changes: syllables starting
    tuning: float = 0.0  # how far the recording sits from A = 440 Hz, in semitones
    # The pitch an octave off, where the tracker is nearly as sure of that; else NaN.
    other_octave: np.ndarray | None = None
    # In harmonies, how likely each of _PITCHES is sung, 0-1; elsewhere zeros.
    voices: np.ndarray | None = None


def measure_level(vocals: np.ndarray, frames: int) -> np.ndarray:
    """Loudness of each frame in dB, relative to the song's loud singing."""
    window = 400
    power = np.array([np.mean(f * f) for f in _framed(vocals, frames, window)])
    level = 10 * np.log10(power + 1e-10)
    return level - np.percentile(level, 95)


def measure_attack(vocals: np.ndarray, frames: int) -> np.ndarray:
    """How much louder each frame's spectrum gets over 30 ms, over the bands of
    a voice: high where a syllable starts, consonants included.

    Each band is held against the loudest of it and its neighbours before, so
    harmonics moving between bands with vibrato do not pass for attacks.
    """
    window = 512
    freqs = np.fft.rfftfreq(window, 1 / SAMPLERATE)
    edges = np.geomspace(100, 7500, 41)
    bands = np.stack(
        [(freqs >= lo) & (freqs < max(hi, lo + 32)) for lo, hi in zip(edges, edges[1:])], axis=1
    ).astype(np.float32)
    hann = np.hanning(window)
    framed = _framed(vocals, frames, window)
    # A batch at a time: a whole song's spectra at once is over 100 MB.
    energy = np.concatenate(
        [
            np.abs(np.fft.rfft(framed[i : i + 1024] * hann, axis=1)) @ bands
            for i in range(0, frames, 1024)
        ]
    )
    log_energy = np.log(energy + 0.01 * np.percentile(energy, 95) + 1e-9)
    around = np.pad(log_energy, ((0, 0), (1, 1)), mode="edge")
    before = np.maximum(np.maximum(around[:, :-2], around[:, 1:-1]), around[:, 2:])
    rise = np.maximum(log_energy[3:] - before[:-3], 0).mean(axis=1)
    attack = np.zeros(frames)
    attack[2 : 2 + len(rise)] = rise[: max(0, frames - 2)]
    return attack


def hear_other_octave(
    likelihoods: np.ndarray, bin_notes: np.ndarray, midi: np.ndarray, confidence: np.ndarray
) -> np.ndarray:
    """SungCurve.other_octave, from the tracker's likelihood of each of bin_notes a frame."""
    other = np.full(len(midi), np.nan)
    likeliest = np.maximum(_EITHER_OCTAVE * confidence, 1e-9)
    for octave in (midi - 12, midi + 12):
        near = np.abs(bin_notes[None] - octave[:, None]) <= _VOICE_REACH
        likelihood = np.where(near, likelihoods, 0.0).max(axis=1)
        other = np.where(likelihood >= likeliest, octave, other)
        likeliest = np.maximum(likeliest, likelihood)
    return other


def hear_voices(
    vocals: np.ndarray,
    likelihoods: np.ndarray,
    bin_notes: np.ndarray,
    confidence: np.ndarray,
    tuning: float,
) -> np.ndarray:
    """SungCurve.voices, from the tracker's likelihood of each of bin_notes a frame."""
    tracked = likelihoods.any(axis=1)
    unsure = _average(tracked & (confidence < _MIN_CONFIDENCE), _CHORD_STRETCH_FRAMES)
    share = unsure / np.maximum(_average(tracked, _CHORD_STRETCH_FRAMES), 1e-9)
    near = [np.abs(bin_notes - pitch) <= _VOICE_REACH for pitch in _PITCHES + tuning]
    voices = np.stack(
        [_average(likelihoods[:, bins], _CHORD_FRAMES).max(axis=1) for bins in near], axis=1
    )
    voices[~_sounding(vocals, len(voices), _PITCHES + tuning)] = 0.0
    likely = voices.max(axis=1) >= _CHORD_LIKELIHOOD
    voices[~(tracked & (share >= _CHORD_UNSURE_SHARE) & likely)] = 0.0
    return voices


def _sounding(vocals: np.ndarray, frames: int, pitches: np.ndarray) -> np.ndarray:
    """Whether the fundamental of each pitch is there to be heard, frame by frame."""
    window = 2048
    freqs = np.fft.rfftfreq(window, 1 / SAMPLERATE)
    centres = 440 * 2 ** ((pitches - 69) / 12)
    reach = np.maximum(freqs[1], centres * (2 ** (_VOICE_REACH / 12) - 1))
    near = [np.abs(freqs - centre) <= width for centre, width in zip(centres, reach)]
    hann = np.hanning(window)
    framed = _framed(vocals, frames, window)
    sounding = np.zeros((frames, len(pitches)), dtype=bool)
    for i in range(0, frames, 1024):
        spectra = np.abs(np.fft.rfft(framed[i : i + 1024] * hann, axis=1))
        fundamentals = np.stack([spectra[:, bins].max(axis=1) for bins in near], axis=1)
        quietest = spectra.max(axis=1, keepdims=True) * 10 ** (-_PHANTOM_DB / 20)
        sounding[i : i + 1024] = fundamentals > quietest
    return sounding


def _average(rows: np.ndarray, width: int) -> np.ndarray:
    """Each row averaged with those around it, `width` in all."""
    before = width // 2
    padding = ((before + 1, before),) + ((0, 0),) * (rows.ndim - 1)
    sums = np.cumsum(np.pad(rows.astype(float), padding), axis=0)
    return (sums[width:] - sums[:-width]) / width


def _framed(vocals: np.ndarray, frames: int, window: int) -> np.ndarray:
    """Windows centred on each frame's time, padded with silence at the ends."""
    padded = np.pad(vocals, (window // 2, window + max(0, frames * _HOP - len(vocals))))
    return np.lib.stride_tricks.sliding_window_view(padded, window)[::_HOP][:frames]


def cut_notes(curve: SungCurve) -> list[Note]:
    """The notes sung, pitched on the recording's own tuning."""
    sung = _sung_frames(curve)
    if not sung.any():
        return []
    pitches = _PITCHES + curve.tuning
    found = []
    for start, end, pitch in _best_notes(curve, sung, pitches):
        voiced = np.nonzero(sung[start:end])[0]
        if len(voiced) == 0:
            continue
        end = start + int(voiced[-1]) + 1
        if end - start >= _MIN_NOTE_FRAMES:
            found.append((start, end, pitch))
    notes = []
    for start, end, pitch in _join_pulses(_join_held(found, curve), curve):
        begin_s = max(0.0, start * HOP_S - _LEAD_S)
        notes.append(Note(begin_s, end * HOP_S - begin_s, float(pitches[pitch])))
    # The early start must not reach back into the note before.
    for note, after in zip(notes, notes[1:]):
        note.length = min(note.length, after.start - note.start)
    return notes


def _join_held(notes: list[tuple[int, int, int]], curve: SungCurve) -> list[tuple[int, int, int]]:
    """The notes, as _best_notes gives them, with each held one in one piece."""
    strength = _attack_strength(curve.attack)

    def touching(note: tuple[int, int, int], after: tuple[int, int, int]) -> bool:
        return after[0] - note[1] <= _HELD_GAP_FRAMES

    def held_on(note: tuple[int, int, int], after: tuple[int, int, int]) -> bool:
        first = min(note[1], after[0] - _SEAM_FRAMES)
        around = slice(max(0, first), after[0] + _SEAM_FRAMES)
        dip = np.median(curve.level[note[0] : note[1]]) - curve.level[around].min()
        return (
            note[2] == after[2]
            and touching(note, after)
            and strength[around].max() < _HELD_ATTACK
            and dip < _HELD_DIP_DB
        )

    def hops(note: tuple[int, int, int], hop: tuple[int, int, int]) -> bool:
        return (
            abs(hop[2] - note[2]) == 12
            and hop[1] - hop[0] <= _OCTAVE_HOP_FRAMES
            and touching(note, hop)
        )

    joined: list[tuple[int, int, int]] = []
    for note in notes:
        if (
            len(joined) > 1
            and joined[-2][2] == note[2]
            and hops(joined[-2], joined[-1])
            and touching(joined[-1], note)
        ):
            _, hop_end, _ = joined.pop()
            joined[-1] = (joined[-1][0], hop_end, note[2])
        if joined and held_on(joined[-1], note):
            joined[-1] = (joined[-1][0], note[1], note[2])
        else:
            joined.append(note)
    return joined


def _join_pulses(notes: list[tuple[int, int, int]], curve: SungCurve) -> list[tuple[int, int, int]]:
    """The notes, with long ones cut at the pulses of their vibrato in one piece."""
    strength = _highest_near(_attack_strength(curve.attack), _SEAM_FRAMES)
    dips = np.pad(_dips(curve.level), _PULSE_FRAMES[-1])
    pulse = np.minimum(
        *(np.max([np.roll(dips, side * lag) for lag in _PULSE_FRAMES], axis=0) for side in (-1, 1))
    )
    pulsing = _highest_near(pulse, _SEAM_FRAMES)[_PULSE_FRAMES[-1] :] >= _PULSE_DB

    def touching(note: tuple[int, int, int], after: tuple[int, int, int]) -> bool:
        return note[2] == after[2] and after[0] - note[1] <= _HELD_GAP_FRAMES

    joined: list[tuple[int, int, int]] = []
    for i, note in enumerate(notes):
        if i == 0 or not touching(notes[i - 1], note):
            last = i
            while last + 1 < len(notes) and touching(notes[last], notes[last + 1]):
                last += 1
            long = notes[last][1] - note[0] >= _VIBRATO_NOTE_FRAMES
        elif long and pulsing[note[0]] and strength[note[0]] < _PULSE_ATTACK:
            joined[-1] = (joined[-1][0], note[1], note[2])
            continue
        joined.append(note)
    return joined


def loud_enough(level: np.ndarray) -> np.ndarray:
    """Which frames may be sung at all, whatever their pitch."""
    return level > _QUIET_DB


def free_sections(curve: SungCurve) -> list[tuple[float, float]]:
    """Where voices sing but none leads, as (start, end): there is no one melody to chart."""
    harmony = _in_harmony(curve)
    if not harmony.any():
        return []
    loud = loud_enough(curve.level)
    clarity = np.where(harmony, curve.voices.max(axis=1), curve.confidence)
    around = np.maximum(_average(loud, _LEAD_FRAMES), 1e-9)
    lead = _average(clarity * loud, _LEAD_FRAMES) / around
    choir = _average(harmony & loud, _LEAD_FRAMES) / around >= _CHOIR_SHARE
    faint = [
        (start, end)
        for start, end in _runs(loud & (lead < _FAINT_LEAD), int(_FREE_JOIN_S / HOP_S))
        if (loud & choir & (lead < _NO_LEAD))[start:end].any()
    ]
    return [(a * HOP_S, b * HOP_S) for a, b in faint if (b - a) * HOP_S >= _FREE_MIN_S]


def _runs(frames: np.ndarray, gap: int) -> list[tuple[int, int]]:
    """The (first, end) frames of each run of True, joined over gaps of up to `gap`."""
    at = np.flatnonzero(frames)
    if len(at) == 0:
        return []
    breaks = np.flatnonzero(np.diff(at) > gap + 1)
    firsts, lasts = np.r_[at[0], at[breaks + 1]], np.r_[at[breaks], at[-1]]
    return [(int(a), int(b) + 1) for a, b in zip(firsts, lasts)]


def _sung_frames(curve: SungCurve) -> np.ndarray:
    level = curve.level
    padded = np.pad(level, (_TAIL_FRAMES, 0), constant_values=-np.inf)
    recent = np.lib.stride_tricks.sliding_window_view(padded, _TAIL_FRAMES + 1).max(axis=1)
    pitched = np.isfinite(curve.midi) & (curve.confidence >= _MIN_CONFIDENCE)
    return (pitched | _in_harmony(curve)) & loud_enough(level) & (level > recent - _TAIL_DB)


def _in_harmony(curve: SungCurve) -> np.ndarray:
    """Which frames several voices sing, as hear_voices found."""
    if curve.voices is None:
        return np.zeros(len(curve.midi), dtype=bool)
    return curve.voices.any(axis=1)


def _attack_strength(attack: np.ndarray) -> np.ndarray:
    """0 away from attacks, about 1 at the peak of a clear one."""
    return np.where(
        attack >= _highest_near(attack, 3),
        np.minimum(attack / _CLEAR_ATTACK, _STRONGEST_ATTACK),
        0.0,
    )


def _syllable_strength(curve: SungCurve) -> np.ndarray:
    """_attack_strength, with weak attacks the voice dips before made clear ones."""
    strength = _attack_strength(curve.attack)
    dip = _dips(curve.level) / _SYLLABLE_DIP_DB
    dip = np.r_[np.zeros(_DIP_RISE_FRAMES), dip][: len(strength)]
    new = (dip >= _LEAST_DIP) & (_highest_near(strength, 7) >= _WEAK_ATTACK)
    return np.where(new, np.maximum(strength, np.minimum(dip, _STRONGEST_ATTACK)), strength)


def _dips(level: np.ndarray) -> np.ndarray:
    """How deep (dB) the voice dips, at the bottom of each dip; elsewhere zeros."""
    level = _average(np.maximum(level, _QUIET_DB), 3)
    reach = _DIP_REACH_FRAMES
    padded = np.pad(level, reach, mode="edge")
    loudest = np.lib.stride_tricks.sliding_window_view(padded, reach + 1).max(axis=1)
    depth = np.minimum(loudest[:-reach], loudest[reach:]) - level
    return np.where(level <= -_highest_near(-level, 4), depth, 0.0)


def _highest_near(values: np.ndarray, frames: int) -> np.ndarray:
    """The highest value within `frames` of each."""
    padded = np.pad(values, frames, mode="edge")
    return np.lib.stride_tricks.sliding_window_view(padded, 2 * frames + 1).max(axis=1)


def _out_of_key(curve: SungCurve, sung: np.ndarray) -> np.ndarray:
    """What each pitch costs per frame for being little sung in this song."""
    # Averaged over a cycle of vibrato, whose extremes are held longest of it.
    midi = np.where(np.isfinite(curve.midi), curve.midi, 0.0)
    kernel = np.ones(_VIBRATO_FRAMES)
    counted = np.convolve(sung, kernel, "same")
    centre = np.convolve(midi * sung, kernel, "same") / np.maximum(counted, 1)
    steady = sung & (np.abs(np.gradient(centre)) < 0.05)
    counts = np.bincount(
        np.round(centre[steady] - curve.tuning).astype(int) % 12, minlength=12
    ).astype(float)
    share = counts / max(counts.max(), 1.0)
    return _OUT_OF_KEY * (1 - np.minimum(1.0, share[_PITCHES % 12] / _IN_KEY_SHARE))


def _best_notes(
    curve: SungCurve, sung: np.ndarray, pitches: np.ndarray
) -> list[tuple[int, int, int]]:
    """The cheapest run of notes over the song: (first frame, end frame, pitch index).

    A note is a column of states: one for each frame of its attack, then one it
    stays in. Only two choices need remembering per frame to trace the best run
    back: which state each new note would come from, and whether a held note was
    already past its attack.
    """
    frames, count = len(sung), len(pitches)
    held = _ATTACK_FRAMES
    midi = np.where(np.isfinite(curve.midi), curve.midi, 0.0)
    off = np.minimum(np.abs(midi[:, None] - pitches[None]), _MAX_OFF)
    if curve.other_octave is not None:
        # Either octave will do; new notes costing, the search stays on the one held.
        octave_off = np.abs(curve.other_octave[:, None] - pitches[None])
        off = np.fmin(off, octave_off + _LESS_LIKELY_OCTAVE)
    harmony = _in_harmony(curve)
    if harmony.any():
        # Any voice of a harmony will do; new notes costing, the search keeps to one.
        heard = curve.voices[harmony]
        off[harmony] = _MAX_OFF * (1 - heard / heard.max(axis=1, keepdims=True))
    off += _out_of_key(curve, sung)
    voiced = sung[:, None]
    held_cost = np.where(voiced, off, _UNSUNG)
    attack_cost = np.where(voiced, off * _ATTACK_WEIGHT, _UNSUNG / 2)
    silence_cost = np.where(sung, _MISSED, 0.0)
    bonus = _ATTACK_BONUS * _syllable_strength(curve)
    from_note = _NEW_NOTE - bonus
    from_silence = np.maximum(_FROM_SILENCE - bonus / 2, 0.0)

    cost = np.full((count, held + 1), np.inf)
    silence = 0.0
    was_held = np.zeros((frames, count), dtype=bool)
    # A state is pitch index * (held + 1) + frames into the note; -1 is silence.
    entered_from = np.full(frames, -1)
    silent_from = np.full(frames, -1)

    def best_ending() -> tuple[float, int]:
        """The cheapest note that is long enough to end now."""
        ready = cost[:, _MIN_NOTE_FRAMES:]
        pitch, age = divmod(int(ready.argmin()), ready.shape[1])
        return ready[pitch, age], pitch * (held + 1) + _MIN_NOTE_FRAMES + age

    for i in range(frames):
        ending, state = best_ending()
        entry = silence + from_silence[i]
        if ending + from_note[i] <= entry:
            entry, entered_from[i] = ending + from_note[i], state
        if ending < silence:
            silence, silent_from[i] = ending, state
        silence += silence_cost[i]

        was_held[i] = cost[:, held] <= cost[:, held - 1]
        after = np.empty_like(cost)
        after[:, 0] = entry
        after[:, 1:held] = cost[:, : held - 1]
        after[:, held] = np.minimum(cost[:, held], cost[:, held - 1])
        after[:, :held] += attack_cost[i][:, None]
        after[:, held] += held_cost[i]
        cost = after

    ending, state = best_ending()
    if silence <= ending:
        state = -1
    notes = []
    i = frames - 1
    while i >= 0:
        if state < 0:
            state = int(silent_from[i])
            i -= 1
            continue
        pitch, age = divmod(state, held + 1)
        end = i + 1
        while age == held:
            if not was_held[i, pitch]:
                age -= 1
            i -= 1
        start = i - age
        notes.append((start, end, pitch))
        state = int(entered_from[start])
        i = start - 1
    return notes[::-1]
