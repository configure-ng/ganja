"""Playback control routes for skip, pause, volume, and transpose."""

from flask import jsonify
from flask_smorest import Blueprint

from ganja.lib.current_app import broadcast_event, get_karaoke_instance
from ganja.lib.playback_controller import MAX_TEMPO, MAX_TRANSPOSE, MIN_TEMPO

controller_bp = Blueprint("controller", __name__)


@controller_bp.route("/api/skip", methods=["POST"])
def skip():
    """Skip the playing song, or drop the song cued to start when autoplay is off."""
    k = get_karaoke_instance()
    # Fade the splash video only when one is playing; a cued song has no player to stop.
    if k.playback_controller.is_playing:
        broadcast_event("skip", "user command")
    k.skip()
    return jsonify({"success": True})


@controller_bp.route("/api/pause", methods=["POST"])
def pause():
    """Toggle pause/resume playback."""
    playback = get_karaoke_instance().playback_controller
    # A song still loading refuses, and a player told of it would never start.
    if playback.pause():
        broadcast_event("pause" if playback.is_paused else "play")
    return jsonify({"success": True})


@controller_bp.route("/api/play", methods=["POST"])
def play():
    """Start the song waiting on the splash when autoplay is off.

    No socket broadcast: the run loop pops the song and the now_playing update
    carries the player into playback.
    """
    k = get_karaoke_instance()
    k.playback_controller.request_start()
    return jsonify({"success": True})


@controller_bp.route("/api/transpose/<semitones>", methods=["POST"])
def transpose(semitones):
    """Transpose (pitch shift) the current song."""
    try:
        shift = int(semitones)
    except ValueError:
        return jsonify({"success": False}), 400
    if abs(shift) > MAX_TRANSPOSE:
        return jsonify({"success": False}), 400
    get_karaoke_instance().transpose_current(shift)
    return jsonify({"success": True})


@controller_bp.route("/api/tempo/<int:percent>", methods=["POST"])
def tempo(percent):
    """Play the current song slower or faster, as a percentage of its own tempo."""
    if not round(MIN_TEMPO * 100) <= percent <= round(MAX_TEMPO * 100):
        return jsonify({"success": False}), 400
    changed = get_karaoke_instance().playback_controller.set_tempo(percent / 100)
    return jsonify({"success": changed})


@controller_bp.route("/api/guide_vocals/<int:percent>", methods=["POST"])
def guide_vocals(percent):
    """Set how loud the original singer is on karaoke tracks, the playing one included."""
    if percent > 100:
        return jsonify({"success": False}), 400
    get_karaoke_instance().set_guide_vocals(percent / 100)
    return jsonify({"success": True})


@controller_bp.route("/api/guide_melody/<int:percent>", methods=["POST"])
def guide_melody(percent):
    """Set how loud the tune is played along with songs, the playing one included."""
    if percent > 100:
        return jsonify({"success": False}), 400
    get_karaoke_instance().set_guide_melody(percent / 100)
    return jsonify({"success": True})


@controller_bp.route("/api/restart", methods=["POST"])
def restart():
    """Restart the current song, or re-cue it to wait when autoplay is off."""
    k = get_karaoke_instance()
    # Autoplay on replays in place; off re-cues, which stops the player itself.
    if k.preferences.get_or_default("autoplay"):
        broadcast_event("restart")
    k.restart()
    return jsonify({"success": True})


@controller_bp.route("/api/volume/<volume>", methods=["POST"])
def volume(volume):
    """Set the playback volume."""
    try:
        level = float(volume)
    except ValueError:
        return jsonify({"success": False}), 400
    if not 0 <= level <= 1:
        return jsonify({"success": False}), 400
    broadcast_event("volume", volume)
    get_karaoke_instance().volume_change(level)
    return jsonify({"success": True})


@controller_bp.route("/api/vol_up", methods=["POST"])
def vol_up():
    """Increase volume by 10%."""
    k = get_karaoke_instance()
    broadcast_event("volume", "up")
    k.vol_up()
    return jsonify({"success": True})


@controller_bp.route("/api/vol_down", methods=["POST"])
def vol_down():
    """Decrease volume by 10%."""
    k = get_karaoke_instance()
    broadcast_event("volume", "down")
    k.vol_down()
    return jsonify({"success": True})
