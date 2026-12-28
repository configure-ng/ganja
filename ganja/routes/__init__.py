"""Blueprint registration, in one place so the app and its tests cannot disagree.

A blueprint is all-or-nothing in `/apidocs`: flask-smorest documents everything
registered on the `Api` and nothing registered on the `Flask` app. Membership
here is therefore the whole of what the API list means.
"""

from ganja.routes.admin import admin_bp
from ganja.routes.auth_api import auth_api_bp
from ganja.routes.background_music import background_music_bp
from ganja.routes.batch_song_renamer import batch_song_renamer_bp
from ganja.routes.cheers import cheers_bp
from ganja.routes.controller import controller_bp
from ganja.routes.files import files_bp
from ganja.routes.home import home_bp
from ganja.routes.images import images_bp
from ganja.routes.info import info_bp
from ganja.routes.library_api import library_bp
from ganja.routes.lyrics import lyrics_bp
from ganja.routes.metadata_api import metadata_bp
from ganja.routes.notes import notes_bp
from ganja.routes.now_playing import nowplaying_bp
from ganja.routes.preferences import preferences_bp
from ganja.routes.processing import processing_bp
from ganja.routes.queue import queue_bp
from ganja.routes.queue_api import queue_api_bp
from ganja.routes.search import search_bp
from ganja.routes.search_api import search_api_bp
from ganja.routes.sessions import sessions_bp
from ganja.routes.sessions_api import sessions_api_bp
from ganja.routes.settings import settings_bp
from ganja.routes.sharing import sharing_bp
from ganja.routes.singers import singers_bp
from ganja.routes.singers_api import singers_api_bp
from ganja.routes.song_import import song_import_bp
from ganja.routes.song_server import song_server_bp
from ganja.routes.splash import splash_bp
from ganja.routes.stream import stream_bp

# Shown in /apidocs when swagger is enabled. Membership is audience, not medium:
# `/api` says which refusal the gate sends, this says what a stranger should
# script against.
API_BLUEPRINTS = [
    auth_api_bp,
    queue_api_bp,
    search_api_bp,
    preferences_bp,
    controller_bp,
    library_bp,
    nowplaying_bp,
    metadata_bp,
    sessions_api_bp,
    singers_api_bp,
]

# Hidden from /apidocs: pages, media byte streams, and the JSON only this app's
# own screens poll. Some carry an /api/ route, kept out with the screen they
# serve because the split is per blueprint, not per route.
INTERNAL_BLUEPRINTS = [
    home_bp,
    admin_bp,
    queue_bp,
    search_bp,
    sessions_bp,
    files_bp,
    images_bp,
    stream_bp,
    background_music_bp,
    info_bp,
    settings_bp,
    singers_bp,
    splash_bp,
    lyrics_bp,
    notes_bp,
    cheers_bp,
    processing_bp,
    song_import_bp,
    song_server_bp,
    sharing_bp,
    batch_song_renamer_bp,
]
