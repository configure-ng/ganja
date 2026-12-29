"""Tests for singing scores put into words."""

import pytest
from flask import Flask
from flask_babel import Babel

from ganja.lib.score_text import advise, describe_mics, describe_record, note_name

DETAILS = {
    "pitch": 90,
    "stability": 80,
    "long_notes": 70,
    "vibrato": 60,
    "expression": 50,
    "vibratos": 4,
    "scoops": 3,
    "low": 48,
    "high": 69,
}


@pytest.fixture(autouse=True)
def request_context():
    app = Flask(__name__)
    Babel(app)
    with app.test_request_context():
        yield


def test_a_mic_is_described_by_its_qualities_and_what_was_heard():
    (mic,) = describe_mics([{"number": 2, "score": 88, "details": DETAILS}])

    assert (mic["name"], mic["score"]) == ("Mic 2", 88)
    assert [q["value"] for q in mic["qualities"]] == [90, 80, 70, 60, 50]
    assert mic["facts"] == ["Vibrato: 4", "Scoops: 3", "Range: C3 - A4"]


def test_a_singer_known_by_name_is_called_by_it():
    (mic,) = describe_mics(
        [{"number": 2, "score": 88, "details": DETAILS, "part": 1, "name": "Sandy"}]
    )

    assert (mic["name"], mic["part"]) == ("Sandy", 1)


def test_what_could_not_be_judged_is_left_out():
    details = {**DETAILS, "long_notes": None, "low": None, "high": None}

    (mic,) = describe_mics([{"number": 1, "score": 88, "details": details}])

    assert "Long notes" not in [q["label"] for q in mic["qualities"]]
    assert len(mic["facts"]) == 2


def test_a_mic_nobody_sang_into_has_only_its_score():
    (mic,) = describe_mics([{"number": 1, "score": 0, "details": None}])

    assert mic["qualities"] == [] and mic["facts"] == []


def test_a_score_is_held_against_the_best_on_the_song():
    best = {"score": 80, "performer": "Alice"}

    assert describe_record(70, None) == ""
    assert describe_record(81, best) == "New high score for this song!"
    assert describe_record(80, best) == "Best on this song: 80 (Alice)"


def test_notes_are_named_with_c4_as_middle_c():
    assert (note_name(60), note_name(70)) == ("C4", "A#4")


def _sung(sections, lean=0.0):
    return {"sections": sections, "lean": lean}


def test_advice_praises_the_best_and_works_on_the_worst():
    assert advise(DETAILS, None, [], None) == [
        "You hit the notes well.",
        "Sing the quiet parts softer and the big ones louder.",
    ]


@pytest.mark.parametrize(
    "lean, tip",
    [
        (0.3, "You sing a little above the notes: aim lower."),
        (-0.3, "You sing a little below the notes: aim higher."),
        (0.0, "Follow the note bars, with the guide melody turned up."),
    ],
)
def test_missed_notes_come_first_whatever_else_was_worse(lean, tip):
    details = {**DETAILS, "pitch": 55, "expression": 10}

    assert tip in advise(details, _sung([], lean), [], None)


def test_advice_names_the_best_and_the_worst_part_of_the_song():
    sections = [[5.0, 20.0], [65.0, 80.0], [90.0, 100.0]]

    advice = advise(DETAILS, _sung([60, 95, None]), sections, None)
    assert not any(line.startswith("Best part") for line in advice)  # too few to tell apart

    advice = advise(DETAILS, _sung([60, 95, 80]), sections, None)
    assert advice[-2:] == ["Best part: 1:05 - 1:20", "To practise: 0:05 - 0:20"]


def test_a_key_that_suits_the_singer_is_advised():
    assert advise(DETAILS, None, [], 3)[-1].startswith("Next time try the key at +3")
    assert advise(DETAILS, None, [], 0)[-1].startswith("Next time try the original key")
