"""Tests for exporting songs and taking in ones someone else exported."""

import io
import os
import zipfile
from unittest.mock import MagicMock, patch

import pytest

from ganja.lib.events import EventSystem
from ganja.lib.song_manager import SongManager
from ganja.lib.song_sharing import SharedFileError, take_in, zip_files
from ganja.routes.sharing import sharing_bp
from tests.conftest import make_route_app

VIDEO = "Queen - Bohemian Rhapsody---dQw4w9WgXcQ.mp4"


@pytest.fixture
def library(tmp_path):
    folder = tmp_path / "library"
    folder.mkdir()
    return folder


@pytest.fixture
def upload(tmp_path):
    """Writes an uploaded file; given a dict, a ZIP of those files."""

    def write(content) -> str:
        path = tmp_path / "upload.part"
        if isinstance(content, dict):
            with zipfile.ZipFile(path, "w") as archive:
                for name, data in content.items():
                    archive.writestr(name, data)
        else:
            path.write_bytes(content)
        return str(path)

    return write


def files_in(folder) -> dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()
    }


def taken(path, name, library, videos=()):
    results = list(take_in(path, name, str(library), set(videos)))
    added = [os.path.relpath(p, library) for r in results for p in r.added]
    return added, [name for r in results for name in r.skipped]


class TestZipping:
    def test_what_is_sent_is_a_whole_zip(self, tmp_path):
        (tmp_path / "a.mp4").write_bytes(b"x" * 600_000)
        (tmp_path / "b.mp4").write_bytes(b"b")
        files = [
            (str(tmp_path / "a.mp4"), "歌/a.mp4"),
            (str(tmp_path / "gone.mp4"), "gone.mp4"),
            (str(tmp_path / "b.mp4"), "b.mp4"),
        ]
        pieces = list(zip_files(files))
        assert len(pieces) > 3
        with zipfile.ZipFile(io.BytesIO(b"".join(pieces))) as archive:
            assert archive.testzip() is None
            assert archive.namelist() == ["歌/a.mp4", "b.mp4"]
            assert archive.read("歌/a.mp4") == b"x" * 600_000


class TestTakingIn:
    def test_a_song_is_moved_in_under_its_name(self, upload, library):
        assert taken(upload(b"song"), VIDEO, library) == ([VIDEO], [])
        assert files_in(library) == {VIDEO: b"song"}

    def test_a_zip_keeps_its_folders_and_the_files_beside_a_song(self, upload, library):
        path = upload(
            {
                "Rock/a.mp4": b"a",
                "Rock/a.ass": b"subtitles",
                "b.mp4": b"b",
                "__MACOSX/._b.mp4": b"junk",
                "readme.txt": b"hello",
            }
        )
        added, _ = taken(path, "songs.zip", library)
        assert sorted(added) == [os.path.join("Rock", "a.mp4"), "b.mp4"]
        assert files_in(library) == {
            "Rock/a.mp4": b"a",
            "Rock/a.ass": b"subtitles",
            "b.mp4": b"b",
        }

    def test_an_mp3_with_its_cdg_stays_the_zip_it_plays_from(self, upload, library):
        added, _ = taken(upload({"a.mp3": b"a", "a.cdg": b"g"}), "a.zip", library)
        assert added == ["a.zip"]

    def test_nothing_in_the_library_is_written_over(self, upload, library):
        (library / "a.mp4").write_bytes(b"mine")
        path = upload({"a.mp4": b"theirs", "New name---dQw4w9WgXcQ.mp4": b"x", "c.mp4": b"c"})
        added, skipped = taken(path, "songs.zip", library, videos=["dQw4w9WgXcQ"])
        assert (added, skipped) == (["c.mp4"], ["a.mp4", "New name---dQw4w9WgXcQ.mp4"])
        assert files_in(library) == {"a.mp4": b"mine", "c.mp4": b"c"}
        assert taken(upload(b"theirs"), "a.mp4", library) == ([], ["a.mp4"])

    def test_no_name_leads_out_of_the_library(self, upload, library, tmp_path):
        path = upload({"../out.mp4": b"x", "/top.mp4": b"y", "...Baby.mp4": b"z"})
        taken(path, "songs.zip", library)
        assert files_in(library) == {"top.mp4": b"y", "...Baby.mp4": b"z"}
        assert not (tmp_path / "out.mp4").exists()
        taken(upload(b"x"), "../out.mp4", library)
        assert not (tmp_path / "out.mp4").exists()

    @pytest.mark.parametrize(
        "content, name",
        [
            (b"not a zip", "songs.zip"),
            ({"readme.txt": b"x"}, "songs.zip"),
            (b"x", "notes.txt"),
            (b"x", "alone.mp3"),
        ],
    )
    def test_a_file_without_songs_is_refused(self, upload, library, content, name):
        with pytest.raises(SharedFileError):
            taken(upload(content), name, library)
        assert files_in(library) == {}

    def test_songs_before_a_damaged_one_are_kept(self, upload, library):
        path = upload({"a.mp4": b"good song", "b.mp4": b"bad song"})
        with open(path, "r+b") as f:
            data = f.read()
            f.seek(data.index(b"bad song"))
            f.write(b"BAD")
        with pytest.raises(SharedFileError):
            taken(path, "songs.zip", library)
        assert files_in(library) == {"a.mp4": b"good song"}


