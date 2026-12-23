"""Tests for a song's vocal range and the key that suits a singer."""

import pytest

from pikaraoke.lib.chart import Note
from pikaraoke.lib.vocal_range import chart_range, suggest_key


def test_the_range_is_of_the_notes_held_not_of_a_stray():
    notes = [Note(i, 1.0, 60 + i % 8) for i in range(40)] + [Note(50, 0.1, 90)]

    assert chart_range(notes) == (60, 67)
    assert chart_range([]) is None


@pytest.mark.parametrize(
    "song, singer, key",
    [
        ((60, 70), (55, 75), 0),  # within reach as it is
        ((60, 72), (55, 70), -2),  # too high
        ((50, 62), (53, 70), 3),  # too low
        ((62, 76), (48, 66), 0),  # an octave down, as men sing women's songs
        ((50, 74), (55, 74), 0),  # wider than the singer: no key helps
    ],
)
def test_the_smallest_change_that_fits_is_suggested(song, singer, key):
    assert suggest_key(song, singer) == key
