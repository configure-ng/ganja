"""Tests for splash routes — score phrase helpers and endpoint."""

import re
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask
from flask_babel import Babel

from ganja.routes.splash import (
    _default_score_phrases,
    _get_active_score_phrases,
    splash_bp,
)
from tests.conftest import make_route_app


@pytest.fixture
def app():
    test_app = Flask(__name__)
    Babel(test_app)
    test_app.register_blueprint(splash_bp)
    return test_app


@pytest.fixture
def app_ctx(app):
    """Provide a Flask app context for tests that call helpers directly."""
    with app.app_context():
        yield


@pytest.fixture
def client(app):
    return app.test_client()


def _make_karaoke(low="", mid="", high=""):
    k = MagicMock()
    k.low_score_phrases = low
    k.mid_score_phrases = mid
    k.high_score_phrases = high
    return k


class TestDefaultScorePhrases:
    """Tests for _default_score_phrases()."""

    def test_returns_all_tiers(self, app_ctx):
        phrases = _default_score_phrases()
        assert set(phrases.keys()) == {"low", "mid", "high"}

    def test_each_tier_has_phrases(self, app_ctx):
        phrases = _default_score_phrases()
        for tier in ("low", "mid", "high"):
            assert len(phrases[tier]) > 0
            assert all(isinstance(p, str) for p in phrases[tier])


class TestGetActiveScorePhrases:
    """Tests for _get_active_score_phrases()."""

    def test_returns_defaults_when_no_custom_phrases(self, app_ctx):
        result = _get_active_score_phrases(_make_karaoke())
        assert result == _default_score_phrases()

    def test_returns_custom_phrases_with_pipe_separator(self, app_ctx):
        k = _make_karaoke(low="Bad|Terrible", mid="OK|Alright", high="Great|Amazing")
        result = _get_active_score_phrases(k)
        assert result["low"] == ["Bad", "Terrible"]
        assert result["mid"] == ["OK", "Alright"]
        assert result["high"] == ["Great", "Amazing"]

    def test_handles_legacy_newline_separator(self, app_ctx):
        result = _get_active_score_phrases(_make_karaoke(low="Bad\nTerrible"))
        assert result["low"] == ["Bad", "Terrible"]

    def test_falls_back_to_defaults_when_all_whitespace(self, app_ctx):
        result = _get_active_score_phrases(_make_karaoke(low="   |  |  "))
        assert result["low"] == _default_score_phrases()["low"]

    def test_mixed_custom_and_default(self, app_ctx):
        result = _get_active_score_phrases(_make_karaoke(low="Custom low", high="Custom high"))
        defaults = _default_score_phrases()
        assert result["low"] == ["Custom low"]
        assert result["mid"] == defaults["mid"]
        assert result["high"] == ["Custom high"]


class TestScorePhrasesEndpoint:
    """Tests for GET /splash/score_phrases."""

    @patch("ganja.routes.splash.get_karaoke_instance")
    def test_returns_json_with_all_tiers(self, mock_get_instance, client):
        mock_get_instance.return_value = _make_karaoke(low="Bad|Terrible")

        response = client.get("/api/splash/score_phrases")

        assert response.status_code == 200
        data = response.get_json()
        assert set(data.keys()) == {"low", "mid", "high"}
        assert data["low"] == ["Bad", "Terrible"]


