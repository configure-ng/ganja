"""Sharing songs with someone else: exporting them, and adding ones they exported.

For the host, as everything here is by not being marked public: guests can
neither take the library home nor fill the disk.
"""

import datetime
import logging
import os
import tempfile
from collections.abc import Iterator

import flask_babel
from flask import (
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_smorest import Blueprint
from marshmallow import Schema, fields

from ganja.karaoke import Karaoke
from ganja.lib.current_app import get_karaoke_instance, get_site_name
from ganja.lib.library_scanner import extract_youtube_id
from ganja.lib.lyrics import in_thread
from ganja.lib.song_sharing import (
    PART,
    UPLOAD_EXTENSIONS,
    SharedFileError,
    TakenIn,
    take_in,
    zip_files,
)

_ = flask_babel.gettext

sharing_bp = Blueprint("sharing", __name__)

_UPLOAD_CHUNK = 1024 * 1024


class SongQuery(Schema):
    song = fields.String(required=True, metadata={"description": "Path to the song file"})


class UploadQuery(Schema):
    name = fields.String(required=True, metadata={"description": "What the file is called"})


def _zip_response(files, name: str) -> Response:
    response = Response(zip_files(files), mimetype="application/zip")
    response.headers.set("Content-Disposition", "attachment", filename=name)
    return response


def _size(song_path: str) -> int:
    """A song's size; 0 for one deleted since the library was read."""
    try:
        return os.path.getsize(song_path)
    except OSError:
        return 0


@sharing_bp.route("/share")
def share():
    """The page for exporting the library and adding exported songs."""
    k = get_karaoke_instance()
    songs = list(k.song_manager.songs)
    return render_template(
        "share.html",
        site_title=get_site_name(),
        # MSG: Title of the page for exporting songs and adding songs someone else exported.
        title=_("Share songs"),
        song_count=len(songs),
        size=sum(map(_size, songs)),
        unfinished=sum(map(k.karaoke_files.is_unfinished, songs)),
        accept=",".join(sorted(UPLOAD_EXTENSIONS)),
    )


@sharing_bp.route("/share/song")
@sharing_bp.arguments(SongQuery, location="query")
def export_song(query):
    """Download one song."""
    k = get_karaoke_instance()
    song = query["song"]
    if song not in k.song_manager.songs or not os.path.isfile(song):
        abort(404)
    if k.karaoke_files.is_unfinished(song):
        # MSG: Message shown after trying to export a song which is still being made karaoke.
        flash(_("This song is still being processed. Export it when it is done."), "is-warning")
        return redirect(request.referrer or url_for("files.browse"))
    files = [song, *k.song_manager.companion_files(song)]
    if len(files) == 1:
        return send_file(os.path.abspath(song), as_attachment=True)
    name = os.path.splitext(os.path.basename(song))[0] + ".zip"
    return _zip_response([(path, os.path.basename(path)) for path in files], name)


def _library_files(k: Karaoke, songs: list[str]) -> Iterator[tuple[str, str]]:
    for song in songs:
        for path in (song, *k.song_manager.companion_files(song)):
            yield path, os.path.relpath(path, k.song_manager.download_path).replace(os.sep, "/")


@sharing_bp.route("/share/library")
def export_library():
    """Download every song as one ZIP, made as it is sent."""
    k = get_karaoke_instance()
    name = f"Ganja songs {datetime.date.today().isoformat()}.zip"
    return _zip_response(_library_files(k, list(k.song_manager.songs)), name)


@sharing_bp.route("/api/share/add", methods=["POST"])
@sharing_bp.arguments(UploadQuery, location="query")
def add(query):
    """Add an exported song, or a ZIP of them, sent as the request's body."""
    k = get_karaoke_instance()
    library = k.song_manager.download_path
    taken, error = TakenIn(), None
    # In the song folder, so that a song only has to be renamed into place.
    handle, upload = tempfile.mkstemp(suffix=PART, dir=library)
    try:
        with open(handle, "wb") as f:
            while chunk := request.stream.read(_UPLOAD_CHUNK):
                f.write(chunk)
        # mkstemp's files are for their owner alone; a song is as any other file.
        os.chmod(upload, 0o644)
        videos = {v for v in map(extract_youtube_id, k.song_manager.songs) if v}
        songs = take_in(upload, query["name"], library, videos)
        while (song := in_thread(next, songs, None)) is not None:
            taken.added += song.added
            taken.skipped += song.skipped
    except SharedFileError as e:
        error = str(e)
    except OSError as e:
        logging.error(f"Import: could not save {query['name']}: {e}")
        error = e.strerror or str(e)
    finally:
        if os.path.exists(upload):
            os.remove(upload)
    if taken.added:
        k.add_shared_songs(taken.added)
    reply = {"added": len(taken.added), "skipped": taken.skipped, "error": error}
    return jsonify(reply), 400 if error else 200
