"""Tests for the server's side of the model workers' JSON-lines protocol."""

import io
import json
import subprocess
import sys

import gevent
import pytest
from gevent.lock import Semaphore

from ganja.pipeline.workers.protocol import (
    Worker,
    WorkerCancelled,
    WorkerDied,
    WorkerError,
    WorkerJob,
)


class _Process:
    """A worker process that answers with the replies given, then exits."""

    def __init__(self, replies, logs=()):
        self.stdin = io.StringIO()
        self.stdout = io.StringIO("".join(json.dumps(r) + "\n" for r in replies))
        self.stderr = io.StringIO("".join(line + "\n" for line in logs))
        self.code = None

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        self.code = 0
        return 0

    def sent(self):
        return [json.loads(line) for line in self.stdin.getvalue().splitlines()]


def _worker(*replies, logs=(), **options):
    process = _Process([{"ready": True}, *replies], logs)
    started = []

    def popen(cmd, **kwargs):
        started.append(cmd)
        return process

    lines = []
    return (
        Worker("ganja.pipeline.workers.stem_worker", ["/models"], lines.append, popen, **options),
        process,
        started,
        lines,
    )


def test_a_job_is_sent_and_its_result_returned():
    worker, process, started, _ = _worker({"ok": {"vocals_db": -3.8}})

    assert worker.call("separate", wav="/tmp/song.wav") == {"vocals_db": -3.8}
    assert process.sent() == [{"op": "separate", "wav": "/tmp/song.wav"}]
    assert started[0][1:] == ["-m", "ganja.pipeline.workers.stem_worker", "/models"]


def test_a_worker_warmed_up_is_the_one_its_first_job_uses():
    worker, _, started, _ = _worker({"ok": 1})

    worker.warm()
    worker.warm()
    assert len(started) == 1
    assert worker.call("notes") == 1 and len(started) == 1


def test_a_worker_that_cannot_start_early_leaves_it_to_the_job():
    worker, process, _, _ = _worker()
    process.stdout = io.StringIO("")

    worker.warm()

    assert not worker.is_alive()


def test_workers_sharing_a_graphics_card_take_turns_on_it():
    gpu = Semaphore()
    stem, _, stem_started, _ = _worker({"ok": 1}, gpu=gpu)
    whisper, whisper_process, whisper_started, _ = _worker({"ok": 2}, gpu=gpu, loads_on_gpu=False)

    with gpu:  # another worker's job is on the card
        jobs = [gevent.spawn(stem.call, "notes"), gevent.spawn(whisper.call, "align")]
        gevent.sleep(0.01)
        # Only a model loaded without the card gets on with loading.
        assert not stem_started and whisper_started and not whisper_process.sent()

    gevent.joinall(jobs, timeout=5)
    assert [job.value for job in jobs] == [1, 2]


def test_a_cancelled_job_and_a_failed_job_are_told_apart():
    worker, _, _, _ = _worker({"cancelled": True}, {"error": "bad audio"})

    with pytest.raises(WorkerCancelled):
        worker.call("separate")
    with pytest.raises(WorkerError, match="bad audio"):
        worker.call("separate")


def test_a_worker_that_exits_mid_job_died():
    worker, _, _, _ = _worker()

    with pytest.raises(WorkerDied):
        worker.call("separate")
    assert not worker.is_alive()


def test_a_worker_whose_model_was_spoiled_is_replaced_before_the_next_job():
    worker, _, _, _ = _worker({"error": "out of memory", "fatal": True})

    with pytest.raises(WorkerDied, match="out of memory"):
        worker.call("separate")
    assert not worker.is_alive()


_HANGING_CHILD = """
import subprocess, time
print('{"ready": true, "on_card": true}', flush=True)
# A program of its own keeps the worker's output open.
subprocess.Popen(["sleep", "60"])
time.sleep(60)
"""
# As the server runs, with gevent in place: only then can anything watch a wait.
_SERVER_OF_A_HANGING_WORKER = """
from gevent import monkey

monkey.patch_all()
import subprocess, sys
from ganja.pipeline.workers import protocol

protocol._CARD_SILENCE_S = 0.3
worker = protocol.Worker(
    "worker", [], print, lambda cmd, **kw: subprocess.Popen([sys.executable, "-c", sys.argv[1]], **kw)
)
try:
    worker.call("separate")
except protocol.WorkerDied:
    print("died", worker.is_alive())
"""