class TestRoutes:
    @pytest.fixture
    def k(self, library):
        k = MagicMock()
        k.song_manager = SongManager(str(library), db=MagicMock(), events=EventSystem())
        k.karaoke_files.is_unfinished.return_value = False
        return k

    @pytest.fixture(params=[True])
    def client(self, k, request):
        app = make_route_app(sharing_bp, [], admin=request.param)
        with (
            patch("ganja.routes.sharing.get_karaoke_instance", return_value=k),
            patch("ganja.routes.sharing.get_site_name", return_value="Ganja"),
        ):
            yield app.test_client()

    @staticmethod
    def _put(k, library, name, data=b"song"):
        path = library / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        if path.suffix != ".ass":
            k.song_manager.songs.add(str(path))
        return str(path)

    def test_a_song_is_sent_as_its_file(self, client, k, library):
        song = self._put(k, library, VIDEO)
        response = client.get("/share/song", query_string={"song": song})
        assert response.data == b"song"
        assert VIDEO in response.headers["Content-Disposition"]

    def test_a_song_of_several_files_is_sent_as_a_zip(self, client, k, library):
        song = self._put(k, library, "a.mp4")
        self._put(k, library, "a.ass")
        response = client.get("/share/song", query_string={"song": song})
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            assert archive.namelist() == ["a.mp4", "a.ass"]

    def test_only_songs_can_be_exported(self, client, library):
        (library / "private.txt").write_text("x")
        query = {"song": str(library / "private.txt")}
        assert client.get("/share/song", query_string=query).status_code == 404

    def test_a_song_still_being_processed_is_not_exported(self, client, k, library):
        song = self._put(k, library, "a.mp4")
        k.karaoke_files.is_unfinished.return_value = True
        assert client.get("/share/song", query_string={"song": song}).status_code == 302
        assert b"still being processed: 1" in client.get("/share").data

    def test_an_exported_library_can_be_added_to_another(self, client, k, library, tmp_path):
        self._put(k, library, VIDEO, b"queen")
        self._put(k, library, "Pop/b.mp4", b"b")
        exported = client.get("/share/library").data
        other = tmp_path / "other"
        other.mkdir()
        k.song_manager = SongManager(str(other), db=MagicMock(), events=EventSystem())
        reply = client.post("/api/share/add?name=songs.zip", data=exported).get_json()
        assert reply == {"added": 2, "skipped": [], "error": None}
        assert files_in(other) == {VIDEO: b"queen", "Pop/b.mp4": b"b"}
        (songs,) = k.add_shared_songs.call_args.args
        assert sorted(songs) == sorted(str(other / name) for name in (VIDEO, "Pop/b.mp4"))

    def test_a_refused_file_leaves_nothing_behind(self, client, k, library):
        response = client.post("/api/share/add?name=notes.txt", data=b"x")
        assert response.status_code == 400
        assert response.get_json()["error"] == "it is not a song"
        assert list(library.iterdir()) == []
        k.add_shared_songs.assert_not_called()

    @pytest.mark.parametrize("client", [False], indirect=True)
    def test_guests_can_neither_export_nor_add(self, client, library):
        assert client.get("/share/library").status_code == 302
        assert client.post("/api/share/add?name=a.mp4", data=b"x").status_code == 403
        assert list(library.iterdir()) == []
