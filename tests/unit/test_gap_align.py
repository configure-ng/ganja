"""Tests for lines aligned again between those already placed."""

import pytest

from ganja.lib.chart import Note
from ganja.lib.gap_align import (
    Gap,
    close_gap,
    drop_overlaid,
    drop_silent,
    drop_squeezed,
    find_gaps,
)

LINES = ["one two three", "four five six", "seven eight nine"]


def _line(i: int, start: float, end: float, source: str = "align") -> dict:
    step = (end - start) / 3
    words = [
        {"word": w, "start": start + k * step, "end": start + (k + 1) * step}
        for k, w in enumerate(LINES[i].split())
    ]
    return {
        "line_id": i,
        "text": LINES[i],
        "words": words,
        "start": start,
        "end": end,
        "source": source,
    }


def _missing(i: int) -> dict:
    return {"line_id": i, "text": "", "words": [], "start": 13.0, "end": 16.0, "source": "interp"}


def _words(*lines: dict) -> list[dict]:
    return [dict(w) for line in lines for w in line["words"]]


SUNG = [Note(10.0, 9.0, 60.0)]
GAP = Gap(0, 2, [1], 9.7, 19.3)


def test_a_missing_line_is_looked_for_between_its_neighbours():
    placed = [_line(0, 10.0, 13.0), _missing(1), _line(2, 16.0, 19.0)]

    assert find_gaps(placed, "lrclib", 60.0) == [GAP]


def test_a_line_timed_by_its_cue_alone_is_aligned_too():
    placed = [_line(0, 10.0, 13.0), _line(1, 13.0, 16.0), _line(2, 16.0, 19.0, "lrclib")]

    assert find_gaps(placed, "lrclib", 60.0) == [Gap(1, 2, [2], 12.7, 21.5)]


def test_with_every_line_placed_there_is_nothing_to_do():
    assert find_gaps([_line(i, 10.0 + 3 * i, 13.0 + 3 * i) for i in range(3)], "lrclib", 60) == []


def test_the_missing_line_is_put_where_it_was_aligned():
    placed = [_line(0, 10.0, 13.0), _missing(1), _line(2, 16.0, 19.0)]
    words = _words(_line(0, 10.0, 13.0), _line(1, 13.0, 16.0), _line(2, 16.0, 19.0))

    closed = close_gap(placed, GAP, words, LINES, LINES, SUNG)

    assert (closed[1]["text"], closed[1]["start"]) == (LINES[1], 13.0)
    assert closed[1]["end"] == pytest.approx(16.0)


def test_a_line_held_over_the_missing_one_makes_way():
    placed = [_line(0, 10.0, 16.0), _missing(1), _line(2, 16.0, 19.0)]
    words = _words(_line(0, 10.0, 13.0), _line(1, 13.0, 16.0), _line(2, 16.0, 19.0))

    closed = close_gap(placed, GAP, words, LINES, LINES, SUNG)

    assert closed[0]["end"] == pytest.approx(13.0)


def test_a_line_with_no_room_to_be_sung_stays_missing():
    placed = [_line(0, 10.0, 13.0), _missing(1), _line(2, 13.2, 19.0)]
    words = _words(_line(0, 10.0, 13.0), _line(1, 13.0, 13.2), _line(2, 13.2, 19.0))

    assert not close_gap(placed, GAP, words, LINES, LINES, SUNG)[1]["words"]


def test_a_line_aligned_far_from_its_cue_stays_at_the_cue():
    placed = [_line(0, 10.0, 11.0), _line(1, 11.0, 12.0, "lrclib"), _line(2, 18.0, 19.0)]
    words = _words(_line(0, 10.0, 11.0), _line(1, 16.0, 18.0), _line(2, 18.0, 19.0))

    assert close_gap(placed, GAP, words, LINES, LINES, SUNG) == placed


def test_a_line_squeezed_into_no_time_is_not_placed():
    squeezed = drop_squeezed([_line(0, 10.0, 13.0), _line(1, 13.0, 13.1), _line(2, 13.1, 16.0)])

    assert [bool(obj["words"]) for obj in squeezed] == [True, False, True]


def test_a_line_put_in_a_solo_before_it_is_sung_is_looked_for_again():
    lines = [_line(0, 0.0, 4.0), _line(1, 4.0, 8.0), _line(2, 33.0, 36.0)]
    notes = [Note(0.0, 4.2, 60), Note(30.0, 2.5, 60), Note(33.0, 3.0, 60)]

    assert not drop_silent(lines, notes)[1]["words"]
    # With no singing left over, it may be spoken.
    assert drop_silent(lines, [notes[0], notes[2]]) == lines


def test_a_line_of_a_verse_left_out_does_not_lie_over_another():
    line = _line(0, 20.0, 23.0)  # like the refrain at 10 s, whose verse is not sung here
    placed = [_line(0, 10.0, 13.0), _line(1, 13.0, 16.0), _missing(2), _line(0, 13.2, 15.8)]

    assert [bool(o["words"]) for o in drop_overlaid(placed)] == [True, True, False, False]
    assert drop_overlaid([*placed[:3], line]) == [*placed[:3], line]


def test_two_voices_at_once_both_stay():
    both = [_line(0, 10.0, 13.0), _line(1, 10.0, 13.0), _line(2, 13.0, 16.0)]

    assert drop_overlaid(both) == both
