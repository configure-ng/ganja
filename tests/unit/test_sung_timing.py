"""Tests for fitting lyric word timings to when the vocals are sung."""

import pytest

from ganja.lib.chart import Note
from ganja.lib.sung_timing import (
    backing_vocals,
    fit_to_singing,
    lead_melody,
    move_silent_lines,
    share_with_lyrics,
    sung_stretches,
)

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


def test_the_share_of_the_singing_with_lyrics_up():
    notes = [Note(0.0, 10.0, 60), Note(20.0, 10.0, 60)]
    timed = [{"t": 0.0, "end": 5.0, "text": "a"}, {"t": 4.0, "end": 5.0, "text": "b"}]
    untimed = [{"t": 0.0, "text": "a"}, {"t": 10.0, "text": ""}, {"t": 25.0, "text": "b"}]

    assert share_with_lyrics(timed, notes) == 0.25
    assert share_with_lyrics(untimed, notes) == 0.75
    assert share_with_lyrics([], notes) == 0.0


def test_lyrics_with_no_notes_to_judge_them_by_are_taken():
    assert share_with_lyrics([{"t": 0.0, "text": "spoken"}], []) == 1.0
    assert share_with_lyrics([], []) == 0.0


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


def test_two_lines_put_on_the_same_singing_take_turns():
    """Bohemian Rhapsody's "Ooh" and "Ooh, yeah" lit up together."""
    ooh = _line(("Ooh", 4.96, 6.6))
    yeah = _line(("Ooh,", 3.0, 5.2), ("yeah", 6.66, 7.5))

    fit_to_singing([ooh, yeah], NOTES)

    assert _timings(ooh) == [("Ooh", 4.96, 6.6)]
    assert _timings(yeah) == [("Ooh,", 6.6, 6.66), ("yeah", 6.66, 7.52)]


def test_a_short_word_leading_into_the_singing_after_a_pause_stays_there():
    """Free Bird's "But", sung just before its first note, was put on the end of
    the line before, four seconds early."""
    notes = [Note(96.0, 1.36, 50.0), Note(101.8, 1.6, 60.0)]
    before = _line(("see", 96.55, 96.9))
    line = _line(("But", 96.91, 101.67), ("if", 101.67, 102.15))

    fit_to_singing([before, line], notes)

    assert _timings(before) == [("see", 96.55, 97.36)]
    assert _timings(line)[0] == ("But", 101.37, 101.67)
    assert line["start"] == pytest.approx(101.37)


def _silent(*silences):
    return lambda start, end: not any(a <= start and end <= b for a, b in silences)


def test_a_line_timed_in_the_silence_after_it_goes_back_onto_its_singing():
    """Bohemian Rhapsody's "just gotta get out" was timed 16 s after it was sung."""
    before = _line(("好きさ", 1.16, 2.76))
    late = _line(("しびれる", 20.0, 21.6), ("ほど", 21.6, 22.0))

    move_silent_lines([before, late], NOTES, _silent((7.6, 60.0)))

    assert _timings(late) == [("しびれる", 4.96, 6.56), ("ほど", 6.56, 6.96)]
    assert (late["start"], round(late["end"], 2)) == (4.96, 6.96)


def test_a_silent_line_does_not_take_another_lines_singing():
    lines = [_line(("好きさ", 1.16, 2.76)), _line(("しびれるほど", 4.96, 7.52))]
    late = _line(("oh", 20.0, 21.0))

    move_silent_lines([*lines, late], NOTES, _silent((7.6, 60.0)))

    assert _timings(late) == [("oh", 20.0, 21.0)]


def test_a_spoken_line_has_no_notes_and_stays():
    spoken = _line(("hey you", 20.0, 21.0))

    move_silent_lines([spoken], NOTES, _silent())

    assert _timings(spoken) == [("hey you", 20.0, 21.0)]


def test_a_word_sung_in_turn_does_not_pass_the_one_after_it():
    """As heard: the "Ooh" before was held into the "yeah"."""
    ooh = _line(("Ooh", 4.96, 6.7))
    yeah = _line(("Ooh,", 3.0, 5.2), ("yeah", 6.66, 7.5))

    fit_to_singing([ooh, yeah], NOTES)

    assert [start for _, start, _ in _timings(yeah)] == [6.66, 6.66]


def test_a_word_ending_in_a_pause_ends_where_the_singing_stopped():
    line = _line(("好きさ", 1.2, 4.0))

    fit_to_singing([line], NOTES)

    assert _timings(line) == [("好きさ", 1.2, 2.76)]


def test_without_notes_the_timings_are_kept():
    line = _line(("好き", 0.9, 1.54))

    fit_to_singing([line], [])

    assert _timings(line) == [("好き", 0.9, 1.54)]


