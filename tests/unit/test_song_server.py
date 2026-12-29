"""Tests for one Ganja running another's model jobs, over a real connection."""

import io
import threading
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from flask import Flask
from gevent import sleep
from gevent.pywsgi import WSGIServer

from ganja.lib import song_host, song_server
from ganja.lib.preference_manager import PreferenceManager
from ganja.lib.song_host import AudioFiles, SongHost
from ganja.lib.song_server import ServerState, SongServer, base_url, file_digest
from ganja.pipeline.config import LEAD_MODEL
from ganja.pipeline.context import CancelToken, PipelineCancelled
from ganja.pipeline.workers.calls import SharedWorker, Workers, model_call
from ganja.pipeline.workers.protocol import WorkerDied, WorkerError
from ganja.routes.song_server import song_server_bp


class _Worker:
    """A computer's own worker, doing what the test tells it."""

    def __init__(self):
        self.jobs = []
        self.effect = lambda job: "done"
        self.left_card = 0
        self._listeners = []

    def call(self, op, on_started=None, **params):
        self.jobs.append((op, params))
        if on_started:
            on_started(len(self.jobs))
        return self.effect(params)

    def heard_by(self, listener):
        self._listeners.append(listener)
        return patch.object(self, "_unused", None, create=True)

    def log(self, line):
        for listener in self._listeners:
            listener(line)

    def cancel(self, job_id):
        self.cancelled = job_id

    def stop(self, wait=True):
        pass

    def leave_card(self):
        self.left_card += 1


class _House:
    """A small computer and its song server, each with a worker of its own."""

    def __init__(self, tmp_path):
        self.served = _Worker()
        workers = SimpleNamespace(has_addon=True, local_for=lambda op: self.served)
        self.preferences = PreferenceManager(str(tmp_path / "config.ini"))
        self.preferences.set("make_songs_for_others", True)
        self.host = SongHost(self.preferences, workers, tmp_path / "server")
        self.host._getting_ready = SimpleNamespace(ready=lambda: True)
        self.app = Flask(__name__)
        self.app.register_blueprint(song_server_bp)
        self.port = 0
        self.start()

        self.address = f"127.0.0.1:{self.port}"
        self.key = self.host.key
        self.while_waiting = lambda: None
        self.server = SongServer(
            lambda: self.address, lambda: self.key, wait=lambda s: self.while_waiting()
        )
        self.local = _Worker()
        self.logs = []
        self.worker = SharedWorker(self.local, self.server, self.logs.append)
        self.song = tmp_path / "song.wav"
        self.song.write_bytes(b"a song" * 500_000)
        self.out = tmp_path / "out"
        self.out.mkdir()

    def start(self):
        """Serve from a thread, with the web server Ganja uses."""
        started, self._stopping = threading.Event(), threading.Event()

        def serve():
            web = WSGIServer(("127.0.0.1", self.port), self.app, log=None)
            web.start()
            self.port = web.server_port
            started.set()
            while not self._stopping.is_set():
                sleep(0.01)
            web.stop(timeout=0)

        self._serving = threading.Thread(target=serve, daemon=True)
        self._serving.start()
        started.wait()

    def stop(self):
        self._stopping.set()
        self._serving.join()

    def notes(self, cancel=None):
        return model_call(
            cancel or CancelToken(), None, self.worker, "notes", vocals=str(self.song)
        )


@pytest.fixture
def house(tmp_path, monkeypatch):
    monkeypatch.setattr(song_host, "_ALIVE_S", 0.05)
    house = _House(tmp_path)
    k = SimpleNamespace(song_host=house.host)
    with patch("ganja.routes.song_server.get_karaoke_instance", return_value=k):
        yield house
        house.stop()


def _separation(params):
    out = Path(params["out_dir"])
    (out / "song_(vocals).wav").write_bytes(b"vocals")
    (out / "song_(other).wav").write_bytes(b"music")
    return {
        "vocals": str(out / "song_(vocals).wav"),
        "rest": str(out / "song_(other).wav"),
        "vocals_db": -4.0,
    }


def test_a_song_is_separated_on_the_server(house):
    house.served.effect = _separation

    made = model_call(
        CancelToken(),
        None,
        house.worker,
        "separate",
        wav=str(house.song),
        out_dir=str(house.out),
        model=LEAD_MODEL,
    )

    assert Path(made["vocals"]).read_bytes() == b"vocals"
    assert Path(made["rest"]).read_bytes() == b"music"
    assert Path(made["vocals"]).parent == house.out and made["vocals_db"] == -4.0
    ((op, params),) = house.served.jobs
    assert op == "separate" and params["model"] == LEAD_MODEL
    # The server works in folders of its own.
    assert Path(params["out_dir"]) != house.out
    assert house.local.jobs == []


