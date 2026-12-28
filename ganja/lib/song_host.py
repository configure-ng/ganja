"""Runs this computer's AI models for another Ganja on the network.

The server's side of song_server.py. Audio comes and goes as files named by
their SHA-256, so none is sent twice, and nothing the other side sends is ever
taken for a path. A job lasts as long as the connection that asked for it.
"""

import hmac
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from gevent import getcurrent, sleep, spawn
from gevent.queue import Empty, Queue

from ganja.lib.preference_manager import PreferenceManager
from ganja.lib.song_server import (
    JOB_AUDIO,
    JOB_FILES,
    PROTOCOL,
    ServerState,
    clean_key,
    file_digest,
)
from ganja.pipeline.config import DEREVERB_MODEL, LEAD_MODEL, SEPARATION_MODEL
from ganja.pipeline.context import CancelToken, PipelineCancelled
from ganja.pipeline.workers.calls import Workers, model_call
from ganja.pipeline.workers.protocol import WorkerDied

# No 0, 1, 8, 9, O or I, which are mistaken for one another when typed.
_KEY_LETTERS = "234567ABCDEFGHJKLMNPQRSTUVWXYZ"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MODELS = (SEPARATION_MODEL, LEAD_MODEL, DEREVERB_MODEL)
# What a job may be told besides its audio.
_PARAMS = ("model", "text", "language")
# A line is sent at least this often, which is also how a gone connection is noticed.
_ALIVE_S = 1
# The files kept, the ones used last: about a dozen songs' worth.
_MOST_KEPT_BYTES = 4 * 2**30
_CHUNK = 1024 * 1024
_DOWNLOAD = [sys.executable, "-c", "from ganja.cli import main; main()", "download-models"]


class BadJob(ValueError):
    """A job no Ganja would send."""


class AudioFiles:
    """Audio sent here and made here, by its SHA-256, the oldest dropped for room."""

    def __init__(self, folder: Path, most_bytes: int = _MOST_KEPT_BYTES) -> None:
        self.folder = folder
        self._most_bytes = most_bytes
        self._in_use: Counter[str] = Counter()
        # Left over from the last run: nobody is waiting for them any more.
        shutil.rmtree(folder, ignore_errors=True)

    def path(self, digest: str) -> Path | None:
        """Where a file is, now the last to be dropped; None if it is not here."""
        path = self.folder / f"{digest}.wav"
        if not _DIGEST.fullmatch(digest) or not path.is_file():
            return None
        os.utime(path)
        return path

    def receive(self, stream: BinaryIO, digest: str) -> bool:
        """Take in a file being sent; whether it arrived whole."""
        with self.workspace() as folder:
            part = folder / "sent.wav"
            with open(part, "wb") as f:
                shutil.copyfileobj(stream, f, _CHUNK)
            if file_digest(part) != digest:
                return False
            self._keep(part, digest)
        return True

    def add(self, path: Path) -> str:
        """Take in a file made here; its name from now on."""
        digest = file_digest(path)
        self._keep(path, digest)
        return digest

    @contextmanager
    def workspace(self) -> Iterator[Path]:
        self.folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.folder) as folder:
            yield Path(folder)

    @contextmanager
    def using(self, digest: str) -> Iterator[None]:
        """Keep a file from being dropped while a job reads it."""
        self._in_use[digest] += 1
        try:
            yield
        finally:
            self._in_use[digest] -= 1

    def _keep(self, path: Path, digest: str) -> None:
        os.replace(path, self.folder / f"{digest}.wav")
        os.utime(self.folder / f"{digest}.wav")
        kept = sorted(self.folder.glob("*.wav"), key=lambda p: p.stat().st_mtime_ns, reverse=True)
        total = 0
        for file in kept:
            total += file.stat().st_size
            if total > self._most_bytes and file.stem != digest and not self._in_use[file.stem]:
                file.unlink()


class _JobLog(logging.Handler):
    """Passes on what is logged about a job in the greenlet that runs it."""

    def __init__(self, tell: Callable[[str], None]) -> None:
        super().__init__(logging.INFO)
        self._greenlet = getcurrent()
        self._tell = tell

    def emit(self, record: logging.LogRecord) -> None:
        if getcurrent() is self._greenlet:
            self._tell(record.getMessage())


