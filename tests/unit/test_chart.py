"""Tests for note charts: storing them, and finding notes by time."""

import pytest

from ganja.lib import chart
from ganja.lib.chart import MelodyIndex, Note


def test_a_chart_survives_storage():
    notes = [Note(1.0, 0.5, 59.54), Note(1.6, 0.25, 62)]

    stored = chart.to_json(notes, "generated", original="https://y/original")

    assert chart.from_json(stored) == notes
    assert chart.from_json(None) == [] and chart.from_json("not json") == []


@pytest.mark.parametrize(
    "sung, target, folded", [(48.2, 60, 60.2), (71.0, 60, 59.0), (60.0, 60, 60.0), (54.0, 60, 54.0)]
)
def test_octaves_are_folded_onto_the_target(sung, target, folded):
    assert chart.fold_octave(sung, target) == pytest.approx(folded)


def test_melody_index_finds_the_note_sounding_in_video_time():
    melody = MelodyIndex([Note(1.0, 0.5, 60), Note(2.0, 1.0, 64)], offset=7.0, semitones=2)

    assert melody.at(8.2) == 0 and melody.pitch(0) == 62
    assert melody.at(8.6) is None
    assert melody.at(9.9) == 1 and melody.start(1) == 9.0
    assert melody.at(5.0) is None


def test_a_duets_chart_keeps_who_sings_each_note():
    notes = [Note(1.0, 0.5, 60, singer=1), Note(1.6, 0.25, 62), Note(2.0, 0.25, 62, singer=3)]

    assert chart.from_json(chart.to_json(notes, "generated")) == notes
