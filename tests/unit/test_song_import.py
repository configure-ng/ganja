"""Tests for adding many songs from a list: reading it, matching, and the host's routes."""

import html
import re
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask
from flask_babel import Babel

from ganja.lib.genius import GeniusHit
from ganja.lib.song_import import (
    SongListError,
    SongSchema,
    lyrics_choice,
    match_song,
    parse_song_list,
)
from ganja.lib.youtube_dl import SearchResult
from ganja.routes.song_import import song_import_bp
from tests.conftest import make_route_app

URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


@pytest.fixture(autouse=True)
def babel():
    app = Flask(__name__)
    Babel(app)
    with app.test_request_context():
        yield


def song(**fields) -> dict:
    return SongSchema().load({"title": "Dreams", "artist": "Fleetwood Mac", **fields})


def video(title: str, duration: str, channel: str = "") -> SearchResult:
    video_id = f"{abs(hash((title, duration))):011d}"[:11]
    return SearchResult(title, f"https://youtu.be/{video_id}", video_id, channel, duration)


def entry(lrclib_id: int, duration: float | None, title="Dreams", artist="Fleetwood Mac") -> dict:
    return {"id": lrclib_id, "trackName": title, "artistName": artist, "duration": duration}


def matched(wanted: dict, videos, entries=(), karaoke=True, hits=()):
    genius = MagicMock()
    genius.search.return_value = list(hits)
    return match_song(
        wanted,
        karaoke,
        genius,
        search_videos=lambda query: list(videos),
        find_video=lambda url: videos[0] if videos else None,
        search_lyrics=lambda query: list(entries),
    )


class TestReadingTheList:
    def test_a_line_is_a_song_or_a_url(self):
        songs = parse_song_list(f"# party\nQueen - Bohemian Rhapsody\n\n  {URL}&t=3 \n")
        assert [(s["title"], s["url"]) for s in songs] == [
            ("Queen - Bohemian Rhapsody", None),
            ("", URL),
        ]

    def test_an_eleven_letter_title_is_not_a_video_id(self):
        assert parse_song_list("Interstella")[0]["title"] == "Interstella"

    @pytest.mark.parametrize("wrap", ["%s", '{"songs": %s}', "﻿%s"])
    def test_json_mixes_plain_titles_and_objects(self, wrap):
        songs = parse_song_list(wrap % '["Dreams", {"title": "Hey", "karaoke": false}]')
        assert [(s["title"], s["karaoke"]) for s in songs] == [("Dreams", None), ("Hey", False)]

    @pytest.mark.parametrize(
        "text, said",
        [
            ("", "no songs"),
            ("[", "mistake"),
            ('{"a": 1}', "songs"),
            ('["ok", {"titel": "x"}]', "Song 2: titel"),
            ('[{"artist": "Queen"}]', "Song 1: title"),
            ('[{"url": "https://example.com/x"}]', "Song 1: url"),
            ("[3]", "Song 1"),
            ("x\n" * 501, "500"),
        ],
    )
    def test_a_mistake_is_explained(self, text, said):
        with pytest.raises(SongListError, match=said):
            parse_song_list(text)


class TestMatching:
    def test_the_video_nearest_the_usual_length_wins(self):
        found = matched(
            song(),
            [
                video("Fleetwood Mac - Dreams (Music Video)", "4:50"),
                video("Fleetwood Mac - Dreams (Audio)", "4:18"),
            ],
            [entry(1, 257.0), entry(2, 258.0), entry(3, 290.0)],
        )
        assert found.videos[0].duration == "4:18"

    def test_each_video_gets_the_lyrics_nearest_its_length(self):
        found = matched(
            song(),
            [video("Fleetwood Mac Dreams", "4:18"), video("Fleetwood Mac Dreams", "4:50")],
            [entry(1, 250.0), entry(2, 258.0), entry(3, 290.0)],
        )
        assert {v.duration: v.lyrics["lrclib_id"] for v in found.videos} == {"4:18": 2, "4:50": 3}

    @pytest.mark.parametrize("title, first", [("Dreams", "Dreams"), ("Dreams live", "Dreams Live")])
    def test_a_live_version_is_taken_only_when_asked_for(self, title, first):
        videos = [video("Dreams Live", "4:18"), video("Dreams", "4:18")]
        if first == "Dreams Live":
            videos.reverse()
        found = matched(song(title=title, artist=""), videos)
        assert found.videos[0].title == first

    @pytest.mark.parametrize("karaoke, first", [(True, "Dreams"), (False, "Dreams (Karaoke)")])
    def test_karaoke_is_made_from_the_original_and_as_is_is_a_karaoke_video(self, karaoke, first):
        videos = [video("Dreams (Karaoke)", "4:18"), video("Dreams", "4:18")]
        if not karaoke:
            videos.reverse()
        found = matched(song(), videos, [entry(1, 258.0)], karaoke=karaoke)
        assert found.videos[0].title == first
        assert (found.videos[0].lyrics is not None) == karaoke

    def test_lyrics_of_another_song_are_not_taken(self):
        found = matched(
            song(), [video("Fleetwood Mac Dreams", "4:18")], [entry(1, 258.0, "Songbird", "Eva")]
        )
        assert found.videos[0].lyrics is None

    def test_a_singer_known_there_by_another_name_is_found_by_the_title(self):
        def found_by(query: str) -> list[dict]:
            named = {"title": "それが大事", "artist": "Daijiman Brothers Band"}
            return [entry(1, 137.0, **named), entry(2, 324.0, **named)] if " " not in query else []

        found = match_song(
            song(title="それが大事", artist="大事MANブラザーズバンド"),
            True,
            MagicMock(),
            search_videos=lambda query: [video("それが大事", "5:23")],
            search_lyrics=found_by,
        )
        assert found.videos[0].lyrics["lrclib_id"] == 2

    def test_lyrics_for_a_remix_do_not_say_how_long_the_song_is(self):
        remix = "Dreams (Club Remix)"
        videos = [video(f"Fleetwood Mac - {remix}", "2:48"), video("Fleetwood Mac Dreams", "4:18")]
        entries = [entry(1, 169.0, remix), entry(2, 169.0, remix), entry(3, 258.0)]
        assert matched(song(), videos, entries).videos[0].duration == "4:18"

    @pytest.mark.parametrize("cover", ["【うたスキ動画】Dreams", "Dreams (Covered by Ana)"])
    def test_a_cover_gives_way_to_the_recording(self, cover):
        videos = [video(f"Fleetwood Mac {cover}", "4:18"), video("Fleetwood Mac Dreams", "4:19")]
        assert matched(song(), videos).videos[0].duration == "4:19"

    def test_genius_is_the_fallback_and_must_name_the_song(self):
        hits = [GeniusHit(1, "Songbird", "Eva"), GeniusHit(2, "Dreams", "Fleetwood Mac")]
        videos = [video("Fleetwood Mac Dreams", "4:18")]
        assert matched(song(), videos, hits=hits).genius["id"] == 2
        assert matched(song(), videos, [entry(1, 258.0)], hits=hits).genius is None

    def test_a_url_alone_is_looked_up_by_the_videos_title(self):
        found = matched(
            song(title="", artist="", url=URL), [video("Fleetwood Mac - Dreams", "4:18")]
        )
        assert "Dreams" in found.query and len(found.videos) == 1


