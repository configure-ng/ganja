"""The song server: another Ganja on the network that runs the AI models for this one.

For a small computer in the living room and a graphics card elsewhere. Single
model jobs go over, not whole songs: each step's audio is sent, unless the server
still has it, and what it makes is fetched. So the library, the lyrics and all
that decides on them stay here. song_host.py is the server's side.

A server that is off or restarting fails nothing: a job waits for it and starts
over, so only the step cut off is lost.
"""

import enum
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import urlsplit

import requests
from flask_babel import _
from gevent import sleep

from ganja.pipeline.workers.protocol import WorkerCancelled, WorkerDied, WorkerError

# Raise it whenever the jobs, their parameters or their results change: two
# Ganjas that differ in it do not work together.
PROTOCOL = 1
KEY_HEADER = "X-Ganja-Key"
PROTOCOL_HEADER = "X-Ganja-Protocol"
API = "/api/song_server"

# The audio each job reads, by the name of its parameter.
JOB_AUDIO = {
    "separate": "wav",
    "notes": "vocals",
    "language": "audio",
    "align": "audio",
    "transcribe": "audio",
    "transcribe_lines": "audio",
}
# The files a separation makes, by their names in its result.
JOB_FILES = ("vocals", "rest")

_PORT = 5555
_CONNECT_S = 5
# The server sends a line every second a job runs.
_SILENCE_S = 30
_CHUNK = 1024 * 1024
# How often a server that is away is asked for again.
_RETRY_S = 5
# Away for less than this is a restart, which singers can wait for.
_GRACE_S = 30
# A job that loses this many connections is what takes the server down.
_MOST_LOST = 5


class ServerState(enum.Enum):
    """How the song server answers."""

    OK = "ok"
    AWAY = "away"
    # The server's own reasons, as it sends them (song_host.py).
    OFF = "off"
    NO_ADDON = "no_addon"
    WRONG_KEY = "wrong_key"
    OTHER_PROTOCOL = "other_protocol"
    # Told apart here, from the two versions.
    SERVER_OLD = "server_old"
    THIS_OLD = "this_old"
    NOT_FOUND = "not_found"

    def explain(self) -> str:
        """What is the matter and what to do, in the language of whoever is told."""
        return {
            # MSG: State of the song server, the computer that makes songs karaoke for this one.
            ServerState.OK: _("Connected to the song server."),
            # MSG: State of the song server, the computer that makes songs karaoke for this one.
            ServerState.AWAY: _(
                "The song server does not answer. Songs wait until it is back; check that it is"
                " on and that its address is right."
            ),
            # MSG: State of the song server. The text in quotes is a setting's name.
            ServerState.OFF: _(
                'The song server is not set up to help: turn on "Make songs for another Ganja" in'
                " its settings."
            ),
            # MSG: State of the song server, the computer that makes songs karaoke for this one.
            ServerState.NO_ADDON: _("The song server does not have the AI add-on, which it needs."),
            # MSG: State of the song server. The key is a code copied from the server's settings.
            ServerState.WRONG_KEY: _(
                "The song server does not accept the key. Copy it from the server's settings again."
            ),
            # MSG: State of the song server, the computer that makes songs karaoke for this one.
            ServerState.SERVER_OLD: _(
                "The song server has an older version of Ganja: update it. Songs wait until then."
            ),
            # MSG: State of the song server, the computer that makes songs karaoke for this one.
            ServerState.THIS_OLD: _(
                "The song server has a newer version of Ganja: update this one. Songs wait until then."
            ),
            # MSG: State of the song server, the computer that makes songs karaoke for this one.
            ServerState.NOT_FOUND: _(
                "No song server was found at this address. Check the address, and that Ganja there"
                " is up to date."
            ),
        }[self]


class ServerUnset(Exception):
    """The song server was taken out of the settings while a job waited for it,
    and this computer can do the job."""


class _Refused(Exception):
    """The server cannot take jobs now."""

    def __init__(self, state: ServerState) -> None:
        super().__init__(state.value)
        self.state = state


def clean_key(key: str) -> str:
    """A key as compared: however it was copied, with or without its dashes."""
    return re.sub(r"[^0-9A-Z]", "", key.upper(), flags=re.ASCII)


