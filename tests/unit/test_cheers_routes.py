"""Tests for cheers sent from the phones to the TV."""

from unittest.mock import MagicMock, patch

import pytest

from pikaraoke.routes import cheers
from tests.conftest import make_route_app


@pytest.fixture
def k(monkeypatch):
    monkeypatch.setattr(cheers, "_last_cheer", 0.0)
    k = MagicMock()
    k.playback_controller.is_playing = True
    with (
        patch("pikaraoke.routes.cheers.get_karaoke_instance", return_value=k),
        patch("pikaraoke.routes.cheers.broadcast_event") as broadcast,
    ):
        k.broadcast = broadcast
        yield k


@pytest.fixture
def guest():
    return make_route_app(cheers.cheers_bp, [], admin=False).test_client()


def test_anyone_may_cheer_the_song_playing(k, guest):
    assert guest.post("/api/cheer/applause").get_json() == {"success": True}
    k.broadcast.assert_called_once_with("cheer", "applause")


def test_nothing_playing_gets_no_cheers(k, guest):
    k.playback_controller.is_playing = False
    assert guest.post("/api/cheer/heart").get_json() == {"success": False}
    k.broadcast.assert_not_called()


def test_a_flood_of_cheers_is_thinned_out(k, guest):
    for _ in range(3):
        guest.post("/api/cheer/star")
    k.broadcast.assert_called_once()


def test_only_known_cheers_reach_the_tv(k, guest):
    assert guest.post("/api/cheer/<script>").status_code == 400
    k.broadcast.assert_not_called()
