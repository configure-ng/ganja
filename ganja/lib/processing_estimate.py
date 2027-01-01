"""How far a song's processing has come, and how long it has left.

A run goes through a few steps, whose lengths follow the song's. How long each
takes per second of song is learned from the songs this computer has processed,
as a graphics card is tens of times faster than a small computer's processor.
"""

import enum
import json
import time
from collections.abc import Callable

from ganja.lib.karaoke_database import KaraokeDatabase
from ganja.pipeline.context import Phase


class Step(enum.Enum):
    """A part of a run that is timed on its own, in the order they come."""

    EXTRACT = "extract"
    SEPARATE = "separate"
    LYRICS = "lyrics"
    CHART = "chart"
    # The chart of a song whose lyrics are left as they are: its notes are not
    # heard beside the lyrics' timing, so it takes longer.
    CHART_ONLY = "chart_only"


_METADATA_KEY = "processing_step_rates"
# Seconds a step takes per second of song, until a song has been processed:
# measured on an AMD RX 9070.
_DEFAULT_RATES = {
    Step.EXTRACT: 0.001,
    Step.SEPARATE: 0.06,
    Step.LYRICS: 0.1,
    Step.CHART: 0.25,
    Step.CHART_ONLY: 0.265,
}
# How far one song moves what was learned from those before it.
_LEARNING = 0.5
# A song whose length is not known is taken to be this long.
_TYPICAL_SONG_S = 240.0
# A step under way is always taken to have this much of its estimate left.
_LEAST_LEFT = 0.05
# A step this much over its estimate has made the time left anyone's guess.
_OVERRUN = 0.25
# How far a progress bar must have moved (percent) for its pace to be trusted.
_BAR_TRUSTED = 10


class StepRates:
    """How long each step takes per second of song, kept in the database."""

    def __init__(self, db: KaraokeDatabase) -> None:
        self._db = db

    def expected(self, steps: list[Step], song_seconds: float | None) -> dict[Step, float]:
        """How long each of these steps should take for a song this long."""
        rates = _DEFAULT_RATES | self._learned()
        return {step: rates[step] * (song_seconds or _TYPICAL_SONG_S) for step in steps}

    def learn(self, took: dict[Step, float], song_seconds: float | None) -> None:
        """Take in how long the steps of a finished run took."""
        if not song_seconds:
            return
        rates = self._learned()
        for step, seconds in took.items():
            rate = seconds / song_seconds
            rates[step] = rate + (rates.get(step, rate) - rate) * (1 - _LEARNING)
        self._db.set_metadata(
            _METADATA_KEY, json.dumps({step.value: rate for step, rate in rates.items()})
        )

    def _learned(self) -> dict[Step, float]:
        stored = self._db.get_metadata(_METADATA_KEY)
        return {Step(name): rate for name, rate in json.loads(stored).items()} if stored else {}


class ProcessingEstimate:
    """One run's progress, from the steps it is to go through and how long
    each should take."""

    def __init__(
        self, expected: dict[Step, float], clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._expected = expected
        self._steps = list(expected)
        self._clock = clock
        self._started = self._step_started = clock()
        self._step = self._steps[0]
        self._percent = 0
        # The first and last (time, percent) of the separator's progress bar.
        self._bar: list[tuple[float, int]] = []
        self.took: dict[Step, float] = {}

    def enter(self, phase: Phase) -> None:
        """The run has reached a phase. Never goes back a step: the notes are
        first waited for while the lyrics are timed."""
        step = self._step_of(phase)
        if step not in self._steps:  # vocals kept before that could not be read
            return
        if self._steps.index(step) <= self._steps.index(self._step):
            return
        self.finish()
        self._step = step

    def finish(self) -> None:
        """The step under way is over."""
        now = self._clock()
        self.took[self._step] = now - self._step_started
        self._step_started = now

    def bar_moved(self, percent: int) -> None:
        """The separator's own progress, better than an estimate once it moves."""
        if self._step is not Step.SEPARATE or (self._bar and percent == self._bar[-1][1]):
            return
        # A bar that starts over is another one: a model was being downloaded.
        same_bar = self._bar and percent > self._bar[-1][1]
        self._bar = [*(self._bar[:1] if same_bar else []), (self._clock(), percent)]

    def seconds_left(self) -> float | None:
        """None when the step under way has well outlasted its estimate."""
        if self._step_left() < -_OVERRUN * self._expected[self._step]:
            return None
        return self._left()

    def percent(self) -> int:
        """How much of the run is done; never goes down, nor reaches 100."""
        elapsed = self._clock() - self._started
        done = int(100 * elapsed / (elapsed + self._left()))
        self._percent = max(self._percent, min(99, done))
        return self._percent

    def _step_of(self, phase: Phase) -> Step:
        if phase is Phase.EXTRACT:
            return Step.EXTRACT
        if phase is Phase.SEPARATE:
            return Step.SEPARATE
        if phase is Phase.CHART:
            return self._steps[-1]
        return Step.LYRICS

    def _left(self) -> float:
        later = self._steps[self._steps.index(self._step) + 1 :]
        least = _LEAST_LEFT * self._expected[self._step]
        return max(self._step_left(), least) + sum(self._expected[s] for s in later)

    def _step_left(self) -> float:
        now = self._clock()
        if self._step is Step.SEPARATE and len(self._bar) == 2:
            (first_at, first), (last_at, last) = self._bar
            if last - first >= _BAR_TRUSTED:
                pace = (last_at - first_at) / (last - first)
                return last_at + (100 - last) * pace - now
        return self._step_started + self._expected[self._step] - now
