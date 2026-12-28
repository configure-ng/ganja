"""Unit tests for batch_song_renamer route-level logic."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from ganja.karaoke import SongInUseError
from ganja.lib.metadata_parser import sanitize_filename
from ganja.lib.song_manager import SongManager
from ganja.routes.batch_song_renamer import _names_match, batch_song_renamer_bp
from tests.conftest import make_route_app


@pytest.fixture
def app():
    return make_route_app(batch_song_renamer_bp, [("/browse", "files.browse")])


@pytest.fixture
def client(app):
    return app.test_client()


def _renamed(path, name):
    return str(Path(path).parent / (sanitize_filename(name) + Path(path).suffix))


def _karaoke_for_rename(in_use=()):
    """A karaoke stand-in answering only what the rename route asks it."""
    k = MagicMock()
    k.is_song_in_use.side_effect = lambda path: path in in_use
    # Explicitly false: the queue is what the route used to ask, and it does
    # not hold the song being played. Only is_song_in_use may refuse here.
    k.queue_manager.is_song_in_queue.return_value = False
    k.song_manager.rename_target.side_effect = _renamed
    k.rename_song.side_effect = _renamed
    return k


def _accept(client, k, old_name, new_name):
    """POST the accept button's form, as the page's jQuery does."""
    with patch("ganja.routes.batch_song_renamer.get_karaoke_instance", return_value=k):
        response = client.post(
            "/api/batch-song-renamer/rename-song",
            data={"old_name": old_name, "new_name": new_name},
        )
    return response.get_json()


class TestNamesMatch:
    """Tests for the _names_match comparison function."""

    def test_identical_names_match(self):
        assert _names_match("Artist - Song", "Artist - Song") is True

    def test_case_insensitive(self):
        assert _names_match("artist - song", "Artist - Song") is True

    def test_dash_variants_match(self):
        assert _names_match("Artist \u2013 Song", "Artist - Song") is True

    def test_whitespace_normalized(self):
        assert _names_match("Artist  -  Song", "Artist - Song") is True

    def test_accent_insensitive(self):
        assert _names_match("C\u00e9line Dion - Song", "Celine Dion - Song") is True

    def test_none_correct_name(self):
        assert _names_match("Artist - Song", None) is False

    def test_different_names(self):
        assert _names_match("Artist - Song A", "Artist - Song B") is False

    def test_names_in_other_scripts_are_told_apart(self):
        assert _names_match("夜に駆ける - YOASOBI", "アイドル - YOASOBI") is False
        assert _names_match("夜に駆ける", None) is False
        assert _names_match("アイドル", "アイドル") is True

    def test_empty_strings(self):
        assert _names_match("", "") is True


class TestAcceptingASuggestion:
    """The accept button renames through the same path as the edit page."""

    def test_the_youtube_id_survives(self, client, tmp_path):
        """Dropping it costs re-download dedup and play-history identity, unrecoverably."""
        song = str(tmp_path / "Whatever (Official Video)---dQw4w9WgXcQ.mp4")
        k = _karaoke_for_rename()

        body = _accept(client, k, song, "Rick Astley - Never Gonna Give You Up")

        assert body["success"] is True
        k.rename_song.assert_called_once_with(
            song, "Rick Astley - Never Gonna Give You Up---dQw4w9WgXcQ"
        )

    def test_the_song_stays_in_its_subfolder(self, client, tmp_path):
        """It used to be rebuilt under download_path, so the reply named a path that was not there."""
        folder = tmp_path / "Pop"
        folder.mkdir()
        song = str(folder / "Old---dQw4w9WgXcQ.mp4")
        k = _karaoke_for_rename()

        body = _accept(client, k, song, "New Name")

        assert Path(body["new_file_name"]).parent == folder

    def test_a_playing_song_is_refused(self, client, tmp_path):
        """is_song_in_queue misses it: the queue no longer holds the song being played."""
        song = str(tmp_path / "Old---dQw4w9WgXcQ.mp4")
        k = _karaoke_for_rename(in_use=(song,))

        body = _accept(client, k, song, "New Name")

        assert body["success"] is False
        k.rename_song.assert_not_called()

    def test_a_name_collision_is_refused(self, client, tmp_path):
        song = str(tmp_path / "Old---dQw4w9WgXcQ.mp4")
        Path(song).write_text("fake")
        (tmp_path / "Taken---dQw4w9WgXcQ.mp4").write_text("fake")
        k = _karaoke_for_rename()

        body = _accept(client, k, song, "Taken")

        assert body["success"] is False
        assert "already exists" in body["message"]
        k.rename_song.assert_not_called()

    def test_a_song_that_starts_playing_mid_rename_is_reported(self, client, tmp_path):
        song = str(tmp_path / "Old---dQw4w9WgXcQ.mp4")
        k = _karaoke_for_rename()
        k.rename_song.side_effect = SongInUseError(song)

        body = _accept(client, k, song, "New Name")

        assert body["success"] is False

    def test_a_filesystem_failure_is_reported_not_raised(self, client, tmp_path):
        """A restricted charset mount raises on a non-ASCII name; it used to 500."""
        song = str(tmp_path / "Old---dQw4w9WgXcQ.mp4")
        k = _karaoke_for_rename()
        k.rename_song.side_effect = OSError("Invalid argument")

        body = _accept(client, k, song, "Céline Dion - Pour que tu m'aimes encore")

        assert body["success"] is False
        assert "Invalid argument" in body["message"]


class TestNameOrderPreference:
    """The renamer's suggestions follow the admin's chosen join order."""

    @pytest.mark.parametrize(
        ("preference", "artist_first"),
        [("artist_title", True), ("title_artist", False)],
    )
    def test_the_preference_reaches_the_suggestion(self, client, preference, artist_first):
        k = MagicMock()
        k.song_manager.songs = ["/songs/Song - Artist.mp4"]
        k.song_manager.filename_from_path.return_value = "Song - Artist"
        k.preferences.get_or_default.return_value = preference

        with (
            patch("ganja.routes.batch_song_renamer.get_karaoke_instance", return_value=k),
            patch(
                "ganja.routes.batch_song_renamer.get_song_correct_name",
                return_value="Artist - Song",
            ) as mock_correct,
        ):
            response = client.get("/api/batch-song-renamer/get-songs-to-rename")

        assert response.status_code == 200
        assert mock_correct.call_args.kwargs["artist_first"] is artist_first

    def test_a_noisy_filename_is_listed_for_rename(self, client):
        """The comparison sees the filename, not the tidied display name."""
        path = "/songs/ABBA - Waterloo - Karaoke Version from Zoom Karaoke---dQw4w9WgXcQ.mp4"
        k = MagicMock()
        k.song_manager.songs = [path]
        k.song_manager.filename_from_path.side_effect = SongManager.filename_from_path
        k.preferences.get_or_default.return_value = "artist_title"

        with (
            patch("ganja.routes.batch_song_renamer.get_karaoke_instance", return_value=k),
            patch("ganja.lib.metadata_parser._deezer_track_search", return_value=[]),
        ):
            html = client.get("/api/batch-song-renamer/get-songs-to-rename").get_json()["html"]

        assert "ABBA - Waterloo - Karaoke Version from Zoom Karaoke" in html
        assert 'value="ABBA - Waterloo"' in html


class TestLoadingMoreSongs:
    """The page adds later pages to the first page's table."""

    def _get(self, client, count: int, **query):
        k = MagicMock()
        k.song_manager.songs = [f"/songs/Song {n}.mp4" for n in range(count)]
        k.song_manager.filename_from_path.side_effect = SongManager.filename_from_path
        with (
            patch("ganja.routes.batch_song_renamer.get_karaoke_instance", return_value=k),
            patch("ganja.lib.metadata_parser._deezer_track_search", return_value=[]),
        ):
            return client.get(
                "/api/batch-song-renamer/get-songs-to-rename", query_string=query
            ).get_json()

    def test_later_pages_are_only_rows(self, client):
        first = self._get(client, 12)
        assert first["more"] is True
        assert "load-more-songs" in first["html"]

        second = self._get(client, 12, page=first["page"], song_index=first["song_index"])
        assert second["more"] is False
        assert second["html"].count("<tr>") == 2
        assert "load-more-songs" not in second["html"]
        assert "loading" not in second["html"]
