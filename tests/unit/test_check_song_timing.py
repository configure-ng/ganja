"""Tests for the check of songs' lyrics and notes against their singing."""

import numpy as np

from scripts.check_song_timing import lines_together, measure

# Sung for ten seconds, silent for ten.
SUNG = np.arange(1000) < 500


def test_words_and_notes_on_the_singing_reach_full_marks():
    spans = [(second, second + 0.8) for second in range(10)]

    measures = measure(SUNG, spans, spans, [])

    assert measures["words in singing"] == measures["notes in singing"] == 100
    assert measures["singing with words"] >= 98


def test_words_piled_up_in_one_place_leave_the_singing_without():
    """As they were when the speech model was garbled."""
    measures = measure(SUNG, [(4.0, 5.0)], [(4.0, 5.0)], [])

    assert measures["singing with words"] == 10


def test_words_in_a_silence_are_not_in_singing():
    assert measure(SUNG, [(9.0, 11.0)], [], [])["words in singing"] == 50


def test_singing_nobody_leads_needs_no_notes():
    assert measure(SUNG, [], [(0.0, 5.0)], [(5.0, 10.0)])["singing with notes"] == 100


def test_lines_that_light_up_together_are_counted():
    assert lines_together([{"t": 1.0}, {"t": 2.0}, {"t": 2.0}, {"t": 3.0}]) == 1