class SongHost:
    """Takes jobs from another Ganja, if the settings say so."""

    def __init__(
        self,
        preferences: PreferenceManager,
        workers: Workers,
        folder: Path,
        download_command: list[str] | None = None,
    ) -> None:
        self._preferences = preferences
        self._workers = workers
        self.files = AudioFiles(folder)
        self._download_command = download_command or _DOWNLOAD
        # Downloading the models, once a run, for whoever listens to wait for.
        self._getting_ready = None
        self._listeners: set[Callable[[str], None]] = set()

    @property
    def is_on(self) -> bool:
        return bool(self._preferences.get_or_default("make_songs_for_others"))

    @property
    def key(self) -> str:
        """What the other Ganja has to show, made up when first asked for."""
        key = self._preferences.get("song_host_key", "", section="SECRETS")
        if not key:
            letters = [secrets.choice(_KEY_LETTERS) for _ in range(20)]
            key = "-".join("".join(letters[i : i + 5]) for i in range(0, 20, 5))
            self._preferences.set("song_host_key", key, section="SECRETS")
        return key

    def refusal(self, key: str, protocol: str) -> ServerState | None:
        """Why whoever asks cannot be helped; None if they can."""
        if not self.is_on:
            return ServerState.OFF
        if not hmac.compare_digest(clean_key(key), clean_key(self.key)):
            return ServerState.WRONG_KEY
        if protocol != str(PROTOCOL):
            return ServerState.OTHER_PROTOCOL
        if not self._workers.has_addon:
            return ServerState.NO_ADDON
        return None

    def get_ready(self) -> None:
        """Download the models that are missing, in the background, so that the
        first song does not wait for them."""
        if self._getting_ready is None and self.is_on and self._workers.has_addon:
            self._getting_ready = spawn(self._download_models)

    def warm(self) -> None:
        """Load the models, unless they are still being downloaded."""
        self.get_ready()
        if self._getting_ready.ready():
            self._workers.warm_local()

    def run(self, job: dict) -> Iterator[dict]:
        """Run a job, giving messages as it goes: what it logs, a sign of life
        every second, and last its result. Closing the iterator stops the job."""
        op, digest, params = job.get("op"), job.get("file"), job.get("params")
        if op not in JOB_AUDIO or not isinstance(params, dict) or not set(params) <= set(_PARAMS):
            raise BadJob("unknown job")
        if params.get("model", SEPARATION_MODEL) not in _MODELS:
            raise BadJob("unknown model")
        audio = self.files.path(digest) if isinstance(digest, str) else None
        if audio is None:
            raise FileNotFoundError("the job's audio has not been sent")
        return self._messages(op, digest, audio, params, bool(job.get("on_processor")))

    def _messages(
        self, op: str, digest: str, audio: Path, params: dict, on_processor: bool
    ) -> Iterator[dict]:
        messages: Queue = Queue()
        cancel = CancelToken()

        def work() -> None:
            handler = _JobLog(lambda line: messages.put({"log": line}))
            logging.getLogger().addHandler(handler)
            try:
                with self.files.using(digest):
                    result = self._work(op, audio, params, on_processor, cancel, messages)
                messages.put({"ok": result})
            except PipelineCancelled:
                logging.info(f"Song server: {op} was cancelled by the other Ganja")
            except WorkerDied as e:
                messages.put({"died": str(e)})
            except Exception as e:  # the other side hears of it, and this one goes on
                logging.exception(f"Song server: {op} failed")
                messages.put({"error": str(e)})
            finally:
                logging.getLogger().removeHandler(handler)

        spawn(work)
        try:
            while True:
                try:
                    message = messages.get(timeout=_ALIVE_S)
                except Empty:
                    message = {"alive": True}
                yield message
                if message.keys() & {"ok", "died", "error"}:
                    return
        finally:
            cancel.cancel()

    def _work(
        self,
        op: str,
        audio: Path,
        params: dict,
        on_processor: bool,
        cancel: CancelToken,
        messages: Queue,
    ):
        worker = self._workers.local_for(op)

        def tell(line: str) -> None:
            messages.put({"log": line})

        with self._heard_by(tell), worker.heard_by(tell), self.files.workspace() as folder:
            self.get_ready()
            while not self._getting_ready.ready():
                cancel.check()
                sleep(_ALIVE_S)
            if on_processor:
                worker.stop()
                worker.leave_card()
            params = params | {JOB_AUDIO[op]: str(audio)}
            if op == "separate":
                params["out_dir"] = str(folder)
            result = model_call(cancel, None, worker, op, **params)
            if op == "separate":
                result |= {name: self.files.add(Path(result[name])) for name in JOB_FILES}
            return result

    @contextmanager
    def _heard_by(self, listener: Callable[[str], None]) -> Iterator[None]:
        self._listeners.add(listener)
        try:
            yield
        finally:
            self._listeners.remove(listener)

    def _download_models(self) -> None:
        """Run `ganja download-models`. What it fails to get, the workers do."""
        logging.info("Song server: checking the AI models")
        try:
            process = subprocess.Popen(
                self._download_command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            with process:
                for line in process.stdout:
                    line = line.strip()
                    logging.debug(line)
                    for listener in list(self._listeners):
                        listener(line)
        except OSError as e:
            logging.warning(f"Song server: could not download the AI models: {e}")
            return
        logging.info(f"Song server: ready for songs (code {process.returncode})")