def base_url(address: str) -> str:
    """A server's address as typed ("192.168.0.5") as the start of its URLs."""
    address = address.strip().rstrip("/")
    if "://" in address:
        return address
    host, slash, path = address.partition("/")
    if urlsplit(f"//{host}").netloc.rpartition(":")[2].isdigit():
        return f"http://{address}"
    return f"http://{host}:{_PORT}{slash}{path}"


def file_digest(path: str | Path) -> str:
    """A file's SHA-256, letting the web server answer in between."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(_CHUNK):
            digest.update(chunk)
            sleep(0)
    return digest.hexdigest()


class SongServer:
    """The song server set in the settings, if any, and how it was last found."""

    def __init__(
        self,
        address: Callable[[], str],
        key: Callable[[], str],
        on_change: Callable[[], None] = lambda: None,
        is_needed: Callable[[], bool] = lambda: False,
        clock: Callable[[], float] = time.monotonic,
        wait: Callable[[float], None] = sleep,
    ) -> None:
        """is_needed: whether this computer has no add-on to do without a server."""
        self._address = address
        self._key = key
        self._on_change = on_change
        self._is_needed = is_needed
        self._clock = clock
        self._wait = wait
        self._http = requests.Session()
        # A proxy for the internet does not know the house's computers.
        self._http.trust_env = False
        # None until the server has been asked for.
        self.state: ServerState | None = None
        self._away_since: float | None = None
        # How many times jobs had to wait for it.
        self.waits = 0

    @property
    def is_set(self) -> bool:
        return bool(self._address().strip())

    @property
    def takes_jobs(self) -> bool:
        """Whether jobs are the server's. Taken out of the settings where they can
        be done nowhere else, they wait for one to be set again."""
        return self.is_set or self._is_needed()

    @property
    def is_away(self) -> bool:
        """Whether jobs are held up, and not just by a restart."""
        return (
            self.takes_jobs
            and self._away_since is not None
            and self._clock() - self._away_since >= _GRACE_S
        )

    def describe(self) -> dict | None:
        """The server as the pages show it; None if there is none."""
        if not self.is_set:
            return None
        return {
            "address": self._address().strip(),
            "state": self.state.value if self.state else None,
            "explanation": self.state.explain() if self.state else None,
        }

    def check(self) -> ServerState:
        """Ask the server whether it can take jobs."""
        try:
            self._request("GET", "").close()
            state = ServerState.OK
        except _Refused as e:
            state = e.state
        except (requests.RequestException, WorkerError, ValueError):  # no address at all, too
            state = ServerState.AWAY
        self._found(state)
        return state

    def warm(self) -> None:
        """Have the server load its models ahead of the first job. One found away long
        ago is found again here, before its song is taken for one that has to wait."""
        if self.check() is not ServerState.OK:
            return
        try:
            self._request("POST", "/warm").close()
        except (_Refused, requests.RequestException, WorkerError) as e:  # the job will say so
            logging.debug(f"Song server: not warmed up: {e}")

    def run(
        self,
        op: str,
        params: dict,
        on_log: Callable[[str], None],
        is_cancelled: Callable[[], bool],
        on_processor: bool = False,
    ):
        """Run a worker's job on the server, for as long as it takes the server to
        be there. ``on_processor`` keeps it off the server's graphics card."""
        audio = JOB_AUDIO[op]
        rest = {k: v for k, v in params.items() if k not in (audio, "out_dir") and v is not None}
        digest = file_digest(params[audio])
        job = {"op": op, "file": digest, "params": rest, "on_processor": on_processor}
        lost = 0
        while True:
            if is_cancelled():
                raise WorkerCancelled()
            try:
                result = self._run_once(job, Path(params[audio]), on_log, is_cancelled)
                if op == "separate":
                    out_dir = Path(params["out_dir"])
                    for name in JOB_FILES:
                        result[name] = self._fetch(result[name], out_dir, is_cancelled)
                return result
            except _Refused as e:
                self._found(e.state)
            except (requests.RequestException, ValueError) as e:
                logging.warning(f"Song server: the connection was lost: {e}")
                lost += 1
                self._found(ServerState.AWAY)
                if lost >= _MOST_LOST:
                    raise _final(WorkerDied("the song server keeps stopping at this job")) from e
            self._wait_for_server(is_cancelled)

    def _wait_for_server(self, is_cancelled: Callable[[], bool]) -> None:
        self.waits += 1
        while True:
            for _second in range(_RETRY_S):
                self._wait(1)
                if is_cancelled():
                    raise WorkerCancelled()
                if not self.takes_jobs:
                    raise ServerUnset()
            if self.check() is ServerState.OK:
                return

    def _run_once(
        self,
        job: dict,
        audio: Path,
        on_log: Callable[[str], None],
        is_cancelled: Callable[[], bool],
    ):
        reply = self._request("POST", "/jobs", json=job, stream=True)
        if reply.status_code == 404:
            reply.close()
            sent = _chunks(audio, is_cancelled)
            self._request("PUT", f"/files/{job['file']}", data=sent).close()
            reply = self._request("POST", "/jobs", json=job, stream=True)
        if reply.status_code != 200:
            reply.close()
            raise requests.ConnectionError("the server lost the audio just sent")
        self._found(ServerState.OK)
        # Closing the connection is what stops the job there.
        with reply:
            for line in reply.iter_lines(chunk_size=None):
                if is_cancelled():
                    raise WorkerCancelled()
                message = json.loads(line)
                if "log" in message:
                    on_log(message["log"])
                elif "ok" in message:
                    return message["ok"]
                elif "died" in message:
                    raise _final(WorkerDied(message["died"]))
                elif "error" in message:
                    raise _final(WorkerError(message["error"]))
        raise requests.ConnectionError("the server ended the job without a result")

    def _fetch(self, digest: str, folder: Path, is_cancelled: Callable[[], bool]) -> str:
        """Get a file the server made; its path here."""
        path = folder / f"{digest}.wav"
        with self._request("GET", f"/files/{digest}", stream=True) as reply:
            if reply.status_code != 200:
                raise requests.ConnectionError("the server no longer has a file it made")
            with open(path, "wb") as f:
                for chunk in reply.iter_content(_CHUNK):
                    if is_cancelled():
                        raise WorkerCancelled()
                    f.write(chunk)
        if file_digest(path) != digest:
            raise requests.ConnectionError("a file arrived damaged")
        return str(path)

    def _request(self, method: str, path: str, **options) -> requests.Response:
        """Ask the server something. A 404 is given back when it is the server's
        own, for a file it does not have; other refusals raise."""
        headers = {KEY_HEADER: clean_key(self._key()), PROTOCOL_HEADER: str(PROTOCOL)}
        reply = self._http.request(
            method,
            base_url(self._address()) + API + path,
            headers=headers,
            timeout=(_CONNECT_S, _SILENCE_S),
            allow_redirects=False,
            **options,
        )
        ours = PROTOCOL_HEADER in reply.headers
        if ours and (reply.ok or reply.status_code == 404):
            return reply
        with reply:
            if not ours:
                # An older Ganja, or another program altogether.
                raise _Refused(ServerState.NOT_FOUND)
            if reply.status_code != 403:
                raise _final(WorkerError(f"the song server answered {reply.status_code}"))
            state = ServerState(reply.json()["refused"])
            if state is ServerState.OTHER_PROTOCOL:
                newer = int(reply.headers[PROTOCOL_HEADER]) > PROTOCOL
                state = ServerState.THIS_OLD if newer else ServerState.SERVER_OLD
            raise _Refused(state)

    def _found(self, state: ServerState) -> None:
        if state is ServerState.OK:
            self._away_since = None
        elif self._away_since is None:
            self._away_since = self._clock()
        if state is not self.state:
            self.state = state
            logging.info(f"Song server: {state.value}")
            self._on_change()


def _final(error: WorkerDied | WorkerError) -> WorkerDied | WorkerError:
    """An error not worth trying again: the server has done so already."""
    error.final = True
    return error


def _chunks(path: Path, is_cancelled: Callable[[], bool]) -> Iterator[bytes]:
    with open(path, "rb") as f:
        while chunk := f.read(_CHUNK):
            if is_cancelled():
                raise WorkerCancelled()
            yield chunk
