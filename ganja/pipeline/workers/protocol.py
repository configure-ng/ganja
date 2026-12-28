"""Model workers: long-lived child processes that keep a model loaded.

Each worker is a ``python -m`` child the server talks to in JSON lines: a job
on its stdin, the result on its stdout, its logs on stderr. The server never
imports the models (gigabytes of PyTorch) and a crash cannot take it down.
The pipes are plain files, so under gevent waiting on a result lets the
server go on answering.

A cancel is a line of its own, read by a thread in the child while the job
runs: the model checks it before each chunk of audio it processes, so a
cancelled job stops within a second and the model stays loaded.
"""

import json
import logging
import os
import queue
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from typing import Any

from gevent import spawn, spawn_later
from gevent.lock import Semaphore

from ganja.lib.watchdog import Watchdog

# A worker idle this long exits, handing its memory back (gigabytes, much
# of it on the graphics card): the room sings in between songs downloaded.
IDLE_EXIT_S = 60

# A worker that neither answers nor logs (progress bars included) for this long
# has hung: as it starts, which can take a download; on the graphics card, where
# whole songs take seconds; and on a processor, which may be a small computer's.
_START_SILENCE_S = 900
_CARD_SILENCE_S = 300
_PROCESSOR_SILENCE_S = 3600

# Set for a worker standing in on the processor for one the graphics card keeps
# crashing, so that it can leave out what would take the processor too long.
STAND_IN = "GANJA_PROCESSOR_STAND_IN"
# PyTorch finds no graphics card, of NVIDIA's or AMD's, with these set.
_NO_CARD = {"CUDA_VISIBLE_DEVICES": "", "HIP_VISIBLE_DEVICES": "-1", STAND_IN: "1"}


class WorkerDied(Exception):
    """The worker process exited (a crash, a hang, or out of memory)."""

    # Whether the job was tried again already, by the song server.
    final = False


class WorkerCancelled(Exception):
    """The job was cancelled; the worker is ready for the next."""


class WorkerError(Exception):
    """The job failed in the worker; the worker is ready for the next."""

    final = False


