"""Tests for the routes that hand the TV its playlist, video pieces and subtitles."""

from unittest.mock import MagicMock

import pytest

from ganja.routes import stream
from tests.conftest import make_route_app


@pytest.fixture
def app():
    return make_route_app(stream.stream_bp, [("/", "home.home")])


@pytest.fixture
def k(monkeypatch, tmp_path):
    karaoke = MagicMock()
    monkeypatch.setattr(stream, "get_karaoke_instance", lambda: karaoke)
    monkeypatch.setattr(stream, "get_tmp_dir", lambda: str(tmp_path))
    monkeypatch.setattr(stream.time, "sleep", lambda _: None)
    return karaoke


def test_playlist_starts_the_song_and_is_never_cached(client, k, tmp_path):
    (tmp_path / "12.m3u8").write_text("#EXTM3U")

    response = client.get("/stream/12.m3u8")

    assert response.data == b"#EXTM3U"
    assert "no-store" in response.headers["Cache-Control"]
    k.playback_controller.start_song.assert_called_once_with("12")


@pytest.mark.parametrize("path", ["12.m3u8", "12_000.m4s", "12_init.mp4", "12.mp4", "full/12"])
def test_a_missing_stream_file_is_not_found(client, k, path):
    assert client.get(f"/stream/{path}").status_code == 404


@pytest.mark.parametrize("name", ["12_000.m4s", "12_init.mp4"])
def test_pieces_are_served_as_video(client, k, tmp_path, name):
    (tmp_path / name).write_bytes(b"piece")

    response = client.get(f"/stream/{name}")

    assert response.data == b"piece" and response.mimetype == "video/mp4"


def test_the_whole_file_is_sent_when_ffmpeg_finished_long_before(client, k, tmp_path):
    """What is left once ffmpeg ends can be more than one read."""
    content = bytes(range(256)) * 10
    (tmp_path / "12.mp4").write_bytes(content)
    k.playback_controller.ffmpeg_process = None

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(stream, "_CHUNK_BYTES", 1000)
        assert client.get("/stream/12.mp4").data == content


def test_a_seek_gets_the_part_asked_for(client, k, tmp_path):
    (tmp_path / "12.mp4").write_bytes(b"0123456789")

    response = client.get("/stream/full/12", headers={"Range": "bytes=2-4"})

    assert response.status_code == 206 and response.data == b"234"
    assert response.headers["Content-Range"] == "bytes 2-4/10"


def test_a_seek_past_the_end_is_refused(client, k, tmp_path):
    (tmp_path / "12.mp4").write_bytes(b"0123456789")

    response = client.get("/stream/full/12", headers={"Range": "bytes=50-"})

    assert response.status_code == 416


def test_subtitles_only_for_the_song_playing(client, k, tmp_path):
    song = tmp_path / "Song---dQw4w9WgXcQ.mp4"
    song.write_bytes(b"video")
    song.with_suffix(".ass").write_text("[Script Info]")
    k.playback_controller.now_playing_filename = str(song)
    k.playback_controller.now_playing_url = "/stream/12.m3u8"

    assert client.get("/subtitle/12").data == b"[Script Info]"
    assert client.get("/subtitle/99").status_code == 404
