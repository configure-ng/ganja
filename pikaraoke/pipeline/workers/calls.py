"""The two model workers, shared by the karaoke pipeline and the note charts."""

import json
from collections.abc import Callable
from dataclasses import asdict
from importlib.util import find_spec

from gevent import spawn
from gevent.lock import Semaphore

from pikaraoke.pipeline.config import WhisperConfig
from pikaraoke.pipeline.context import CancelToken, Phase, PipelineCancelled
from pikaraoke.pipeline.workers.protocol import Worker, WorkerCancelled, WorkerJob

# What the AI add-on (pip install "pikaraoke[ai]") brings: the separator and
# pitch tracker the note charts need, and Whisper for the lyrics.
_CHART_MODULES = ("torch", "torchcrepe", "audio_separator")
_WHISPER_MODULES = ("stable_whisper",)


def charts_available() -> bool:
    """Whether note charts can be made, without importing the add-on (gigabytes)."""
    return all(find_spec(m) for m in _CHART_MODULES)


def available() -> bool:
    """Whether songs can be made karaoke tracks: the whole add-on."""
    return charts_available() and all(find_spec(m) for m in _WHISPER_MODULES)


class Workers:
    """The stem and Whisper workers, each started on first use."""

    def __init__(
        self, model_dir: str, on_log: Callable[[str], None], whisper: WhisperConfig | None = None
    ) -> None:
        # The models take turns on the graphics card: working at the same time
        # crashed them on an AMD RX 9070, or spoiled what they made.
        gpu = Semaphore()
        self.stem = Worker("pikaraoke.pipeline.workers.stem_worker", [model_dir], on_log, gpu=gpu)
        config = json.dumps(asdict(whisper or WhisperConfig()))
        self.whisper = Worker(
            "pikaraoke.pipeline.workers.whisper_worker",
            [model_dir, config],
            on_log,
            gpu=gpu,
            loads_on_gpu=False,
        )

    def warm(self) -> None:
        """Load both models in the background, ahead of the song that needs them."""
        for worker in (self.stem, self.whisper):
            spawn(worker.warm)

    def stop(self) -> None:
        """Stop both workers, as the server shuts down, killing any job running."""
        self.stem.stop(wait=False)
        self.whisper.stop(wait=False)


def model_call(cancel: CancelToken, phase: Phase | None, worker: Worker, op: str, **params):
    """A worker job as a step of a pipeline run, which cancelling the run stops."""
    job = WorkerJob(worker)
    try:
        with cancel.activity(phase, job):
            return worker.call(op, on_started=job.started, **params)
    except WorkerCancelled:
        raise PipelineCancelled() from None
