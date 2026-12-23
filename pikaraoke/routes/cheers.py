"""Cheers: anyone in the room sends applause and the like to the TV while a song plays."""

import time

from flask import jsonify
from flask_smorest import Blueprint

from pikaraoke.lib.auth import public
from pikaraoke.lib.current_app import broadcast_event, get_karaoke_instance

cheers_bp = Blueprint("cheers", __name__)

# What the home page offers and the splash screen can draw (see cheers.js).
CHEERS = ("applause", "heart", "fire", "star")

# The whole room's cheers are spaced at least this far apart, so nobody can
# flood the screens by leaning on the button.
_MIN_GAP_S = 0.1
_last_cheer = 0.0


@cheers_bp.route("/api/cheer/<kind>", methods=["POST"])
@public
def cheer(kind: str):
    """Show a cheer on the TV. Dropped when no song is playing, or in a flood of them."""
    global _last_cheer
    if kind not in CHEERS:
        return jsonify({"success": False}), 400
    now = time.monotonic()
    playing = get_karaoke_instance().playback_controller.is_playing
    if not playing or now - _last_cheer < _MIN_GAP_S:
        return jsonify({"success": False})
    _last_cheer = now
    broadcast_event("cheer", kind)
    return jsonify({"success": True})
