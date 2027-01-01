"""The YouTube search page. What it calls lives in `search_api`."""

from __future__ import annotations

import logging
import subprocess

import flask_babel
from flask import flash, render_template, request
from flask_smorest import Blueprint

from ganja.lib.auth import public
from ganja.lib.current_app import get_karaoke_instance, get_site_name
from ganja.lib.lyrics import duration_seconds
from ganja.lib.metadata_parser import regex_tidy
from ganja.lib.youtube_dl import get_search_results

_ = flask_babel.gettext

search_bp = Blueprint("search", __name__)


@search_bp.route("/search", methods=["GET"])
@public
def search():
    """YouTube search page."""
    k = get_karaoke_instance()
    site_name = get_site_name()
    search_string = request.args.get("search_string")
    if search_string:
        query = search_string
        if request.args.get("non_karaoke") != "true":
            # Quoting makes the term a hard requirement, not a ranking hint:
            # 91% karaoke results against 82% unquoted, over 60 tail results.
            query = f'{search_string} "karaoke"'
        try:
            search_results = get_search_results(query)
        except subprocess.SubprocessError as e:
            logging.error(f"YouTube search failed: {e}")
            search_results = None
            # MSG: Message shown when YouTube could not be searched, as with no internet.
            flash(
                _("YouTube could not be searched. Check the connection and try again."), "is-danger"
            )
    else:
        search_string = None
        search_results = None
    # A result already on this machine gets a queue action instead of a pointless
    # second download. One indexed query for the page, not one per result.
    library_matches = (
        k.db.get_paths_by_youtube_ids([r.video_id for r in search_results])
        if search_results
        else {}
    )
    return render_template(
        "search.html",
        site_title=site_name,
        # MSG: Title of the page used to get new songs into the library.
        title=_("Add New"),
        search_results=search_results,
        search_string=search_string,
        library_matches=library_matches,
        # What the lyrics search starts from: the video title less its noise.
        song_name=regex_tidy,
        duration_seconds=duration_seconds,
        # Downloads are offered made karaoke only with the AI add-on.
        karaoke_available=k.processing_manager.available,
    )