def test_a_word_left_behind_in_an_instrumental_break_rejoins_its_line():
    """Dust in the Wind: "Now" was put 13 s before the rest of its line."""
    notes = [Note(87.0, 2.2, 60), Note(130.13, 0.24, 60), Note(130.85, 3.8, 62)]
    line = _line(("Now", 117.3, 121.0), ("don't", 130.9, 132.0), ("hang", 132.0, 132.6))

    fit_to_singing([line], notes)

    assert line["start"] == 130.13
    assert line["words"][0]["end"] <= 130.9


# "Making a way through the crowd", held, and the next line after a piano break.
CROWD = [Note(1.0, 4.0, 60), Note(10.0, 2.0, 62)]


def test_the_last_word_put_at_the_next_lines_start_goes_back_to_its_own():
    line = _line(("the ", 2.0, 2.4), ("crowd", 9.9, 10.1))
    following = _line(("Staring", 10.1, 11.9))

    fit_to_singing([line, following], CROWD)

    assert _timings(line) == [("the ", 2.0, 2.4), ("crowd", 2.4, 5.0)]
    assert _timings(following)[0][1] == 10.1


def test_the_first_word_left_at_the_line_before_goes_on_to_its_own():
    # "Players only love you", after a rest.
    before = _line(("rain", 2.0, 5.0), ("ing", 5.0, 5.0))
    line = _line(("Players ", 5.0, 7.0), ("only", 11.0, 12.0))

    fit_to_singing([before, line], CROWD)

    assert _timings(line) == [("Players ", 10.0, 11.0), ("only", 11.0, 12.0)]


def test_the_first_word_heard_in_the_break_goes_on_to_the_rest():
    line = _line(("The ", 2.0, 3.0), ("wild ", 10.0, 11.0), ("dogs", 11.0, 12.0))

    fit_to_singing([line], CROWD)

    assert _timings(line) == [("The ", 10.0, 10.5), ("wild ", 10.5, 11.0), ("dogs", 11.0, 12.0)]


def test_a_call_before_a_rest_stays():
    line = _line(("Tonight, ", 2.0, 5.0), ("love", 10.0, 12.0))

    fit_to_singing([line], CROWD)

    assert _timings(line)[0] == ("Tonight, ", 2.0, 5.0)


def test_the_last_word_is_not_held_over_a_pause_to_the_next_line():
    line = _line(("the ", 2.0, 2.4), ("crowd", 2.4, 10.1))

    fit_to_singing([line, _line(("Staring", 10.1, 11.9))], CROWD)

    assert _timings(line)[1] == ("crowd", 2.4, 5.0)


def test_a_line_put_by_its_cue_ends_before_the_next_that_was_heard():
    line = {**_line(("I ", 1.0, 2.0), ("think ", 2.0, 3.0), ("so", 3.0, 5.0)), "source": "lrclib"}
    after = {**_line(("Now", 3.0, 5.0)), "source": "align"}

    fit_to_singing([line, after], CROWD)

    assert _timings(line) == [("I ", 1.0, 1.5), ("think ", 1.5, 2.0), ("so", 2.0, 3.0)]


def test_a_last_word_put_after_the_break_shares_the_singing_before_it():
    line = _line(("pull ", 4.0, 5.0), ("it", 10.0, 11.4))

    fit_to_singing([line, _line(("Is", 11.4, 11.9))], CROWD)

    assert _timings(line) == [("pull ", 4.0, 4.5), ("it", 4.5, 5.0)]


def test_a_last_word_heard_up_to_the_next_line_is_sung_at_its_start():
    notes = [Note(1.0, 4.0, 60), Note(5.5, 6.0, 60), Note(12.0, 2.0, 60)]
    line = _line(("most ", 1.0, 3.0), ("important", 3.0, 12.3))

    fit_to_singing([line, _line(("Better", 12.3, 14.0))], notes)

    assert _timings(line) == [("most ", 1.0, 3.0), ("important", 3.0, 5.0)]


def test_a_last_word_put_just_before_the_next_verse_goes_to_the_singing_before_the_break():
    notes = [Note(1.0, 1.0, 60), Note(2.5, 0.5, 60), Note(12.0, 3.0, 60)]
    line = _line(("stop ", 1.0, 2.0), ("Hi", 11.9, 12.1))

    fit_to_singing([line, _line(("Sleep", 12.3, 14.0))], notes)

    assert _timings(line) == [("stop ", 1.0, 2.0), ("Hi", 2.5, 3.0)]


def test_a_drawn_out_line_of_two_words_keeps_its_end_from_the_shout_after_the_break():
    notes = [Note(1.0, 8.0, 60), Note(11.0, 1.5, 60)]
    line = _line(("気持ち", 0.7, 2.0), ("いー", 12.2, 13.4))

    fit_to_singing([line, _line(("お水", 16.0, 17.0))], notes)

    assert _timings(line) == [("気持ち", 1.0, 2.0), ("いー", 2.0, 9.0)]


