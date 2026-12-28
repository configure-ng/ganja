"""What another Ganja asks of this one when it makes songs for it (song_host.py).

Not for browsers: every request carries the key from this Ganja's settings,
which stands in for the host's login.
"""

import json

from flask import Response, jsonify, request, send_file
from flask.typing import ResponseReturnValue
from flask_smorest import Blueprint

from ganja.lib.auth import public
from ganja.lib.current_app import get_karaoke_instance
from ganja.lib.song_host import BadJob
from ganja.lib.song_server import API, KEY_HEADER, PROTOCOL, PROTOCOL_HEADER

song_server_bp = Blueprint("song_server", __name__, url_prefix=API)


@song_server_bp.before_request
def check_key() -> ResponseReturnValue | None:
    refusal = get_karaoke_instance().song_host.refusal(
        request.headers.get(KEY_HEADER, ""), request.headers.get(PROTOCOL_HEADER, "")
    )
    return (jsonify({"refused": refusal.value}), 403) if refusal else None


@song_server_bp.after_request
def name_protocol(response: Response) -> Response:
    """Tell a Ganja's answer from that of anything else at this address."""
    response.headers[PROTOCOL_HEADER] = str(PROTOCOL)
    return response


@song_server_bp.route("")
@public
def ready():
    """Answers whether jobs are taken, which check_key has seen to."""
    return jsonify({"ready": True})


@song_server_bp.route("/warm", methods=["POST"])
@public
def warm():
    """Load the models: a song is about to come."""
    get_karaoke_instance().song_host.warm()
    return jsonify({"ready": True})


@song_server_bp.route("/files/<digest>", methods=["PUT"])
@public
def send(digest: str):
    """Take in a job's audio."""
    if not get_karaoke_instance().song_host.files.receive(request.stream, digest):
        return jsonify({"error": "the file is not the one named"}), 400
    return jsonify({"received": True})


@song_server_bp.route("/files/<digest>")
@public
def fetch(digest: str):
    """Hand over what a job made."""
    path = get_karaoke_instance().song_host.files.path(digest)
    if path is None:
        return jsonify({"error": "no such file"}), 404
    return send_file(path, mimetype="audio/wav")


@song_server_bp.route("/jobs", methods=["POST"])
@public
def run_job():
    """Run a job, answering in lines of JSON for as long as it takes."""
    job = request.get_json(silent=True)
    try:
        messages = get_karaoke_instance().song_host.run(job if isinstance(job, dict) else {})
    except BadJob as e:
        return jsonify({"error": str(e)}), 400
    except FileNotFoundError as e:
        return jsonify({"error": str(e)}), 404

    def lines():
        try:
            for message in messages:
                yield json.dumps(message) + "\n"
        finally:
            messages.close()

    return Response(lines(), mimetype="application/x-ndjson")
