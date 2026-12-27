# Nothing heavier here: app.py must patch in gevent before anything imports ssl, or
# every HTTPS request recurses without end.
from ganja.version import __version__

VERSION = __version__