class TestHidingTheUrlAndQrCode:
    """The URL and the QR code hide separately, in the corner and the screensaver."""

    @pytest.fixture
    def app(self):
        return make_route_app(
            splash_bp,
            [
                ("/logo", "images.logo"),
                ("/qrcode", "images.qrcode"),
                ("/api/lyrics", "lyrics.get_lyrics"),
                ("/api/notes", "notes.get_notes"),
            ],
        )

    def _hidden(self, client, css_class, **hidden):
        """Whether each element carrying `css_class` is rendered hidden."""
        k = MagicMock(is_raspberry_pi=False, bg_video_path=None, hide_url=False, hide_qr_code=False)
        k.configure_mock(**hidden)
        with (
            patch("ganja.routes.splash.get_karaoke_instance", return_value=k),
            patch("ganja.routes.splash.get_site_name", return_value="Ganja"),
        ):
            page = client.get("/splash").get_data(as_text=True)
        tags = re.findall(rf'<[^<]*class="{css_class}[^<]*>', page)
        return ["display: none" in tag for tag in tags]

    def test_hiding_the_url_leaves_the_qr_code(self, client):
        assert self._hidden(client, "splash-url", hide_url=True) == [True, True]
        assert self._hidden(client, "splash-qr-image", hide_url=True) == [False, False]

    def test_hiding_the_qr_code_leaves_the_url(self, client):
        assert self._hidden(client, "splash-qr-image", hide_qr_code=True) == [True, True]
        assert self._hidden(client, "splash-url", hide_qr_code=True) == [False, False]


class TestScoreEndpoint:
    """GET /api/splash/score: the real scores the score screen shows."""

    @patch("ganja.routes.splash.get_karaoke_instance")
    def test_names_each_mic_by_its_number(self, mock_get_instance, client):
        k = MagicMock()
        k.score_keeper.result.return_value = {
            "mics": [
                {"number": 1, "score": 82, "details": None},
                {"number": 2, "score": 64, "details": None},
            ],
            "combined": 73,
        }
        k.score_keeper.report.return_value = None
        k.playing_key.return_value = None
        k.recordings.offer.return_value = None
        k.play_history.best_score_to_beat.return_value = {"score": 70, "performer": "Alice"}
        mock_get_instance.return_value = k

        response = client.get("/api/splash/score?playback_id=PB1")

        k.score_keeper.result.assert_called_once_with("PB1")
        assert response.get_json() == {
            "mics": [
                {"name": "Mic 1", "score": 82, "part": None, "qualities": [], "facts": []},
                {"name": "Mic 2", "score": 64, "part": None, "qualities": [], "facts": []},
            ],
            "combined": 73,
            "record": "New high score for this song!",
            "can_save": False,
            "song": None,
        }

    @patch("ganja.routes.splash.get_karaoke_instance")
    def test_a_song_with_a_chart_comes_with_how_each_part_was_sung(self, mock_get_instance, client):
        details = {"pitch": 90, "stability": 80, "long_notes": 70, "vibrato": 65}
        details |= {"expression": 50, "vibratos": 4, "scoops": 3, "low": 48, "high": 69}
        sung = {"number": 1, "sections": [90], "hits": [90], "line": [[1.0, 60.0]], "lean": 0.0}
        k = mock_get_instance.return_value
        k.score_keeper.result.return_value = {
            "mics": [{"number": 1, "score": 88, "details": details}],
            "combined": None,
        }
        k.score_keeper.report.return_value = {
            "sections": [[1.0, 2.0]],
            "notes": [[1.0, 1.0, 60]],
            "mics": [sung],
        }
        k.playing_key.return_value = {"low": 48, "high": 69, "better": -2}
        k.play_history.best_score_to_beat.return_value = None
        k.play_history.current_play_id = 7

        result = client.get("/api/splash/score?playback_id=PB1").get_json()

        k.recordings.finish.assert_called_once_with(7)
        assert result["can_save"] is True
        assert result["song"] == {"sections": [[1.0, 2.0]], "notes": [[1.0, 1.0, 60]]}
        (mic,) = result["mics"]
        assert (mic["sections"], mic["hits"], mic["line"]) == ([90], [90], [[1.0, 60.0]])
        assert "The song: C3 - A4" in mic["facts"]
        assert mic["advice"][-1] == "Next time try the key at -2: it suits your range."

    @patch("ganja.routes.splash.get_karaoke_instance")
    def test_null_when_there_is_nothing_to_score(self, mock_get_instance, client):
        mock_get_instance.return_value.score_keeper.result.return_value = None

        response = client.get("/api/splash/score?playback_id=PB1")

        assert response.status_code == 200 and response.get_json() is None
