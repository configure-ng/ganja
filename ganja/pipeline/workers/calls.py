"""The two model workers, shared by the karaoke pipeline and the note charts.

They run here, or on the song server if one is set (ganja/lib/song_server.py)."""

import json
import logging
from collections.abc import Callable
from dataclasses import asdict
from functools import cached_property
from importlib.util import find_spec
from itertools import count

from gevent import spawn
from gevent.lock import Semaphore

from ganja.lib.song_server import ServerUnset, SongServer
from ganja.pipeline.config import WhisperConfig
from ganja.pipeline.context import CancelToken, Phase, PipelineCancelled
from ganja.pipeline.workers.protocol import (
    Worker,
    WorkerCancelled,
    WorkerDied,
    WorkerError,
    WorkerJob,
)

# A graphics card shared with a game can crash the worker using it: how often a
# job is tried on the card before it is left to the processor, many times slower.
# Measured on an AMD RX 9070: with a game open about one job in three crashed.
_TRIES_ON_CARD = 3

# What the AI add-on (the "ai" extra) brings: the separator and
# pitch tracker the note charts need, and Whisper for the lyrics.
_CHART_MODULES = ("torch", "torchcrepe", "audio_separator")
_WHISPER_MODULES = ("stable_whisper",)


def charts_available() -> bool:
    """Whether note charts can be made, without importing the add-on (gigabytes)."""
    return all(find_spec(m) for m in _CHART_MODULES)


def available() -> bool:
    """Whether songs can be made karaoke tracks: the whole add-on."""
    return charts_available() and all(find_spec(m) for m in _WHISPER_MODULES)


class SharedWorker:
    """A worker whose jobs go to the song server while one is set, else to this
    computer's own."""

    def __init__(self, local: Worker, server: SongServer, on_log: Callable[[str], None]) -> None:
        self.local = local
        self._server = server
        self._on_log = on_log
        # Below zero, for cancel() to tell them from the local worker's.
        self._job_ids = count(-1, -1)
        self._cancelled: set[int] = set()
        self._leave_card = False

    def call(self, op: str, on_started: Callable[[int], None] | None = None, **params):
        if self._server.takes_jobs:
            try:
                return self._call_server(op, on_started, params)
            except ServerUnset:
                logging.info("Song server: none any more, going on here")
        return self.local.call(op, on_started, **params)

    def _call_server(self, op: str, on_started: Callable[[int], None] | None, params: dict):
        job_id = next(self._job_ids)
        on_processor, self._leave_card = self._leave_card, False
        if on_started is not None:
            on_started(job_id)
        try:
            return self._server.run(
                op, params, self._on_log, lambda: job_id in self._cancelled, on_processor
            )
        finally:
            self._cancelled.discard(job_id)

    def cancel(self, job_id: int) -> None:
        if job_id < 0:
            self._cancelled.add(job_id)
        else:
            self.local.cancel(job_id)

    def leave_card(self) -> None:
        """Keep the next job off the graphics card, wherever it runs."""
        if self._server.takes_jobs:
            self._leave_card = True
        else:
            self.local.leave_card()

    def stop(self, wait: bool = True) -> None:
        self.local.stop(wait)


class Workers:
    """The stem and Whisper workers, each started on first use."""

    def __init__(
        self,
        model_dir: str,
        on_log: Callable[[str], None],
        server: SongServer,
        whisper: WhisperConfig | None = None,
    ) -> None:
        self._server = server
        # The models take turns on the graphics card: working at the same time
        # crashed them on an AMD RX 9070, or spoiled what they made.
        gpu = Semaphore()
        stem = Worker("ganja.pipeline.workers.stem_worker", [model_dir], on_log, gpu=gpu)
        self.stem = SharedWorker(stem, server, on_log)
        config = json.dumps(asdict(whisper or WhisperConfig()))
        whisper_worker = Worker(
            "ganja.pipeline.workers.whisper_worker",
            [model_dir, config],
            on_log,
            gpu=gpu,
            loads_on_gpu=False,
        )
        self.whisper = SharedWorker(whisper_worker, server, on_log)

    @cached_property
    def has_addon(self) -> bool:
        """Whether this computer can make karaoke tracks by itself."""
        return available()

    @cached_property
    def _has_chart_addon(self) -> bool:
        return charts_available()

    def available(self) -> bool:
        """Whether songs can be made karaoke tracks, here or by the song server."""
        return self._server.is_set or self.has_addon

    def charts_available(self) -> bool:
        return self._server.is_set or self._has_chart_addon

    def warm(self) -> None:
        """Load both models in the background, ahead of the song that needs them."""
        if self._server.is_set:
            spawn(self._server.warm)
        else:
            self.warm_local()

    def warm_local(self) -> None:
        for worker in (self.stem, self.whisper):
            spawn(worker.local.warm)

    def local_for(self, op: str) -> Worker:
        """This computer's own worker for a job another Ganja asks for."""
        return (self.stem if op in ("separate", "notes") else self.whisper).local

    def stop(self) -> None:
        """Stop both workers, as the server shuts down, killing any job running."""
        self.stem.stop(wait=False)
        self.whisper.stop(wait=False)


def model_call(
    cancel: CancelToken, phase: Phase | None, worker: Worker | SharedWorker, op: str, **params
):
    """A worker job as a step of a pipeline run, which cancelling the run stops.

    A job whose worker crashes, hangs or runs out of memory is tried again by a
    new worker, in the end one that keeps off the graphics card. One that fails
    is tried once more, by a new worker too: an error can come of the graphics
    card, and leave the worker that met it unable to use it."""
    failed = False
    for attempt in range(1, _TRIES_ON_CARD + 2):
        job = WorkerJob(worker)
        try:
            with cancel.activity(phase, job):
                return worker.call(op, on_started=job.started, **params)
        except WorkerCancelled:
            raise PipelineCancelled() from None
        except WorkerDied as e:
            if e.final or attempt > _TRIES_ON_CARD:
                raise
            logging.warning(f"The model crashed, trying again: {e}")
            if attempt == _TRIES_ON_CARD:
                logging.warning("Going on with the processor, which takes minutes longer")
                worker.leave_card()
        except WorkerError as e:
            if e.final or failed or attempt > _TRIES_ON_CARD:
                raise
            failed = True
            logging.warning(f"The model failed, trying again: {e}")
            worker.stop()
