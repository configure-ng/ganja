"""Per-song pipeline state, and cancelling whatever the pipeline is doing.

A stage opens an activity for each step it waits on (an ffmpeg run, a model
call) naming what stops it. Cancelling stops the open activity at once and
every later one before it starts, so the models stay loaded for the next song.
"""

import enum
import subprocess
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from gevent import spawn

from ganja.pipeline.config import PipelineConfig


class Phase(enum.Enum):
    """What the pipeline is doing, as the dashboard shows it."""

    EXTRACT = "extract"
    SEPARATE = "separate"
    LYRICS = "lyrics"
    ALIGN = "align"
    TRANSCRIBE = "transcribe"
    DEREVERB = "dereverb"
    REALIGN = "realign"
    CHART = "chart"


class Cancellable(Protocol):
    def cancel(self) -> None: ...


class KillProcess:
    """Cancel an ffmpeg run by killing it."""

    def __init__(self, process: subprocess.Popen) -> None:
        self._process = process

    def cancel(self) -> None:
        try:
            self._process.kill()
        except ProcessLookupError:
            pass


class PipelineCancelled(Exception):
    """The song's processing was cancelled."""


@dataclass(eq=False)
class CancelToken:
    """Cancellation for one song's run, and the phase it has reached.

    ``cancelled`` is set before the open activities are told to stop, so each
    sees it however its work ends.
    """

    on_phase: Callable[[Phase], None] | None = None
    cancelled: bool = False
    phase: Phase | None = None
    _active: list[Cancellable] = field(default_factory=list)

    @contextmanager
    def activity(self, phase: Phase | None, target: Cancellable | None = None):
        """Run a step that ``target`` can stop; raises PipelineCancelled if
        the run was cancelled before or during it. Work done beside the step
        shown (see Background) has no phase of its own."""
        self.check()
        if target is not None:
            self._active.append(target)
        if phase is not None:
            self.phase = phase
            if self.on_phase is not None:
                self.on_phase(phase)
        try:
            yield
        except Exception:
            if self.cancelled:
                raise PipelineCancelled() from None
            raise
        finally:
            if target is not None:
                self._active.remove(target)
        self.check()

    def check(self) -> None:
        if self.cancelled:
            raise PipelineCancelled()

    def cancel(self) -> None:
        self.cancelled = True
        for target in list(self._active):
            target.cancel()


class Background:
    """Work done beside a run's stages: started now, its result taken later."""

    def __init__(self, work: Callable[[], Any]) -> None:
        self._value: Any = None
        self._error: Exception | None = None
        self._greenlet = spawn(self._run, work)

    def _run(self, work: Callable[[], Any]) -> None:
        try:
            self._value = work()
        except Exception as e:  # raised where the result is taken
            self._error = e

    def wait(self) -> None:
        self._greenlet.join()

    def result(self) -> Any:
        self.wait()
        if self._error is not None:
            raise self._error
        return self._value


@dataclass
class StageContext:
    """What one song's run passes from stage to stage."""

    song_path: Path
    # Where the song's karaoke track, vocals and captions are kept.
    files_dir: Path
    # Scratch space, removed when the run ends.
    tmp_dir: Path
    config: PipelineConfig
    cancel: CancelToken
    # Lyrics someone picked: {"genius": id}, {"source": "captions"|"lrclib"|"transcribe"},
    # "lrclib" with the "lrclib_id" the lyrics lookup is to take, if one was picked.
    # With "auto", the genius id was matched by name, not picked by hand.
    lyrics_choice: dict | None = None
    artifacts: dict[str, Any] = field(default_factory=dict)
