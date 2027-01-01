import json
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from ganja.routes.controller import controller_bp


@pytest.fixture
def app():
    """Create a Flask app for testing."""
    test_app = Flask(__name__)
    test_app.register_blueprint(controller_bp)
    return test_app


@pytest.fixture
def client(app):
    """Create a test client."""
    return app.test_client()


class TestControllerRoutes:
    """Tests for playback control routes."""

    @patch("ganja.routes.controller.get_karaoke_instance")
    def test_play_arms_manual_start(self, mock_get_instance, client):
        """POST /api/play arms the waiting song without touching the player."""
        mock_karaoke = MagicMock()
        mock_get_instance.return_value = mock_karaoke

        response = client.post("/api/play")

        assert response.status_code == 200
        assert json.loads(response.data) == {"success": True}
        mock_karaoke.playback_controller.request_start.assert_called_once_with()


@pytest.fixture
def k():
    with (
        patch("ganja.routes.controller.get_karaoke_instance") as get,
        patch("ganja.routes.controller.broadcast_event") as broadcast,
    ):
        get.return_value.broadcast = broadcast
        yield get.return_value


@pytest.mark.parametrize(
    "url",
    [
        "/api/volume/loud",
        "/api/volume/nan",
        "/api/volume/2",
        "/api/transpose/high",
        "/api/transpose/99",
    ],
)
def test_a_value_that_makes_no_sense_reaches_no_player(client, k, url):
    assert client.post(url).status_code == 400
    k.broadcast.assert_not_called()
    k.volume_change.assert_not_called()
    k.transpose_current.assert_not_called()


def test_the_volume_is_set(client, k):
    assert client.post("/api/volume/0.5").status_code == 200
    k.broadcast.assert_called_once_with("volume", "0.5")
    k.volume_change.assert_called_once_with(0.5)


def test_transposing_leaves_stopping_the_player_to_the_requeue(client, k):
    """A refused requeue must not stop the song on the TV."""
    assert client.post("/api/transpose/-3").status_code == 200
    k.transpose_current.assert_called_once_with(-3)
    k.broadcast.assert_not_called()


@pytest.mark.parametrize("paused, event", [(False, "play"), (True, "pause")])
def test_pausing_toggles(client, k, paused, event):
    k.playback_controller.pause.return_value = True
    k.playback_controller.is_paused = paused  # As it is once toggled.
    client.post("/api/pause")
    k.broadcast.assert_called_once_with(event)
    k.playback_controller.pause.assert_called_once_with()


def test_a_song_still_loading_is_not_paused_on_the_tv(client, k):
    k.playback_controller.pause.return_value = False
    client.post("/api/pause")
    k.broadcast.assert_not_called()


@pytest.mark.parametrize("playing", [True, False])
def test_skipping_fades_the_tv_only_when_a_song_plays(client, k, playing):
    k.playback_controller.is_playing = playing
    client.post("/api/skip")
    assert k.broadcast.called == playing
    k.skip.assert_called_once_with()


@pytest.mark.parametrize("autoplay", [True, False])
def test_restarting_replays_in_place_with_autoplay(client, k, autoplay):
    k.preferences.get_or_default.return_value = autoplay
    client.post("/api/restart")
    assert k.broadcast.called == autoplay
    k.restart.assert_called_once_with()


@pytest.mark.parametrize("step", ["up", "down"])
def test_the_volume_steps(client, k, step):
    client.post(f"/api/vol_{step}")
    k.broadcast.assert_called_once_with("volume", step)


def test_the_tempo_is_set_in_percent(client, k):
    k.playback_controller.set_tempo.return_value = True

    assert client.post("/api/tempo/85").get_json() == {"success": True}
    k.playback_controller.set_tempo.assert_called_once_with(0.85)


def test_guide_vocals_are_set_in_percent(client, k):
    assert client.post("/api/guide_vocals/25").status_code == 200
    k.set_guide_vocals.assert_called_once_with(0.25)


def test_the_guide_melody_is_set_in_percent(client, k):
    assert client.post("/api/guide_melody/40").status_code == 200
    k.set_guide_melody.assert_called_once_with(0.4)


@pytest.mark.parametrize(
    "url",
    ["/api/tempo/20", "/api/tempo/200", "/api/guide_vocals/101", "/api/guide_melody/101"],
)
def test_out_of_range_tempo_and_guides_are_refused(client, k, url):
    assert client.post(url).status_code == 400
    k.playback_controller.set_tempo.assert_not_called()
    k.set_guide_vocals.assert_not_called()
    k.set_guide_melody.assert_not_called()
