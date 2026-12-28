"""Tests for the whole engine put together: its real managers, on a temporary library."""

import json
from unittest.mock import MagicMock

import pytest

from ganja import karaoke as karaoke_module
from ganja.karaoke import Karaoke
from ganja.lib.library_scanner import ScanResult

SONG = "Adele - Hello---YQHsXMglC9A.mp4"


@pytest.fixture
def start(tmp_path, monkeypatch):
    """Start an engine on a library of one song. No threads, programs or network."""
    songs = tmp_path / "songs"
    songs.mkdir()
    (songs / SONG).write_bytes(b"video")
    for module in ("karaoke", "lib.karaoke_database", "lib.karaoke_files"):
        monkeypatch.setattr(
            f"ganja.{module}.get_data_directory", lambda: str(tmp_path), raising=False
        )
    for name, value in {
        "get_ffmpeg_version": "7.1",
        "is_transpose_enabled": True,
        "supports_hardware_h264_encoding": False,
        "get_youtubedl_version": "2026.12.01",
        "get_ip": "192.168.1.20",
        "is_raspberry_pi": False,
    }.items():
        monkeypatch.setattr(karaoke_module, name, lambda *_, value=value: value)
    for name in ("SoundManager", "DownloadManager", "KeepAwake", "Workers", "DurationPopulator"):
        monkeypatch.setattr(karaoke_module, name, MagicMock())
    monkeypatch.setattr(Karaoke, "sync_library", MagicMock())
    monkeypatch.setattr(Karaoke, "prepare_library", MagicMock())
    engines = []

    def start_engine(**options) -> Karaoke:
        options = {"port": 5555, "enable_mic_passthrough": False} | options
        engine = Karaoke(
            download_path=str(songs),
            config_file_path=str(tmp_path / "config.ini"),
            socketio=MagicMock(),
            **options,
        )
        for manager in ("processing_manager", "lyrics_manager", "chart_manager", "karaoke_files"):
            setattr(engine, manager, MagicMock())
        engine.chart_manager.melody.return_value = None
        engines.append(engine)
        return engine

    yield start_engine
    for engine in engines:
        engine.db.close()


@pytest.fixture
def engine(start):
    return start()


@pytest.fixture
def song(engine):
    return next(iter(engine.song_manager.songs))


def _sent(engine, event):
    return [call.args[1:] for call in engine.socketio.emit.call_args_list if call.args[0] == event]


def test_a_first_start_finds_the_songs_and_the_next_one_remembers_them(start):
    first = start()
    assert [first.song_manager.display_name_from_path(s) for s in first.song_manager.songs] == [
        "Adele - Hello"
    ]
    first.sync_library.assert_not_called()

    again = start()

    assert list(again.song_manager.songs) == list(first.song_manager.songs)
    again.sync_library.assert_called_once()


@pytest.mark.parametrize(
    "options, url",
    [
        ({}, "http://192.168.1.20:5555"),
        ({"url_base_path": "/ganja"}, "http://192.168.1.20:5555/ganja"),
        ({"url": "https://sing.example"}, "https://sing.example"),
        (
            {"url": "https://sing.example/", "url_base_path": "/ganja"},
            "https://sing.example/ganja",
        ),
        ({"url": "https://sing.example/k", "url_base_path": "/ganja"}, "https://sing.example/k"),
    ],
)
def test_the_address_phones_are_sent_to(start, options, url):
    assert start(**options).url.rstrip("/") == url


def test_a_queued_song_is_sung_and_logged_to_its_singer(engine, song):
    engine.preferences.set("splash_delay", 0)
    engine.playback_controller.play_file = MagicMock(return_value=MagicMock(success=True))
    engine.queue_manager.enqueue(song, "Ann")

    engine._play_next()

    engine.playback_controller.play_file.assert_called_once_with(song, "Ann", 0)
    assert engine.queue_manager.queue == []
    engine.events.emit("song_ended", "complete")
    assert engine.play_history.get_turns_taken() == {"ann": 1}


def test_a_song_that_would_not_play_is_not_logged(engine, song):
    engine.preferences.set("splash_delay", 0)
    engine.playback_controller.play_file = MagicMock(
        return_value=MagicMock(success=False, error="No ffmpeg")
    )
    engine.queue_manager.enqueue(song, "Ann")

    engine._play_next()

    assert engine.db.query("SELECT * FROM plays") == []
    assert ("No ffmpeg::is-danger",) in _sent(engine, "notification")


def test_a_scan_tells_the_room_what_changed(engine):
    engine._apply_scan_result(ScanResult(added=2, moved=0, deleted=1, circuit_tripped=False))

    assert ("Library updated: 2 added, 1 removed::is-success",) in _sent(engine, "notification")


def test_a_missing_drive_is_reported_rather_than_emptying_the_library(engine, song):
    engine._apply_scan_result(ScanResult(added=0, moved=0, deleted=0, circuit_tripped=True))

    assert song in engine.song_manager.songs
    assert "too many songs missing" in _sent(engine, "notification")[-1][0]


def test_a_downloaded_song_is_made_karaoke_with_the_lyrics_picked(engine, song):
    engine.register_downloaded_song(song, "YQHsXMglC9A", True, {"lrclib_id": 7})

    assert engine.db.is_karaoke(song)
    engine.lyrics_manager.pick.assert_called_once_with(song, 7)
    assert _sent(engine, "song_downloaded") == [({"youtube_id": "YQHsXMglC9A", "path": song},)]


def test_a_song_downloaded_as_is_stays_as_is(engine, song):
    engine.register_downloaded_song(song, "YQHsXMglC9A")

    assert not engine.db.is_karaoke(song)


def test_a_song_being_processed_is_not_started_over(engine, song):
    engine.processing_manager.status.return_value = "processing"

    assert engine.make_karaoke(song) is False
    assert not engine.db.is_karaoke(song)


def test_only_what_a_song_is_missing_is_made_again(engine, song):
    engine.db.set_karaoke(song)
    engine.processing_manager.incomplete.return_value = {}
    engine.karaoke_files.failed = set()
    assert engine.redo_missing(song) is False

    engine.db.set_lyrics(song, json.dumps({"lines": [{"t": 1.0, "text": "Hello"}]}), 0.0)
    engine.processing_manager.incomplete.return_value = {song: [MagicMock(value="chart")]}
    engine.processing_manager.redo_missing.return_value = False

    assert engine.incomplete_songs() == {song: ["chart"]}
    assert engine.redo_missing(song) is True
    engine.chart_manager.retry.assert_called_once_with(song)
    engine.lyrics_manager.request.assert_not_called()
    assert engine.db.get_lyrics(song)["lyrics"]