def test_audio_the_server_has_is_not_sent_again(house):
    house.notes()
    with patch.object(house.host.files, "receive") as receive:
        house.notes()

    receive.assert_not_called()
    assert len(house.served.jobs) == 2


def test_what_the_server_logs_is_shown_here(house):
    house.served.effect = lambda params: house.served.log("Separating  42%|####")

    house.notes()

    assert "Separating  42%|####" in house.logs


@pytest.mark.parametrize("error", [WorkerDied("out of memory"), WorkerError("bad audio")])
def test_a_job_the_server_gave_up_on_is_not_tried_again(house, error):
    def fail(params):
        raise error

    house.served.effect = fail

    with pytest.raises(type(error), match=str(error)):
        house.notes()

    # As often as a Ganja tries its own: here it was asked for once.
    assert len(house.served.jobs) == (4 if isinstance(error, WorkerDied) else 2)
    assert house.server.waits == 0


def test_the_next_job_can_be_kept_off_the_servers_graphics_card(house):
    house.worker.leave_card()
    house.notes()
    house.notes()

    assert house.served.left_card == 1 and house.local.left_card == 0


def test_a_cancelled_song_stops_the_servers_job(house):
    stopped = threading.Event()
    cancel = CancelToken()

    def wait_for_cancel(params):
        cancel.cancel()
        while not hasattr(house.served, "cancelled"):
            sleep(0.01)
        stopped.set()

    house.served.effect = wait_for_cancel

    with pytest.raises(PipelineCancelled):
        house.notes(cancel)

    assert stopped.wait(10)


def test_a_job_waits_for_a_server_that_is_off(house):
    house.stop()
    seen = []

    def back_on():
        seen.append(house.server.state)
        if len(seen) == 8:
            house.start()

    house.while_waiting = back_on

    assert house.notes() == "done"
    assert set(seen) == {ServerState.AWAY}
    assert house.server.state is ServerState.OK and house.server.waits == 1


def test_a_job_cut_off_by_a_restart_starts_over(house):
    messages = house.host._messages
    asked = []

    def cut_off_once(*args):
        asked.append(1)
        if len(asked) == 1:
            # What the restarted server no longer has is sent again.
            house.host.files.path(file_digest(house.song)).unlink()
            return
        yield from messages(*args)

    with patch.object(house.host, "_messages", cut_off_once):
        assert house.notes() == "done"

    assert len(asked) == 2 and house.server.waits == 1


def test_a_job_that_keeps_taking_the_server_down_is_given_up(house):
    def cut_off(*args):
        yield {"alive": True}

    with patch.object(house.host, "_messages", cut_off):
        with pytest.raises(WorkerDied, match="keeps stopping"):
            house.notes()


def test_a_song_waiting_for_the_server_can_be_cancelled(house):
    house.stop()
    cancel = CancelToken()
    house.while_waiting = cancel.cancel

    with pytest.raises(PipelineCancelled):
        house.notes(cancel)
    house.start()


def test_a_server_taken_out_of_the_settings_leaves_the_job_to_this_computer(house):
    house.key = "wrong"

    def unset():
        house.address = ""

    house.while_waiting = unset

    assert house.notes() == "done"
    assert len(house.local.jobs) == 1 and house.served.jobs == []


def test_without_the_add_on_a_job_waits_for_a_server_to_be_set_again(house):
    house.server._is_needed = lambda: True
    address, house.address = house.address, ""
    waited = []

    def set_again():
        waited.append(1)
        if len(waited) == 20:
            house.address = address

    house.while_waiting = set_again

    assert house.notes() == "done"
    assert house.local.jobs == [] and len(house.served.jobs) == 1


def test_without_a_server_jobs_run_here(house):
    house.address = " "

    assert house.notes() == "done"
    assert house.local.jobs == [("notes", {"vocals": str(house.song)})]
    assert house.server.describe() is None


@pytest.mark.parametrize("how", ["as shown", "without dashes", "in small letters"])
def test_the_key_works_however_it_was_copied(house, how):
    changed = {"without dashes": house.key.replace("-", ""), "in small letters": house.key.lower()}
    house.key = f" {changed.get(how, house.key)} "

    assert house.server.check() is ServerState.OK