def test_the_last_words_put_past_a_break_go_back_to_the_singing_before_it():
    notes = [Note(1.0, 5.0, 60), Note(12.0, 5.0, 60)]
    line = _line(("I ", 1.0, 2.0), ("smelt ", 2.0, 3.0), ("rain ", 3.0, 5.0))
    line["words"] += _line(("fall", 12.0, 12.3), ("ing", 12.3, 12.6))["words"]

    fit_to_singing([line, _line(("Clear", 12.6, 14.0))], notes)

    assert _timings(line)[2:] == [("rain ", 3.0, 5.0), ("fall", 5.0, 5.5), ("ing", 5.5, 6.0)]


def test_the_last_words_are_not_held_over_a_break_to_the_next_line():
    line = _line(("the ", 2.0, 2.4), ("wild ", 2.4, 10.4), ("dogs", 10.4, 10.6))

    fit_to_singing([line, _line(("Staring", 10.6, 11.9))], CROWD)

    assert _timings(line)[1:] == [("wild ", 2.4, 3.7), ("dogs", 3.7, 5.0)]


def test_words_put_after_the_next_line_began_go_back_before_it():
    # "For | the longest time", the rest of it heard in the next one.
    line = _line(("For ", 1.0, 2.0), ("the ", 10.5, 10.7), ("time", 11.0, 11.5))

    fit_to_singing([line, _line(("Whoa", 10.0, 12.0))], CROWD)

    assert _timings(line) == [("For ", 1.0, 2.0), ("the ", 2.0, 3.5), ("time", 3.5, 5.0)]


def test_a_last_word_with_singing_of_its_own_after_a_pause_stays():
    line = _line(("true, ", 2.0, 5.0), ("oh", 10.0, 10.8))

    fit_to_singing([line, _line(("Sing", 11.5, 12.0))], CROWD)

    assert _timings(line)[1][1] == 10.0


def test_words_in_parentheses_are_the_backings():
    words = [[1.0, 2.0, "Galileo"], [2.0, 3.0, "Galileo,"], [3.0, 4.0, "let"], [4.0, 5.0, "go"]]
    line = {"t": 1.0, "text": "(Galileo) Galileo, (let go)", "words": words}

    assert backing_vocals([line]) == [(1.0, 2.0), (3.0, 4.0), (4.0, 5.0)]


def test_backing_under_the_lead_is_the_leads():
    lead = {"t": 1.5, "text": "Mama", "words": [[1.5, 2.0, "Mama"]]}
    backing = {"t": 1.0, "text": "(ooh)", "words": [[1.0, 3.0, "ooh"]]}

    assert backing_vocals([lead, backing]) == [(1.0, 1.5), (2.0, 3.0)]


def test_lines_without_word_timings_have_no_known_backing():
    assert backing_vocals([{"t": 1.0, "text": "(ooh)"}]) == []


def test_words_the_lead_was_not_heard_in_have_everyones_notes():
    line = {
        "text": "never at all, so you think (ooh)",
        "words": [
            [0.0, 1.0, "never"],
            [1.0, 1.2, "at"],
            [1.2, 6.0, "all,"],
            [8.0, 8.5, "so"],
            [8.5, 9.0, "you"],
            [9.0, 11.0, "think"],
            [12.0, 15.0, "ooh"],
        ],
    }
    lead = [Note(0.0, 1.0, 60), Note(1.2, 1.5, 67)]
    # The choir holds on after the lead, and "at" is too short to be missed.
    choir = [Note(1.0, 0.2, 50), Note(1.2, 1.5, 55), Note(3.0, 3.0, 55)]
    doubled = [Note(8.0, 1.0, 62), Note(9.0, 2.0, 64)]
    backing = [Note(12.0, 3.0, 70)]

    assert lead_melody(lead, choir + doubled + backing, [line]) == lead + doubled


def test_a_lead_note_bordering_on_unled_words_does_not_claim_them():
    line = {"t": 1.0, "text": "sing for", "words": [[1.0, 2.5, "sing"], [2.5, 3.5, "for"]]}
    lead = [Note(2.4375, 0.9, 60)]
    everyone = [Note(1.0, 1.5, 67)]

    assert lead_melody(lead, everyone, [line]) == [Note(1.0, 1.4375, 67), *lead]


def test_notes_beginning_together_leave_none_without_length():
    line = {"t": 2.0, "text": "sing", "words": [[2.0, 3.5, "sing"]]}
    everyone = [Note(2.0, 1.4, 67)]

    assert lead_melody([Note(2.0, 0.09, 60)], everyone, [line]) == everyone