@pytest.mark.parametrize(
    "fields, choice",
    [
        ({}, None),
        ({"lyrics": "captions"}, {"source": "captions"}),
        ({"lyrics": "auto", "lrclib_id": 7}, {"lrclib_id": 7}),
        ({"lrclib_id": 7}, {"source": "lrclib", "lrclib_id": 7}),
        ({"genius_id": 9}, {"genius": 9}),
        ({"genius_id": 9, "lyrics": "auto"}, {"genius": 9, "auto": True}),
    ],
)
def test_only_lyrics_picked_by_hand_shut_out_the_captions(fields, choice):
    assert lyrics_choice(song(**fields)) == choice


class TestRoutes:
    @pytest.fixture
    def k(self):
        k = MagicMock()
        k.processing_manager.available = True
        k.preferences.get_or_default.return_value = "token"
        with (
            patch("ganja.routes.song_import.get_karaoke_instance", return_value=k),
            patch("ganja.routes.song_import.get_site_name", return_value="Ganja"),
        ):
            yield k

    def client(self, admin=True):
        linked = [
            ("/api/search_lyrics", "search_api.search_lyrics"),
            ("/api/processing/genius", "processing.genius_search"),
        ]
        return make_route_app(song_import_bp, linked, admin=admin).test_client()

    def test_the_page_offers_genius_only_with_a_token(self, k):
        assert 'id="genius-query"' in self.client().get("/import").data.decode()
        k.preferences.get_or_default.return_value = ""
        assert 'id="genius-query"' not in self.client().get("/import").data.decode()

    @pytest.mark.parametrize("sample, count", [("sample-text", 3), ("sample-json", 4)])
    def test_the_samples_on_the_page_can_be_read(self, k, sample, count):
        page = self.client().get("/import").data.decode()
        shown = re.search(rf'<pre id="{sample}"[^>]*>(.*?)</pre>', page, re.DOTALL).group(1)
        assert len(parse_song_list(html.unescape(shown))) == count

    def test_guests_are_refused(self, k):
        guest = self.client(admin=False)
        assert guest.get("/import").status_code == 302
        reply = guest.post("/api/import/add", json={"songs": [{"url": URL}]})
        assert reply.status_code in (401, 403)
        k.download_manager.queue_download.assert_not_called()

    def test_a_match_says_which_videos_are_in_the_library(self, k):
        held = video("Dreams", "4:18")
        k.db.get_paths_by_youtube_ids.return_value = {held.video_id: "/songs/dreams.mp4"}
        found = matched(song(), [held, video("Dreams", "4:20")])
        with patch("ganja.routes.song_import.match_song", return_value=found):
            reply = self.client().post(
                "/api/import/match", json={"song": {"title": "Dreams"}, "karaoke": True}
            )
        assert [v["in_library"] for v in reply.get_json()["videos"]] == [True, False]

    def test_songs_are_queued_quietly_and_a_repeated_video_once(self, k):
        wanted = {"url": URL, "title": "Dreams", "karaoke": True, "lyrics": "auto", "lrclib_id": 7}
        reply = self.client().post("/api/import/add", json={"songs": [wanted, wanted]})
        assert reply.get_json() == {"added": 1}
        k.download_manager.queue_download.assert_called_once_with(
            URL, title="Dreams", karaoke=True, lyrics_choice={"lrclib_id": 7}, announce=False
        )