def test_the_server_says_why_it_takes_no_jobs(house, monkeypatch):
    house.key = "ABCD"
    assert house.server.check() is ServerState.WRONG_KEY
    house.key = house.host.key

    monkeypatch.setattr(song_server, "PROTOCOL", 0)
    assert house.server.check() is ServerState.THIS_OLD
    monkeypatch.setattr(song_server, "PROTOCOL", 2)
    assert house.server.check() is ServerState.SERVER_OLD
    monkeypatch.undo()

    house.preferences.set("make_songs_for_others", False)
    assert house.server.check() is ServerState.OFF


@pytest.mark.parametrize("address", ["[abc", "a..b", "x" * 80, "my server"])
def test_what_is_no_address_does_not_answer(house, address):
    house.address = address

    assert house.server.check() is ServerState.AWAY


def test_a_server_back_by_the_next_song_is_not_away_for_it(house):
    now = 0
    house.server._clock = lambda: now
    house.preferences.set("make_songs_for_others", False)
    house.server.check()
    now = 3600
    assert house.server.is_away

    house.preferences.set("make_songs_for_others", True)
    with patch.object(house.host, "warm"):
        house.server.warm()

    assert not house.server.is_away


def test_something_else_at_the_address_is_not_a_song_server(house):
    house.address += "/elsewhere"

    assert house.server.check() is ServerState.NOT_FOUND


def test_a_restart_is_not_yet_being_away(house):
    now = 0.0
    house.server._clock = lambda: now
    house.stop()

    house.server.check()
    assert not house.server.is_away
    now = 31.0
    assert house.server.is_away
    house.start()
    house.server.check()
    assert not house.server.is_away


@pytest.mark.parametrize(
    "job",
    [
        {},
        {"op": "dance", "file": "0" * 64, "params": {}},
        {"op": "notes", "file": "0" * 64, "params": {"out_dir": "/etc"}},
        {"op": "separate", "file": "0" * 64, "params": {"model": "somebody_elses.ckpt"}},
    ],
)
def test_only_jobs_a_ganja_sends_are_run(house, job):
    headers = {"X-Ganja-Key": house.key, "X-Ganja-Protocol": "1"}

    reply = house.app.test_client().post("/api/song_server/jobs", json=job, headers=headers)

    assert reply.status_code == 400 and house.served.jobs == []


def test_nothing_is_served_without_the_key(house):
    client = house.app.test_client()

    for rule in house.app.url_map.iter_rules():
        if rule.endpoint.startswith("song_server."):
            method = "POST" if "POST" in rule.methods else "PUT" if "PUT" in rule.methods else "GET"
            path = rule.rule.replace("<digest>", "0" * 64)
            assert client.open(path, method=method).status_code == 403


def test_a_file_that_is_not_the_one_named_is_turned_down(house):
    headers = {"X-Ganja-Key": house.key, "X-Ganja-Protocol": "1"}
    url = f"/api/song_server/files/{'0' * 64}"

    reply = house.app.test_client().put(url, data=b"other", headers=headers)

    assert reply.status_code == 400 and house.host.files.path("0" * 64) is None


def test_the_oldest_audio_goes_when_there_is_no_room(tmp_path):
    files = AudioFiles(tmp_path / "files", most_bytes=25)
    names = [sha256(bytes([i]) * 10).hexdigest() for i in range(4)]

    # The first is still being read, whatever its age.
    with files.using(names[0]):
        for i, name in enumerate(names):
            assert files.receive(io.BytesIO(bytes([i]) * 10), name)

    assert [files.path(name) is not None for name in names] == [True, False, True, True]


@pytest.mark.parametrize("name", ["../config.ini", "0" * 63, ""])
def test_only_names_of_audio_are_looked_up(tmp_path, name):
    (tmp_path / "config.ini").write_text("secret")

    assert AudioFiles(tmp_path / "files").path(name) is None


@pytest.mark.parametrize(
    "address, url",
    [
        ("192.168.0.5", "http://192.168.0.5:5555"),
        (" tower.local/ ", "http://tower.local:5555"),
        ("192.168.0.5:8080", "http://192.168.0.5:8080"),
        ("tower/karaoke", "http://tower:5555/karaoke"),
        ("https://songs.example/", "https://songs.example"),
    ],
)
def test_an_address_is_taken_as_people_type_it(address, url):
    assert base_url(address) == url


def test_a_server_stands_in_for_the_add_on():
    address = ""
    workers = Workers("/models", print, SongServer(lambda: address, lambda: ""))
    workers.__dict__.update(has_addon=False, _has_chart_addon=False)

    assert not workers.available() and not workers.charts_available()
    address = "192.168.0.5"
    assert workers.available() and workers.charts_available()