def _background_process() -> dict:
    """Popen arguments that keep the worker from slowing playback down, or a
    crash of it from filling the disk: AMD's software saves what was on the
    graphics card, gigabytes, in the folder Ganja was started from."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.BELOW_NORMAL_PRIORITY_CLASS}
    import resource

    def set_limits() -> None:
        os.nice(10)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    return {"preexec_fn": set_limits}


class Worker:
    """The server's side of one worker: started on first use, one job at a time."""

    def __init__(
        self,
        module: str,
        args: list[str],
        on_log: Callable[[str], None],
        popen: Callable[..., subprocess.Popen] | None = None,
        gpu: Semaphore | None = None,
        loads_on_gpu: bool = True,
    ) -> None:
        """gpu is held for each job, by workers sharing a graphics card, and
        as the worker starts unless its model is loaded without the card."""
        self._module = module
        self._args = args
        self._listeners = [on_log]
        self._popen = popen
        self._process: subprocess.Popen | None = None
        # Jobs from the pipeline and the note charts take turns.
        self._lock = Semaphore()
        self._gpu = gpu or Semaphore()
        self._loads_on_gpu = loads_on_gpu
        self._job_id = 0
        self._running: int | None = None
        self._idle_timer = None
        self._leave_card = False
        self._on_card = False
        self._watchdog: Watchdog | None = None

    def is_alive(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def leave_card(self) -> None:
        """Run on the processor from the next start until the worker is next
        stopped, idle: the graphics card may do better by the next song."""
        self._leave_card = True

    def _start(self) -> None:
        with self._gpu if self._loads_on_gpu else nullcontext():
            self._launch()

    def _launch(self) -> None:
        cmd = [sys.executable, "-m", self._module, *self._args]
        # Looked up now, not when this module was imported: that can be before
        # gevent patches subprocess, whose own Popen then fails under it.
        popen = self._popen or subprocess.Popen
        # Text mode reads tqdm's carriage-return progress updates as lines.
        self._process = popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=os.environ | _NO_CARD if self._leave_card else None,
            **_background_process(),
        )
        spawn(self._read_logs, self._process)
        reply = self._read(_START_SILENCE_S)
        if not reply.get("ready"):
            raise WorkerDied(f"{self._module} did not start: {reply}")
        self._on_card = bool(reply.get("on_card"))

    def _read_logs(self, process: subprocess.Popen) -> None:
        for line in process.stderr:
            if self._watchdog is not None:
                self._watchdog.sign_of_life()
            line = line.rstrip()
            if line:
                for listener in list(self._listeners):
                    listener(line)

    @contextmanager
    def heard_by(self, listener: Callable[[str], None]) -> Iterator[None]:
        """Give someone else the worker's log lines too, for a while."""
        self._listeners.append(listener)
        try:
            yield
        finally:
            self._listeners.remove(listener)

    def _read(self, silence_s: float) -> dict:
        if self._process is None:
            raise WorkerDied(f"{self._module} is gone")
        with Watchdog(self._process, self._module, silence_s) as self._watchdog:
            line = self._process.stdout.readline()
        if not line:
            raise self._ended("exited")
        return json.loads(line)

    def _ended(self, why: str) -> WorkerDied:
        """The error for a worker that is exiting, once it has."""
        code = self._process.wait() if self._process else None
        self._process = None
        return WorkerDied(f"{self._module} {why} (code {code})")

    def _write(self, message: dict) -> None:
        try:
            self._process.stdin.write(json.dumps(message) + "\n")
            self._process.stdin.flush()
        except (OSError, ValueError, AttributeError) as e:
            raise WorkerDied(f"{self._module} is gone: {e}") from e

    def call(self, op: str, on_started: Callable[[int], None] | None = None, **params) -> Any:
        """Run a job and return its result, starting the worker if need be.

        on_started is given the job's id, for cancel(), once it is running.
        """
        with self._lock:
            if not self.is_alive():
                self._start()
            with self._gpu:
                self._job_id += 1
                self._running = self._job_id
                try:
                    self._write({"op": op, **params})
                    if on_started is not None:
                        on_started(self._job_id)
                    reply = self._read(_CARD_SILENCE_S if self._on_card else _PROCESSOR_SILENCE_S)
                    if reply.get("fatal"):
                        raise self._ended(f"had to stop: {reply['error']}")
                finally:
                    self._running = None
                    self._stop_when_idle()
        if "ok" in reply:
            return reply["ok"]
        if reply.get("cancelled"):
            raise WorkerCancelled()
        raise WorkerError(reply.get("error", "unknown error"))

    def warm(self) -> None:
        """Start the worker ahead of its first job, so its model is loaded by then."""
        with self._lock:
            if self.is_alive():
                return
            try:
                self._start()
            except (OSError, WorkerDied) as e:  # the job itself will say so
                logging.warning(f"Could not start a model worker early: {e}")
                return
            self._stop_when_idle()

    def cancel(self, job_id: int) -> None:
        """Stop a job, if it is the one running."""
        if self._running == job_id and self.is_alive():
            try:
                self._write({"op": "cancel"})
            except WorkerDied:
                pass

    def _stop_when_idle(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.kill(block=False)
        self._idle_timer = spawn_later(IDLE_EXIT_S, self._stop_if_idle)

    def _stop_if_idle(self) -> None:
        if not self._lock.locked():
            self.stop()

    def stop(self, wait: bool = True) -> None:
        """Let the worker exit, handing its memory back; it starts again when
        needed. Without waiting, a job running is killed with it: the server
        is shutting down."""
        if not wait and self._lock.locked():
            process, self._process = self._process, None
            if process is not None and process.poll() is None:
                process.kill()
            return
        with self._lock:
            process, self._process = self._process, None
            self._leave_card = False
        if process is None or process.poll() is not None:
            return
        try:
            process.stdin.close()
            process.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
            process.wait()


class WorkerJob:
    """A worker job as a pipeline activity's cancel target."""

    def __init__(self, worker: Worker) -> None:
        self.worker = worker
        self.job_id: int | None = None
        self._cancelled = False

    def started(self, job_id: int) -> None:
        self.job_id = job_id
        # Cancelled as it waited its turn, or for the model to load.
        if self._cancelled:
            self.worker.cancel(job_id)

    def cancel(self) -> None:
        self._cancelled = True
        if self.job_id is not None:
            self.worker.cancel(self.job_id)


# --- The worker's side ---


class Cancelled(Exception):
    """Raised inside a model when its job is cancelled."""


@contextmanager
def cancel_between_chunks(module, cancel: threading.Event):
    """Check for a cancel before each forward pass of a PyTorch module."""

    def check(_module, _inputs):
        if cancel.is_set():
            raise Cancelled()

    handle = module.register_forward_pre_hook(check)
    try:
        yield
    finally:
        handle.remove()


def serve(
    load: Callable[[list[str]], Any],
    handle: Callable[[Any, dict, threading.Event], Any],
    fatal: tuple[type[BaseException], ...] = (MemoryError,),
) -> None:
    """Run a worker: load its model, then answer jobs until stdin closes.

    An error in ``fatal`` (running out of graphics memory) leaves the model
    unusable, so the worker reports it and exits; the server starts a fresh
    one for the next job.
    """
    # Libraries print progress to stdout, which carries the results: keep the
    # real stdout for those and send everything else to the log.
    results = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    # Move the jobs off stdin too: on Windows a library that looks at stdin as
    # it loads (PyTorch's do) hangs for as long as a thread waits to read it.
    incoming = os.fdopen(os.dup(0), encoding="utf-8")
    with open(os.devnull, encoding="utf-8") as nothing:
        os.dup2(nothing.fileno(), 0)
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)

    def reply(message: dict) -> None:
        results.write(json.dumps(message) + "\n")

    jobs: queue.Queue[dict | None] = queue.Queue()
    cancel = threading.Event()

    def read_stdin() -> None:
        for line in incoming:
            message = json.loads(line)
            if message.get("op") == "cancel":
                cancel.set()
            else:
                # A cancel still set was meant for the last job. Cleared here,
                # in the order the lines came, so this job's own is never lost.
                cancel.clear()
                jobs.put(message)
        jobs.put(None)

    threading.Thread(target=read_stdin, daemon=True).start()
    state = load(sys.argv[1:])
    on_card = str(getattr(state, "device", "cpu")).startswith("cuda")
    reply({"ready": True, "on_card": on_card})
    while (job := jobs.get()) is not None:
        try:
            reply({"ok": handle(state, job, cancel)})
        except Cancelled:
            logging.info("Cancelled")
            reply({"cancelled": True})
        except fatal as e:
            logging.error(f"{job['op']} failed, restarting: {e}")
            reply({"error": str(e), "fatal": True})
            return
        except Exception as e:  # the job fails, the worker carries on
            logging.exception(f"{job['op']} failed")
            reply({"error": str(e)})
