"""Tests for how far a song's processing has come and how long it has left."""

import pytest

from ganja.lib.karaoke_database import KaraokeDatabase
from ganja.lib.processing_estimate import ProcessingEstimate, Step, StepRates
from ganja.pipeline.context import Phase

EXPECTED = {Step.EXTRACT: 2.0, Step.SEPARATE: 40.0, Step.LYRICS: 50.0, Step.CHART: 8.0}


class _Run:
    def __init__(self, expected=EXPECTED):
        self.now = 0.0
        self.estimate = ProcessingEstimate(expected, clock=lambda: self.now)

    def at(self, now, phase=None, bar=None):
        self.now = now
        if phase:
            self.estimate.enter(phase)
        if bar is not None:
            self.estimate.bar_moved(bar)
        return self.estimate.percent(), self.estimate.seconds_left()


def test_a_run_on_schedule_counts_down():
    run = _Run()

    assert run.at(0) == (0, 100)
    assert run.at(2, Phase.SEPARATE) == (2, 98)
    assert run.at(42, Phase.LYRICS) == (42, 58)
    assert run.at(67, Phase.ALIGN) == (67, 33)


def test_separating_again_after_all_does_not_stop_the_run():
    """The vocals kept before were counted on, but could not be read."""
    run = _Run({step: s for step, s in EXPECTED.items() if step is not Step.SEPARATE})

    assert run.at(2, Phase.SEPARATE)[0] == 3


def test_the_separators_own_bar_corrects_the_estimate():
    run = _Run()
    run.at(2, Phase.SEPARATE)
    run.at(12, bar=0)
    _, left = run.at(32, bar=10)

    # Two seconds a percent: 180 s more, not the 10 s expected.
    assert left == pytest.approx(180 + 58)


def test_a_model_downloading_is_not_taken_for_separating():
    run = _Run()
    run.at(2, Phase.SEPARATE)
    run.at(3, bar=5)
    run.at(4, bar=100)
    _, left = run.at(10, bar=0)

    assert left == pytest.approx(32 + 58)


def test_a_step_that_outlasts_its_estimate_never_finishes_the_run_or_goes_back():
    run = _Run()
    run.at(42, Phase.LYRICS)
    percents = [run.at(now)[0] for now in (90, 100, 300, 100000)]

    assert percents == sorted(percents) and percents[-1] == 99
    assert run.estimate.seconds_left() is None


def test_the_notes_waited_for_with_the_lyrics_do_not_take_the_run_back():
    run = _Run()
    run.at(42, Phase.LYRICS)
    run.at(90, Phase.CHART)
    run.at(91, Phase.LYRICS)
    run.now = 95
    run.estimate.finish()

    assert run.estimate.took[Step.LYRICS] == 48 and run.estimate.took[Step.CHART] == 5


def test_a_run_for_the_chart_alone_ends_with_it():
    run = _Run({Step.EXTRACT: 2.0, Step.CHART_ONLY: 8.0})

    assert run.at(2, Phase.CHART) == (20, 8)


def test_what_songs_took_is_learned_by_their_length(tmp_path):
    db = KaraokeDatabase(str(tmp_path / "ganja.db"))
    StepRates(db).learn({Step.LYRICS: 100.0}, 200)
    assert StepRates(db).expected([Step.LYRICS], 300) == {Step.LYRICS: 150}

    StepRates(db).learn({Step.LYRICS: 200.0}, 200)
    assert StepRates(db).expected([Step.LYRICS], 100) == {Step.LYRICS: 75}


def test_a_song_of_unknown_length_teaches_nothing(tmp_path):
    db = KaraokeDatabase(str(tmp_path / "ganja.db"))
    before = StepRates(db).expected([Step.LYRICS], 100)

    StepRates(db).learn({Step.LYRICS: 100.0}, None)

    assert StepRates(db).expected([Step.LYRICS], 100) == before
