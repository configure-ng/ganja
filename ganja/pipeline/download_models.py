"""The `ganja download-models` subcommand.

Fetches the AI add-on's models ahead of the first song, for the installers.
Skipping it, or a download that fails, costs nothing: a worker still fetches
what is missing when a song first needs it. The libraries that load the models
download them here too, so they check each file, there or new, as they always do.
"""

import argparse
import logging
import os
import socket
import sys
import threading
import time
import warnings
from _thread import interrupt_main
from collections.abc import Callable
from pathlib import Path

from ganja.lib.get_platform import get_model_directory
from ganja.pipeline.config import (
    DEREVERB_MODEL,
    LEAD_MODEL,
    SEPARATION_MODEL,
    WHISPER_MODEL,
)
from ganja.pipeline.workers.calls import available

# What every song needs comes first, for a download stopped halfway. The sizes
# in bytes are for the progress alone.
_SIZES = {
    SEPARATION_MODEL: 913_106_900,
    f"{WHISPER_MODEL}.pt": 1_617_941_637,
    LEAD_MODEL: 1_719_139_254,
    DEREVERB_MODEL: 913_107_578,
}
# A connection that sends nothing for this long is given up on.
_TIMEOUT_S = 60
# A download told to stop has this long to end by itself.
_STOP_S = 5


class _Progress:
    """Prints how much of the models is here, from the files as they grow: a
    line that rewrites itself in a terminal, else a line for each percent."""

    def __init__(self, folder: Path, stop_file: str | None) -> None:
        self._folder = folder
        self._stop_file = stop_file
        self._last = ""
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def __enter__(self) -> "_Progress":
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._done.set()
        self._thread.join()
        self._show()
        if sys.stdout.isatty():
            print()

    def _watch(self) -> None:
        while not self._done.wait(0.5):
            self._show()
            if self._stop_file and os.path.exists(self._stop_file):
                interrupt_main()
                # Which waits for the next bytes, and a dead connection has none.
                if not self._done.wait(_STOP_S):
                    # Emptied, as Windows deletes no file that is open.
                    for partial in self._folder.glob(f"*.{os.getpid()}.partial"):
                        os.truncate(partial, 0)
                    os._exit(1)
                return

    def _show(self) -> None:
        here = sum(min(self._size(name), size) for name, size in _SIZES.items())
        total = sum(_SIZES.values())
        line = f"AI models: {here / 1e9:.1f} of {total / 1e9:.1f} GB ({here * 100 // total}%)"
        if line != self._last:
            self._last = line
            if sys.stdout.isatty():
                print(f"\r{line}  ", end="", flush=True)
            else:
                print(line, flush=True)

    def _size(self, name: str) -> int:
        """A model's bytes so far; the separator's downloads carry a longer name."""
        sizes = [0]
        for path in self._folder.glob(f"{name}*"):
            try:
                sizes.append(path.stat().st_size)
            except FileNotFoundError:  # renamed just now, as its download finished
                pass
        return max(sizes)


def _downloads(folder: Path) -> list[Callable[[], object]]:
    import whisper
    from audio_separator.separator import Separator
    from stable_whisper.stabilization.silero_vad import load_silero_vad_model

    # info_only: without looking for a graphics card, or for ffmpeg, which an
    # installer that just added it does not find yet.
    separator = Separator(log_level=logging.ERROR, model_file_dir=str(folder), info_only=True)

    def fetch_whisper() -> None:
        # Its own load_model would take the memory to load it, too.
        url = whisper._MODELS[WHISPER_MODEL]  # pylint: disable=protected-access
        whisper._download(url, str(folder), in_memory=False)  # pylint: disable=protected-access

    return [
        lambda: separator.download_model_files(SEPARATION_MODEL),
        fetch_whisper,
        # Finds the singing for Whisper. Small, and kept in PyTorch's own cache.
        load_silero_vad_model,
        lambda: separator.download_model_files(LEAD_MODEL),
        lambda: separator.download_model_files(DEREVERB_MODEL),
    ]


def download_models_command(argv: list[str]) -> int:
    """Run the subcommand. Returns a process exit code."""
    parser = argparse.ArgumentParser(
        prog="ganja download-models",
        description="Download the AI add-on's models now rather than with the first song.",
    )
    parser.add_argument("--stop-file", help="stop as soon as this file exists")
    args = parser.parse_args(argv)
    if not available():
        print("The AI add-on is not installed, so it needs no models.")
        return 0

    # Read as the libraries are imported: their own bars, one for each file.
    os.environ["TQDM_DISABLE"] = "1"
    warnings.filterwarnings("ignore", category=SyntaxWarning)
    socket.setdefaulttimeout(_TIMEOUT_S)
    folder = Path(get_model_directory())
    folder.mkdir(parents=True, exist_ok=True)
    failures = []
    started = time.monotonic()
    try:
        with _Progress(folder, args.stop_file):
            for download in _downloads(folder):
                try:
                    download()
                except Exception as e:  # the libraries raise all sorts, and the rest may do
                    failures.append(e)
    except KeyboardInterrupt:
        print("Skipped. The rest downloads with the first song.")
        return 1
    if failures:
        for failure in failures:
            print(f"Could not download a model: {failure}")
        print("What is missing downloads with the first song.")
        return 1
    print(f"The AI models are ready ({time.monotonic() - started:.0f} seconds).")
    return 0
