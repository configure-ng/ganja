import logging
import os
import re
import unicodedata

import flask_babel
from flask import Response, jsonify, render_template, render_template_string, request
from flask_paginate import Pagination
from flask_smorest import Blueprint
from marshmallow import Schema, fields

from ganja.karaoke import SongInUseError
from ganja.lib.current_app import get_karaoke_instance, get_site_name
from ganja.lib.metadata_parser import get_song_correct_name, youtube_id_suffix
from ganja.lib.song_manager import rename_collides

_ = flask_babel.gettext

batch_song_renamer_bp = Blueprint("batch_song_renamer", __name__)


class GetSongsToRenameQuery(Schema):
    song_index = fields.Integer(load_default=0, metadata={"description": "Starting song index"})
    page = fields.Integer(load_default=0, metadata={"description": "Current page number"})


class RenameSongForm(Schema):
    new_name = fields.String(required=True, metadata={"description": "New name for the song file"})
    old_name = fields.String(
        required=True, metadata={"description": "Full path of the song file to rename"}
    )


RESULTS_PER_PAGE = 10

loading_line = """
<div id="loading" class="loading-line" style="display:none">
	{# MSG: Message displaying that the songs are currently being loaded #}
	<p>{% trans %}Loading songs...{% endtrans %}</p>
</div>
"""

table_lines_template = """

{% for song in songs %}
<tr>
    <td class="col-num">{{ loop.index + skip }}</td>
    <td class="col-old-name old-name">{{ song.name }}</td>
    <td class="col-new-name"><input class="input new-name
        {% if song.correct_name and song.is_equal %}
            is-success
        {% elif song.correct_name and not song.is_equal %}
            is-warning
        {% else %}
            is-danger
        {% endif %}" type="text" value="{{ song.correct_name or 'N/A' }}" data-new-name="{{ song.correct_name or 'N/A' }}" data-old-name="{{ song.name }}" /></td>
    <td class="col-btn">
        <a class="accept-change button is-icon"
            href="#" data-old-name="{{ song.file }}"
            title="{% trans %}Accept suggested name{% endtrans %}"
            {{ 'disabled' if song.is_equal or song.correct_name == none else '' }}>
            <span class="icon"><i class="ph ph-check"></i></span>
        </a>
    </td>
</tr>
{% endfor %}

"""

all_songs_template = (
    """
{{ pagination.links }} {{ pagination.info }}
"""
    + loading_line
    + """
<div class="card table-card">
<table id="results-table" class="table">
<tbody>
{{ table_lines|safe }}
</tbody>
</table>
</div>
{{ pagination.links }}
"""
)

songs_to_rename_template = (
    """
<div class="card table-card">
<table id="results-table" class="table">
<tbody>
{{ table_lines|safe }}
</tbody>
</table>
</div>
"""
    + loading_line
    + """
<button id="load-more-songs" class="button is-wide" data-page="{{ page }}" data-last-song-index="{{ song_index }}" {{ '' if more else 'hidden' }}>{# MSG: Label of the button to load more songs #} {% trans %}Load more songs{% endtrans %}</button>
"""
)


def _normalize_name_for_comparison(name: str) -> str:
    """Normalize for comparison: unify dashes, whitespace, case, and diacritics."""
    if not name:
        return ""
    name = re.sub(r"[-\u2013\u2014\u2212]", "-", name)
    name = re.sub(r"\s+", " ", name.strip())
    # Only the accents go: dropping every letter outside ASCII makes all Japanese names alike.
    return re.sub(r"[\u0300-\u036f]", "", unicodedata.normalize("NFD", name)).lower()


def _names_match(name: str, correct_name: str | None) -> bool:
    """Check if a song name and its corrected version are effectively identical."""
    normalized_name = _normalize_name_for_comparison(name)
    normalized_correct = _normalize_name_for_comparison(correct_name or "")
    return normalized_name == normalized_correct


def _error(message: str) -> Response:
    return jsonify({"success": False, "message": message, "categoryClass": "is-danger"})


@batch_song_renamer_bp.route("/batch-song-renamer", methods=["GET"])
def browse():
    """Batch song renamer page."""
    site_name = get_site_name()
    show_all_songs = request.args.get("show_all_songs") == "true"

    try:
        page = max(int(request.args.get("page", 1)), 1)
    except ValueError:
        page = 1

    # MSG: Title of the button to accept the suggested name
    _("Accept suggested name")

    return render_template(
        "batch-song-renamer.html",
        page=page,
        show_all_songs=show_all_songs,
        site_title=site_name,
        # MSG: Title of the files page.
        title=_("Batch Song Renamer"),
    )


