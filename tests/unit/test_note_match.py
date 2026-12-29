"""Tests for the tally of a song's notes sung, and the sections it is shown in."""

import numpy as np
import pytest

from ganja.lib.chart import MelodyIndex, Note
from ganja.lib.note_match import NoteMatch, split_sections, sung_line


def _melody(*spans):
    return MelodyIndex([Note(start, end - start, 60) for start, end in spans], 0.0)


def test_a_song_is_parted_at_its_rests():
    verse = [(t, t + 0.9) for t in range(0, 12)]
    chorus = [(t, t + 0.9) for t in range(15, 27)]

    assert split_sections(_melody(*verse, *chorus)) == [(0, 11.9), (15, 26.9)]


def test_a_rest_near_either_end_does_not_make_a_scrap_of_a_section():
    spans = [(0, 1), (5, 6), *((t, t + 0.9) for t in range(6, 18)), (21, 22)]

    assert split_sections(_melody(*spans)) == [(0, 22)]


def test_a_long_run_without_rests_is_parted_at_its_longest_breath():
    spans = [(t, t + 0.9) for t in range(0, 40)]
    spans[19] = (19, 19.4)

    sections = split_sections(_melody(*spans))

    assert (sections[0][0], sections[-1][1]) == (0, pytest.approx(39.9))
    assert 19.4 in [end for _, end in sections]
    assert all(8 <= end - start <= 24 for start, end in sections)


def test_hits_and_lean_tell_near_misses_from_wrong_notes():
    match = NoteMatch(_melody((0, 1), (1, 2), (2, 3)))
    for i in range(50):
        match.add(i / 50, 60.2, 0.02)
        match.add(1 + i / 50, 72.2, 0.02)  # an octave up counts
        match.add(2 + i / 50, 64.0, 0.02)

    assert match.hits() == pytest.approx([1, 1, 0], abs=0.01)
    assert match.lean == pytest.approx(0.2)
    assert match.hit(0, 3) == pytest.approx(2 / 3, abs=0.01)
    assert match.hit(5, 9) is None


def test_a_note_still_going_on_is_not_judged_yet():
    match = NoteMatch(_melody((0, 1), (1, 2)))

    assert match.last_ended(1.5) == 1.0
    assert match.last_ended(2.5) == 2.5


def test_the_sung_line_breaks_where_nobody_sings():
    positions = np.arange(0, 1, 0.02)
    notes = np.where(positions < 0.5, 72.0, np.nan)

    line = sung_line(positions, notes, _melody((0, 1)))

    assert line[0] == [0.0, 60.0]
    assert line[-1][1] is None
    assert [note for _, note in line].count(None) == 1
