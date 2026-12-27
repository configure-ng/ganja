"""What importing the package may load, before app.py patches in gevent."""

import subprocess
import sys


def test_the_package_does_not_load_ssl():
    """gevent patching ssl after requests has it makes every HTTPS request recurse."""
    loaded = subprocess.run(
        [sys.executable, "-c", "import sys, ganja, ganja.cli; print('ssl' in sys.modules)"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert loaded.stdout.strip() == "False"
