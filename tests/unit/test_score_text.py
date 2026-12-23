"""Tests for singing scores put into words."""

import pytest
from flask import Flask
from flask_babel import Babel

from pikaraoke.lib.score_text import describe_mics, describe_record, note_name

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
