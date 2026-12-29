"""What a singer did besides hitting the notes: the analysis under a score.

Karaoke machines break a score down into the qualities of the singing. Here
they come from one mic's pitch and loudness over the song: how steadily notes
are held, how well long ones are sustained, vibrato, scoops up into notes,
loud against soft, and the lowest and highest notes reached.
"""

from dataclasses import dataclass

import numpy as np

from ganja.lib.chart import MelodyIndex, fold_octave

# A stretch of singing ends at a rest longer than this, or a leap past
# _LEAP semitones from one frame to the next.
_REST_S = 0.1
_LEAP = 1.5
# The voice's course with its vibrato averaged out: a cycle takes 0.13-0.25 s.
_VIBRATO_CYCLE_S = 0.2
# A held note: the course stays this near one pitch, in semitones, this long.
_HELD_WITHIN = 0.6
_HELD_S = 0.4
# How far the course wanders within _HELD_S, in semitones, mapped to 100-0. A
# move of _STEP or more is on its way to another note.
_STEADY, _UNSTEADY = 0.05, 0.25
_STEP = 0.9

# Chart notes at least this long are long notes, and count as sustained by the
# share sung without a break, near one pitch. The last bit may be let go.
_LONG_NOTE_S = 0.8
_LONG_NOTE_FULL_SHARE = 0.85

# Vibrato: a swing this wide (semitones each way), this fast, and regular
# enough that one cycle predicts the next, around a held note: the step from
# one note to the next swings about its course as well.
_VIBRATO_WINDOW_S = 0.5
_VIBRATO_DEPTH = (0.12, 1.5)
_VIBRATO_HZ = (4.0, 8.0)
_VIBRATO_REGULARITY = 0.5
# Vibrato on this share of the held singing earns it in full; a note of straight
# tone is no fault, so few singers carry it on everything.
_VIBRATO_FULL_SHARE = 0.25

# A scoop: a stretch starts this far under the note and slides up into it,
# rather than stepping up from a short note: this many frames lie in between.
_SCOOP = (0.7, 3.5)
_SCOOP_START_S = 0.06
_SCOOP_SETTLED_S = (0.2, 0.34)
_SCOOP_SLIDE_FRAMES = 3

# The range is of the held singing, but for this much at either end (percent):
# a stray note there is as likely the pitch tracker an octave out.
_RANGE_TRIM = 5

# Decibels between soft and loud singing, mapped to 0-100.
_FLAT_DB, _EXPRESSIVE_DB = 3.0, 12.0
_LOUDNESS_WINDOW_S = 0.3


@dataclass
class Voice:
    """One mic's singing, a frame every `hop` seconds: NaN where nobody sang."""

    positions: np.ndarray
    notes: np.ndarray
    levels: np.ndarray
    hop: float
    # The key the song was heard in at each frame, in semitones from its own.
    keys: np.ndarray | int = 0


def analyse(voice: Voice, melody: MelodyIndex | None) -> dict:
    """The qualities of the singing, 0-100 each, and what was heard.

    long_notes is None without a chart to say which notes are long, or when
    none are. low and high are MIDI notes, None when no note was held.
    """
    stretches = _stretches(voice)
    held = [part for stretch in stretches for part in _held(stretch, voice.hop)]
    vibrato_s, vibratos = _vibrato(stretches, voice.hop)
    held_s = sum(len(part) for part in held) * voice.hop
    low, high = (
        np.percentile(np.concatenate(held), [_RANGE_TRIM, 100 - _RANGE_TRIM])
        if held
        else (None, None)
    )
    return {
        "stability": _stability(stretches, voice.hop),
        "long_notes": _long_notes(voice, melody) if melody else None,
        "vibrato": _scale(vibrato_s / held_s if held_s else 0.0, 0.0, _VIBRATO_FULL_SHARE),
        "expression": _expression(voice),
        "vibratos": vibratos,
        "scoops": sum(_is_scooped(stretch, voice.hop) for stretch in stretches),
        "low": None if low is None else round(float(low)),
        "high": None if high is None else round(float(high)),
    }


def _scale(value: float, zero: float, full: float) -> int:
    """value mapped to 0-100, linearly between zero and full."""
    return int(round(100 * float(np.clip((value - zero) / (full - zero), 0, 1))))


def _stretches(voice: Voice) -> list[np.ndarray]:
    """Unbroken runs of singing, their short gaps filled in."""
    sung = np.nonzero(~np.isnan(voice.notes))[0]
    if len(sung) == 0:
        return []
    rests = np.diff(voice.positions[sung]) > _REST_S
    leaps = np.abs(np.diff(voice.notes[sung])) > _LEAP
    runs = np.split(sung, np.nonzero(rests | leaps)[0] + 1)
    return [np.interp(np.arange(run[0], run[-1] + 1), run, voice.notes[run]) for run in runs]


