"""Adding many songs at once from a list, for the host.

The page sends the list to be read, asks for a match song by song so it can show
them as they come, and sends back those to download with what was changed by hand.
"""

import logging
import subprocess
from dataclasses import asdict

import flask_babel
from flask import jsonify, render_template
from flask_smorest import Blueprint
from marshmallow import Schema, fields, validate

from pikaraoke.lib.current_app import get_karaoke_instance, get_site_name
from pikaraoke.lib.song_import import (
    MAX_SONGS,
    SongListError,
    SongSchema,
    lyrics_choice,
    match_song,
    parse_song_list,
)

_ = flask_babel.gettext

song_import_bp = Blueprint("song_import", __name__)


class ListBody(Schema):
    text = fields.String(required=True)


class MatchBody(Schema):
    song = fields.Nested(SongSchema, required=True)
    karaoke = fields.Boolean(required=True)


class AddBody(Schema):
    songs = fields.List(
        fields.Nested(SongSchema), required=True, validate=validate.Length(min=1, max=MAX_SONGS)
    )


@song_import_bp.route("/import")
def song_import():
    """The page for adding a list of songs. Admin-only by omission, as Settings is."""
    k = get_karaoke_instance()
    return render_template(
        "import.html",
        site_title=get_site_name(),
        # MSG: Title of the page which adds many songs at once from a list.
        title=_("Add many songs"),
        karaoke_available=k.processing_manager.available,
        genius_available=bool(k.preferences.get_or_default("genius_token")),
    )


@song_import_bp.route("/api/import/read", methods=["POST"])
@song_import_bp.arguments(ListBody, location="json")
def read_list(body):
    """The songs in a list, or what is wrong with it."""
    try:
        return jsonify({"songs": parse_song_list(body["text"])})
    except SongListError as e:
        return jsonify({"error": str(e)}), 400


@song_import_bp.route("/api/import/match", methods=["POST"])
@song_import_bp.arguments(MatchBody, location="json")
def match(body):
    """The videos and lyrics found for one song of the list."""
    k = get_karaoke_instance()
    karaoke = body["karaoke"] and k.processing_manager.available
    try:
        found = match_song(body["song"], karaoke, k.genius_client())
    except (subprocess.SubprocessError, OSError) as e:
        logging.warning(f"Import: YouTube search failed: {e}")
        return jsonify({"error": "search failed"}), 502
    in_library = k.db.get_paths_by_youtube_ids([v.video_id for v in found.videos])
    reply = asdict(found)
    for video in reply["videos"]:
        video["in_library"] = video["video_id"] in in_library
    return jsonify(reply)


@song_import_bp.route("/api/import/add", methods=["POST"])
@song_import_bp.arguments(AddBody, location="json")
def add(body):
    """Queue the songs for download, a video listed twice once."""
    k = get_karaoke_instance()
    songs = {song["url"]: song for song in body["songs"] if song["url"]}
    for url, song in songs.items():
        k.download_manager.queue_download(
            url,
            title=song["title"] or None,
            karaoke=bool(song["karaoke"]) and k.processing_manager.available,
            lyrics_choice=lyrics_choice(song),
            announce=False,
        )
    return jsonify({"added": len(songs)})
