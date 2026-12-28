"""Stops programs that hang: waited for, one would hold up every song after it."""

import logging
import subprocess
from time import monotonic

import psutil
from gevent import sleep, spawn


class Watchdog:
    """While entered, kills a program once it has shown no sign of life for a while.

    What waits on the program then sees it end, as if it had crashed.
    """

    def __init__(self, process: subprocess.Popen, name: str, silence_s: float) -> None:
        self._process = process
        self._name = name
        self._silence_s = silence_s
        self._last_sign = monotonic()
        self._greenlet = None

    def sign_of_life(self) -> None:
        self._last_sign = monotonic()

    def __enter__(self) -> "Watchdog":
        self._greenlet = spawn(self._watch)
        return self

    def __exit__(self, *_exc) -> None:
        self._greenlet.kill(block=False)

    def _watch(self) -> None:
        while (left := self._last_sign + self._silence_s - monotonic()) > 0:
            sleep(left)
        logging.warning(f"{self._name} has hung, stopping it")
        kill_with_children(self._process)


def kill_with_children(process: subprocess.Popen) -> None:
    """Kill a program and those it started, which would hold its output open."""
    try:
        children = psutil.Process(process.pid).children(recursive=True)
    except psutil.Error:
        children = []
    for each in [process, *children]:
        try:
            each.kill()
        except (psutil.Error, OSError):  # it has ended meanwhile
            pass