def _course(stretch: np.ndarray, hop: float) -> np.ndarray:
    """The stretch with vibrato averaged out."""
    width = int(round(_VIBRATO_CYCLE_S / hop))
    padded = np.pad(stretch, width // 2, mode="edge")
    return np.convolve(padded, np.ones(width) / width, mode="same")[width // 2 :][: len(stretch)]


def _held(stretch: np.ndarray, hop: float) -> list[np.ndarray]:
    """The courses of the notes held within a stretch, slides between them left out."""
    course = _course(stretch, hop)
    shortest = int(round(_HELD_S / hop))
    parts, start = [], 0
    while start + shortest <= len(course):
        end = start + shortest
        if np.ptp(course[start:end]) > _HELD_WITHIN:
            start += 1
            continue
        while end < len(course) and np.ptp(course[start : end + 1]) <= _HELD_WITHIN:
            end += 1
        parts.append(course[start:end])
        start = end
    return parts


def _stability(stretches: list[np.ndarray], hop: float) -> int:
    """How little the pitch wanders between one note and the next."""
    width = int(round(_HELD_S / hop))
    wanders = []
    for stretch in stretches:
        if len(stretch) < width:
            continue
        windows = np.lib.stride_tricks.sliding_window_view(_course(stretch, hop), width)
        wanders.append(np.std(windows, axis=1)[np.ptp(windows, axis=1) < _STEP])
    wander = np.concatenate(wanders) if wanders else np.zeros(0)
    return _scale(float(np.median(wander)), _UNSTEADY, _STEADY) if len(wander) else 0


def _long_notes(voice: Voice, melody: MelodyIndex) -> int | None:
    """How much of each long note was sustained, averaged over them."""
    if len(voice.positions) == 0:
        return None
    first, last = voice.positions[0], voice.positions[-1]
    notes = voice.notes - voice.keys
    shares = []
    for i in range(len(melody)):
        start, length = melody.start(i), melody.length(i)
        if length < _LONG_NOTE_S or start < first or start + length > last:
            continue
        frames = notes[
            np.searchsorted(voice.positions, start) : np.searchsorted(
                voice.positions, start + length
            )
        ]
        target = melody.pitch(i)
        on = [not np.isnan(n) and abs(fold_octave(n, target) - target) <= 1 for n in frames]
        shares.append(_longest_run(on, int(_REST_S / voice.hop)) / max(1, len(on)))
    if not shares:
        return None
    return _scale(float(np.mean(shares)), 0.0, _LONG_NOTE_FULL_SHARE)


def _longest_run(on: list[bool], slack: int) -> int:
    """The longest run of True, carried over gaps of up to `slack`."""
    longest, start, last = 0, None, None
    for i, value in enumerate(on):
        if not value:
            continue
        if last is None or i - last > slack + 1:
            start = i
        last = i
        longest = max(longest, last - start + 1)
    return longest


def _vibrato(stretches: list[np.ndarray], hop: float) -> tuple[float, int]:
    """Seconds of vibrato, and how many times it was used."""
    window = int(round(_VIBRATO_WINDOW_S / hop))
    frames, times = 0, 0
    for stretch in stretches:
        course = _course(stretch, hop)
        swing = stretch - course
        covered = np.zeros(len(stretch), dtype=bool)
        for start in range(0, len(stretch) - window + 1, 5):
            on_a_note = np.ptp(course[start : start + window]) <= _HELD_WITHIN
            if on_a_note and _is_vibrato(swing[start : start + window], hop):
                covered[start : start + window] = True
        frames += int(covered.sum())
        times += int(np.count_nonzero(np.diff(np.concatenate(([0], covered.astype(int)))) == 1))
    return frames * hop, times


def _is_vibrato(swing: np.ndarray, hop: float) -> bool:
    depth = float(np.std(swing)) * np.sqrt(2)
    if not _VIBRATO_DEPTH[0] <= depth <= _VIBRATO_DEPTH[1]:
        return False
    shortest = int(round(1 / (_VIBRATO_HZ[1] * hop)))
    longest = int(round(1 / (_VIBRATO_HZ[0] * hop)))
    likeness = [
        np.corrcoef(swing[:-lag], swing[lag:])[0, 1] for lag in range(shortest, longest + 1)
    ]
    return max(likeness) >= _VIBRATO_REGULARITY


def _is_scooped(stretch: np.ndarray, hop: float) -> bool:
    start, end = (int(round(s / hop)) for s in _SCOOP_SETTLED_S)
    if len(stretch) < end:
        return False
    settled = stretch[start:end]
    beginning = float(np.median(stretch[: int(round(_SCOOP_START_S / hop))]))
    rise = float(np.median(settled)) - beginning
    if not _SCOOP[0] <= rise <= _SCOOP[1] or np.ptp(settled) > 2 * _HELD_WITHIN:
        return False
    risen = (stretch[:start] - beginning) / rise
    return int(np.count_nonzero((risen > 0.2) & (risen < 0.8))) >= _SCOOP_SLIDE_FRAMES


def _expression(voice: Voice) -> int:
    """How far apart the soft and the loud singing are."""
    levels = voice.levels[~np.isnan(voice.notes)]
    window = int(round(_LOUDNESS_WINDOW_S / voice.hop))
    count = len(levels) // window
    if count < 2:
        return 0
    energy = np.mean(levels[: count * window].reshape(count, window) ** 2, axis=1)
    soft, loud = np.percentile(10 * np.log10(energy + 1e-12), [10, 90])
    return _scale(float(loud - soft), _FLAT_DB, _EXPRESSIVE_DB)
