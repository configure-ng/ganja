"""Which notes a song asks for, and the key that brings them within a singer's reach."""

import numpy as np

from pikaraoke.lib.chart import Note

# The longest-held share of a chart its range is of, so one stray note of the
# pitch tracker's does not stretch it.
_TRIM = 0.02
# Keys tried either way; beyond, a transposed track sounds wrong.
_FURTHEST_SHIFT = 6


def chart_range(notes: list[Note]) -> tuple[int, int] | None:
    """The lowest and highest notes (MIDI) of a melody, or None without one."""
    if not notes:
        return None
    ordered = sorted(notes, key=lambda note: note.pitch)
    held = np.cumsum([note.length for note in ordered])
    low = ordered[int(np.searchsorted(held, _TRIM * held[-1]))]
    high = ordered[int(np.searchsorted(held, (1 - _TRIM) * held[-1]))]
    return round(low.pitch), round(high.pitch)


def suggest_key(song: tuple[int, int], singer: tuple[int, int]) -> int:
    """The smallest key change, in semitones, that fits a song to a singer best.

    The melody may be sung in any octave, as men do women's songs. A song wider
    than the singer's range is placed to overshoot it as little as possible.
    """

    def overshoot(shift: int) -> int:
        low, high = song[0] + shift, song[1] + shift
        return min(
            max(0, singer[0] - (low + octave)) + max(0, high + octave - singer[1])
            for octave in (-24, -12, 0, 12, 24)
        )

    shifts = range(-_FURTHEST_SHIFT, _FURTHEST_SHIFT + 1)
    return min(shifts, key=lambda shift: (overshoot(shift), abs(shift), shift))
