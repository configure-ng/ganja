"""Tests for fitting lyric word timings to when the vocals are sung."""

import pytest

from pikaraoke.lib.chart import Note
from pikaraoke.lib.sung_timing import fit_to_singing, sung_stretches

# The opening of Suki Sa: "好きさ" is sung at 1.16-2.76 s and "しびれるほど" at
# 4.96-7.52 s, as the chart's notes have it.
NOTES = [
    Note(1.16, 0.35, 60),
    Note(1.69, 0.45, 58),
    Note(2.14, 0.62, 57),
    Note(4.96, 0.42, 56),
    Note(5.38, 0.58, 55),
    Note(5.99, 0.67, 53),
    Note(6.66, 0.86, 54),
]


def _line(*words):
    return {
        "text": "".join(w for w, _, _ in words),
        "start": words[0][1],
        "end": words[-1][2],
        "words": [{"word": w, "start": s, "end": e} for w, s, e in words],
    }


def _timings(line):
    return [(w["word"], round(w["start"], 2), round(w["end"], 2)) for w in line["words"]]


def test_notes_close_together_are_one_sung_stretch():
    assert sung_stretches(NOTES) == [(1.16, pytest.approx(2.76)), (4.96, pytest.approx(7.52))]


def test_a_word_timed_across_a_pause_starts_where_the_singing_resumes():
    # Whisper's timings: "しびれる" from 1.96 s, through the pause, as "さ" ended.
    line = _line(
        ("好き", 0.9, 1.54), ("さ", 1.65, 1.96), ("しびれる", 1.96, 5.78), ("ほど", 6.62, 6.74)
    )

    fit_to_singing([line], NOTES)

    assert _timings(line) == [
        # Started before the singing: starts with it, and lasts until the next word.
        ("好き", 1.16, 1.65),
        # Held until the singing stops.
        ("さ", 1.65, 2.76),
        ("しびれる", 4.96, 6.62),
        # The last word is held to the end of its note.
        ("ほど", 6.62, 7.52),
    ]
    assert (line["start"], line["end"]) == (1.16, pytest.approx(7.52))


def test_a_word_ending_in_a_pause_ends_where_the_singing_stopped():
    line = _line(("好きさ", 1.2, 4.0))

    fit_to_singing([line], NOTES)

    assert _timings(line) == [("好きさ", 1.2, 2.76)]


def test_without_notes_the_timings_are_kept():
    line = _line(("好き", 0.9, 1.54))

    fit_to_singing([line], [])

    assert _timings(line) == [("好き", 0.9, 1.54)]
