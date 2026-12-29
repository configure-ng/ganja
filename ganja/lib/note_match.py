"""How a mic's singing goes against a song's note chart, as it is sung.

The tally behind the score, the match shown for each section while singing, and
the picture of the whole song on the score page.
"""

import numpy as np

from ganja.lib.chart import MelodyIndex, fold_octave

# A chart note counts as sung in full when this share of it carries singing on
# the note: consonants, breaths and onsets take the rest.
_FULL_NOTE_SHARE = 0.6
# Singing within _NOTE_SLACK of a chart note, in semitones, is on it; beyond,
# credit falls away with _NOTE_TOLERANCE, to a tenth at a semitone off.
_NOTE_SLACK = 0.25
_NOTE_TOLERANCE = 0.35
# Mean note score mapped to 0-1 accuracy, calibrated on synthetic singing: the
# melody sung with vibrato and drift scores ~0.8, the melody a semitone off ~0.25
# and random notes ~0.1.
_NOTES_OF_NO_SKILL = 0.15
_NOTES_OF_FULL_SKILL = 0.7
# Singing this near a note leans under or over it; further off is another note.
_LEAN_WITHIN = 1.0

# The song's sections are parted by rests this long, but none is left shorter than
# this, and one longer than this is parted again at its longest rest. (Seconds.)
_SECTION_REST_S = 1.5
_SHORTEST_SECTION_S = 8.0
_LONGEST_SECTION_S = 24.0

# The sung line of the picture has a point this often.
_PICTURE_STEP_S = 0.1


class NoteMatch:
    """How much of each of a melody's notes one mic has sung."""

    def __init__(self, melody: MelodyIndex) -> None:
        self.melody = melody
        self._sung = np.zeros(len(melody))
        self._starts = np.array([melody.start(i) for i in range(len(melody))])
        self._lengths = np.array([melody.length(i) for i in range(len(melody))])
        self._leaned = 0.0
        self._leaned_s = 0.0

    def add(self, position: float, note: float, span: float) -> None:
        """Count a stretch of singing, its note in the song's own key."""
        i = self.melody.at(position)
        if i is None:
            return
        target = self.melody.pitch(i)
        off = fold_octave(note, target) - target
        past = max(0.0, abs(off) - _NOTE_SLACK)
        self._sung[i] += span * np.exp(-0.5 * (past / _NOTE_TOLERANCE) ** 2)
        if abs(off) < _LEAN_WITHIN:
            self._leaned += span * off
            self._leaned_s += span

    @property
    def lean(self) -> float:
        """How far over the notes the singing is on the whole, in semitones; under is less."""
        return self._leaned / self._leaned_s if self._leaned_s else 0.0

    def hits(self) -> np.ndarray:
        """How well each note was sung, 0-1."""
        return np.minimum(1.0, self._sung / (_FULL_NOTE_SHARE * self._lengths))

    def hit(self, start: float, end: float) -> float | None:
        """How much of the notes beginning in a stretch was hit, 0-1; None if it has none."""
        among = (self._starts >= start) & (self._starts < end)
        if not among.any():
            return None
        return float(np.average(self.hits()[among], weights=self._lengths[among]))

    def accuracy(self, start: float, end: float) -> float:
        """How well the notes beginning in a stretch were sung as a skill, 0-1."""
        skill = (self.hit(start, end) or 0.0) - _NOTES_OF_NO_SKILL
        return float(np.clip(skill / (_NOTES_OF_FULL_SKILL - _NOTES_OF_NO_SKILL), 0, 1))

    def last_ended(self, position: float) -> float:
        """A moment that parts the notes over by a position from those still to be sung."""
        going = (self._starts <= position) & (self._starts + self._lengths > position)
        return float(self._starts[going][0]) if going.any() else position


def split_sections(melody: MelodyIndex) -> list[tuple[float, float]]:
    """The song's sections, parted at its rests, as (start, end)."""
    starts = np.array([melody.start(i) for i in range(len(melody))])
    ends = starts + [melody.length(i) for i in range(len(melody))]

    def part(first: int, last: int) -> list[tuple[float, float]]:
        """The sections of the notes from first to last."""
        whole = [(float(starts[first]), float(ends[last]))]
        # The notes that may begin a section of their own.
        later = np.arange(first + 1, last + 1)
        after = ends[later - 1] - starts[first]
        left = ends[last] - starts[later]
        later = later[(after >= _SHORTEST_SECTION_S) & (left >= _SHORTEST_SECTION_S)]
        if len(later) == 0:
            return whole
        rests = starts[later] - ends[later - 1]
        longest = int(np.argmax(rests))
        is_long = ends[last] - starts[first] > _LONGEST_SECTION_S
        if rests[longest] < _SECTION_REST_S and not is_long:
            return whole
        split = int(later[longest])
        return part(first, split - 1) + part(split, last)

    return part(0, len(melody) - 1)


def sung_line(positions: np.ndarray, notes: np.ndarray, melody: MelodyIndex) -> list[list]:
    """The singing as points [moment, note], each by the melody's nearest note, octaves
    aside; the note is None where a rest begins. notes are NaN where nobody sang."""
    line: list[list] = []
    step = 0
    while step < len(positions):
        end = int(np.searchsorted(positions, positions[step] + _PICTURE_STEP_S))
        end = max(end, step + 1)
        among = notes[step:end]
        at = round(float(positions[step]), 2)
        if np.isnan(among).mean() > 0.5:
            if line and line[-1][1] is not None:
                line.append([at, None])
        else:
            note = float(np.nanmedian(among))
            line.append([at, round(fold_octave(note, melody.nearest_pitch(at)), 1)])
        step = end
    return line
