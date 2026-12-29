"""Note charts: the melody of a song as notes to sing, and how well a singer hits them.

A chart is what karaoke machines draw as bars to sing along to. Videos carry
none, so one is made from a song's vocals: separated out of the song itself
(processing_manager.py) or, for a karaoke track, out of its original
recording (chart_manager.py), then pitch-tracked by the stem worker and cut into notes
(note_cutting.py). Charts are drawn shifted by the same offset as the lyrics.

As on karaoke machines, a chart is the lead's melody alone: backing vocals, which
lyrics put in parentheses, have no notes, and where many sing and none leads is a
free section, shown as one and not scored.
"""

import json
from dataclasses import dataclass

import numpy as np

# 2: notes on the recording's own tuning, cut by syllable (note_cutting.py).
CHART_VERSION = 2


@dataclass
class Note:
    start: float
    length: float
    # A MIDI note, fractional where the recording is not tuned to A = 440 Hz.
    pitch: float
    # In a duet, who sings it (duet.py).
    singer: int | None = None

    @property
    def end(self) -> float:
        return self.start + self.length


def to_json(notes: list[Note], source: str, **extra) -> str:
    """The stored form: notes as [start, length, pitch] rows, in recording time,
    and in a duet the singer of each."""
    if any(n.singer for n in notes):
        extra["singers"] = [n.singer for n in notes]
    return json.dumps(
        {
            "version": CHART_VERSION,
            "source": source,
            "notes": [[round(n.start, 3), round(n.length, 3), round(n.pitch, 2)] for n in notes],
            **extra,
        }
    )


def from_json(text: str | None) -> list[Note]:
    if not text:
        return []
    try:
        stored = json.loads(text)
        notes = from_rows(stored.get("notes", []))
    except (ValueError, AttributeError):
        return []
    for note, singer in zip(notes, stored.get("singers", [])):
        note.singer = singer
    return notes


def from_rows(rows: list[list[float]]) -> list[Note]:
    """Notes from [start, length, pitch] rows, as stored and as the stem worker sends them."""
    return [Note(float(t), float(d), float(p)) for t, d, p in rows]


def outside(notes: list[Note], spans: list[tuple[float, float]]) -> list[Note]:
    """The notes that are not mostly within the (start, end) spans."""

    def within(note: Note) -> float:
        return sum(max(0.0, min(note.end, end) - max(note.start, start)) for start, end in spans)

    return [note for note in notes if within(note) <= note.length / 2]


def fold_octave(sung: float, target: float) -> float:
    """The sung note moved by octaves to sit nearest the target.

    A man singing a woman's melody an octave down is singing it right.
    """
    return sung + 12 * round((target - sung) / 12)


class MelodyIndex:
    """Looks up which chart note, if any, is sounding at a moment."""

    def __init__(self, notes: list[Note], offset: float = 0.0) -> None:
        self.notes = notes
        self._starts = np.array([n.start + offset for n in notes])
        self._ends = np.array([n.end + offset for n in notes])
        self._pitches = np.array([n.pitch for n in notes], dtype=float)

    def __len__(self) -> int:
        return len(self.notes)

    def at(self, position: float) -> int | None:
        """Index of the note sounding at position, in video time, or None."""
        i = int(np.searchsorted(self._starts, position, side="right")) - 1
        if i >= 0 and position < self._ends[i]:
            return i
        return None

    def nearest_pitch(self, position: float) -> float:
        """The pitch of the note sounding at position, or the nearest in time."""
        i = int(np.searchsorted(self._starts, position, side="right"))
        near = [j for j in (i - 1, i) if 0 <= j < len(self)]
        return self.pitch(
            min(near, key=lambda j: max(self._starts[j] - position, position - self._ends[j]))
        )

    def start(self, i: int) -> float:
        return float(self._starts[i])

    def pitch(self, i: int) -> float:
        return float(self._pitches[i])

    def length(self, i: int) -> float:
        return float(self._ends[i] - self._starts[i])