@batch_song_renamer_bp.route("/api/batch-song-renamer/get-all-songs/<int:page>", methods=["GET"])
def get_all_songs(page):
    """Get all songs with suggested renames."""
    page = max(page, 1)
    start_index = (page - 1) * RESULTS_PER_PAGE

    k = get_karaoke_instance()
    available_songs = k.song_manager.songs
    artist_first = k.preferences.get_or_default("suggestion_name_order") == "artist_title"

    pagination = Pagination(
        css_framework="bulma",
        page=page,
        total=len(available_songs),
        record_name="songs",
        per_page=RESULTS_PER_PAGE,
        href="batch-song-renamer?show_all_songs=true&page={0}",
    )

    songs = []
    for song in available_songs[start_index : start_index + RESULTS_PER_PAGE]:
        song_name = k.song_manager.filename_from_path(song, tidy=False)
        correct_name = get_song_correct_name(
            song_name, raw_filename=song, artist_first=artist_first
        )
        is_equal = _names_match(song_name, correct_name)
        songs.append(
            {"file": song, "name": song_name, "correct_name": correct_name, "is_equal": is_equal}
        )

    table_lines_html = render_template_string(table_lines_template, songs=songs, skip=start_index)
    html = render_template_string(
        all_songs_template, pagination=pagination, table_lines=table_lines_html
    )

    return jsonify({"html": html})


@batch_song_renamer_bp.route("/api/batch-song-renamer/get-songs-to-rename", methods=["GET"])
@batch_song_renamer_bp.arguments(GetSongsToRenameQuery, location="query")
def get_songs_to_rename(query):
    """Get songs that have rename suggestions different from their current name.

    The first page is the whole table, and later ones are rows to add to it.
    """
    song_index = query["song_index"]
    page = query["page"]

    k = get_karaoke_instance()
    available_songs = k.song_manager.songs
    artist_first = k.preferences.get_or_default("suggestion_name_order") == "artist_title"

    songs = []
    display_offset = page * RESULTS_PER_PAGE

    while len(songs) < RESULTS_PER_PAGE and song_index < len(available_songs):
        song = available_songs[song_index]
        song_name = k.song_manager.filename_from_path(song, tidy=False)
        correct_name = get_song_correct_name(
            song_name, raw_filename=song, artist_first=artist_first
        )
        song_index += 1

        if _names_match(song_name, correct_name):
            continue

        songs.append(
            {"file": song, "name": song_name, "correct_name": correct_name, "is_equal": False}
        )

    more = song_index < len(available_songs)
    html = render_template_string(table_lines_template, songs=songs, skip=display_offset)
    if page == 0:
        html = render_template_string(
            songs_to_rename_template,
            table_lines=html,
            page=page + 1,
            song_index=song_index,
            more=more,
        )

    return jsonify({"html": html, "page": page + 1, "song_index": song_index, "more": more})


@batch_song_renamer_bp.route("/api/batch-song-renamer/rename-song", methods=["POST"])
@batch_song_renamer_bp.arguments(RenameSongForm, location="form")
def rename_song(form):
    """Rename a song file."""
    k = get_karaoke_instance()
    old_name = form["old_name"]
    # The proposal is a display name. The YouTube id lives only in the
    # filename, and nothing can recover it once a rename drops it.
    new_name = form["new_name"].strip() + youtube_id_suffix(old_name)

    if k.is_song_in_use(old_name):
        # MSG: Message shown after trying to edit a song that is queued or playing.
        return _error(
            _("Error: Can't edit this song because it is queued or playing: %s") % old_name
        )

    target = k.song_manager.rename_target(old_name, new_name)
    if rename_collides(old_name, target):
        # MSG: Message shown after trying to rename a file to a name that already exists.
        return _error(
            _("Error renaming file: '%s' to '%s', Filename already exists")
            % (old_name, os.path.basename(target))
        )

    try:
        new_path = k.rename_song(old_name, new_name)
    except SongInUseError:
        # MSG: Message shown when the song being renamed started playing mid-edit.
        return _error(
            _("This song started playing while you were editing it. Rename it when it finishes.")
        )
    except OSError as e:
        logging.error(f"Error renaming file: {e}")
        # MSG: Message shown after a rename failed. Followed by the system error.
        return _error(_("Error renaming file: %s") % e)

    return jsonify({"success": True, "new_file_name": new_path})
