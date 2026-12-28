"""Tests for `ganja download-models`, with the downloads themselves faked."""

import os
import threading
import time

import pytest

from ganja.pipeline import download_models
from ganja.pipeline.download_models import download_models_command


@pytest.fixture
def folder(monkeypatch, tmp_path):
    monkeypatch.setattr(download_models, "available", lambda: True)
    monkeypatch.setattr(download_models, "get_model_directory", lambda: str(tmp_path / "models"))
    monkeypatch.setattr(download_models, "_SIZES", {"a.ckpt": 100, "b.pt": 300})
    # The command changes them for the libraries' sake.
    monkeypatch.setenv("TQDM_DISABLE", "")
    monkeypatch.setattr(download_models.socket, "setdefaulttimeout", lambda seconds: None)
    return tmp_path / "models"


def _fake(monkeypatch, *downloads):
    monkeypatch.setattr(download_models, "_downloads", lambda folder: downloads)


def test_nothing_is_downloaded_without_the_add_on(monkeypatch, folder):
    monkeypatch.setattr(download_models, "available", lambda: False)

    assert download_models_command([]) == 0
    assert not folder.exists()


def test_the_progress_counts_a_model_still_on_its_way(monkeypatch, folder, capsys):
    def fetch():
        (folder / "a.ckpt.123.partial").write_bytes(bytes(100))

    _fake(monkeypatch, fetch)

    assert download_models_command([]) == 0
    assert "(25%)" in capsys.readouterr().out


def test_a_model_that_fails_does_not_stop_the_others(monkeypatch, folder, capsys):
    def fail():
        raise KeyError("no connection")  # as torch does, turned away by GitHub

    _fake(monkeypatch, fail, lambda: (folder / "b.pt").write_bytes(bytes(300)))

    assert download_models_command([]) == 1
    assert (folder / "b.pt").exists()
    assert "no connection" in capsys.readouterr().out


def test_the_skip_button_stops_a_download_that_hangs(monkeypatch, folder, tmp_path):
    ended = threading.Event()
    monkeypatch.setattr(download_models, "_STOP_S", 0.05)
    monkeypatch.setattr(download_models, "interrupt_main", lambda: None)  # unheeded
    monkeypatch.setattr(download_models.os, "_exit", lambda code: ended.set())
    (tmp_path / "skip").touch()
    partial = folder / f"a.ckpt.{os.getpid()}.partial"

    def hang():
        partial.write_bytes(bytes(50))
        ended.wait(10)

    _fake(monkeypatch, hang)

    download_models_command(["--stop-file", str(tmp_path / "skip")])

    assert ended.is_set()
    assert partial.stat().st_size == 0


def test_the_installers_skip_button_stops_it(monkeypatch, folder, tmp_path, capsys):
    stop_file = tmp_path / "skip"

    def fetch():
        stop_file.touch()
        for _ in range(500):
            time.sleep(0.01)

    later = []
    _fake(monkeypatch, fetch, lambda: later.append(True))

    assert download_models_command(["--stop-file", str(stop_file)]) == 1
    assert not later
    assert "Skipped" in capsys.readouterr().out