@pytest.mark.skipif(sys.platform == "win32", reason="starts sleep")
def test_a_worker_that_hangs_is_stopped():
    done = subprocess.run(
        [sys.executable, "-c", _SERVER_OF_A_HANGING_WORKER, _HANGING_CHILD],
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert done.stdout.strip() == "died False"


def test_a_worker_off_the_graphics_card_goes_back_to_it_once_stopped():
    hidden = []

    def popen(cmd, env=None, **kwargs):
        hidden.append(env is not None and env["HIP_VISIBLE_DEVICES"] == "-1")
        return _Process([{"ready": True}, {"ok": 1}])

    worker = Worker("ganja.pipeline.workers.stem_worker", ["/models"], print, popen)

    worker.leave_card()
    worker.call("notes")
    worker.stop()
    worker.call("notes")

    assert hidden == [True, False]


def test_a_cancel_reaches_only_the_job_running():
    worker, process, _, _ = _worker({"ok": None})
    job = WorkerJob(worker)

    def cancel_while_running(job_id):
        job.started(job_id)
        job.cancel()

    worker.call("notes", on_started=cancel_while_running)
    job.cancel()  # finished: nothing to stop

    assert [m["op"] for m in process.sent()] == ["notes", "cancel"]


def test_shutting_down_kills_a_job_running():
    worker, process, _, _ = _worker({"ok": None})
    killed = []
    process.kill = lambda: killed.append(True)

    with pytest.raises(WorkerDied):
        worker.call("notes", on_started=lambda job_id: worker.stop(wait=False))

    assert killed == [True] and not worker.is_alive()


def test_a_job_cancelled_before_it_started_is_cancelled_as_it_starts():
    """Cancelled as the model loaded, or as another song's job ran."""
    worker, process, _, _ = _worker({"cancelled": True})
    job = WorkerJob(worker)
    job.cancel()

    with pytest.raises(WorkerCancelled):
        worker.call("separate", on_started=job.started)

    assert [m["op"] for m in process.sent()] == ["separate", "cancel"]


# --- The worker's side: a real child process, with a model that does nothing ---

_CHILD = """
import subprocess
import sys
from ganja.pipeline.workers.protocol import Cancelled, serve

class Fatal(Exception):
    pass

def handle(state, job, cancel):
    print("stray output")  # must not reach the results
    if job["op"] == "wait":
        if not cancel.wait(10):
            return "never cancelled"
        raise Cancelled()
    if job["op"] == "fail":
        raise ValueError("bad audio")
    if job["op"] == "fatal":
        raise Fatal("out of memory")
    if job["op"] == "program":
        read = "import sys; print(len(sys.stdin.read()))"
        return subprocess.check_output([sys.executable, "-c", read], text=True).strip()
    return [state, job["op"]]

serve(lambda args: args[0], handle, fatal=(Fatal,))
"""


@pytest.fixture
def child():
    """Talk to a worker child: send it messages, get its replies once it exits."""

    def run(*messages):
        result = subprocess.run(
            [sys.executable, "-c", _CHILD, "model"],
            input="".join(json.dumps(m) + "\n" for m in messages),
            capture_output=True,
            text=True,
            timeout=60,
        )
        return [json.loads(line) for line in result.stdout.splitlines()]

    return run


_READY = {"ready": True, "on_card": False}


def test_the_child_answers_jobs_and_carries_on_after_one_fails(child):
    assert child({"op": "fail"}, {"op": "echo"}) == [
        _READY,
        {"error": "bad audio"},
        {"ok": ["model", "echo"]},
    ]


def test_the_child_stops_a_job_cancelled_as_soon_as_it_was_sent(child):
    assert child({"op": "wait"}, {"op": "cancel"}) == [_READY, {"cancelled": True}]


def test_the_child_exits_after_an_error_that_spoils_the_model(child):
    assert child({"op": "fatal"}, {"op": "echo"}) == [
        _READY,
        {"error": "out of memory", "fatal": True},
    ]


def test_programs_a_job_runs_cannot_take_the_jobs_meant_for_the_child(child):
    assert child({"op": "program"}, {"op": "echo"}) == [
        _READY,
        {"ok": "0"},
        {"ok": ["model", "echo"]},
    ]
