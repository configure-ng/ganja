"""Echo on the mics, as karaoke machines add to flatter a voice.

Only the repeats are made here, played beside the mic's own passthrough: the
voice itself is heard as soon as without them, and the score, which listens to
the mic, never hears them. Linux has PipeWire make them (PipeWireEcho); where
Ganja carries the mic itself (Windows, macOS), Echo does.
"""

import json
import logging
import os
import shutil
import subprocess
import tempfile

import numpy as np

# Each repeat comes this long after the one before, this much quieter...
_REPEAT_S = 0.17
_DECAY = 0.45
# ...and duller, as from the walls of a room.
_DULL_ABOVE_HZ = 4000
# PipeWire's repeats are made one by one; after these they are too soft to hear.
_REPEATS = 5

_STOP_TIMEOUT_S = 2


class PipeWireEcho:
    """The repeats of one mic, made by a PipeWire filter of their own.

    How loud they are is the volume of the filter's output, which shows up among
    the sound system's playing streams under `name`.
    """

    def __init__(self, source: str, name: str) -> None:
        self.name = name
        self._source = source
        self._conf: str | None = None
        self._process: subprocess.Popen | None = None

    def start(self) -> None:
        with tempfile.NamedTemporaryFile(
            "w", prefix="ganja-echo-", suffix=".conf", delete=False, encoding="utf-8"
        ) as conf:
            # On lines of its own: PipeWire ignores the lot when it is all on one.
            json.dump(_filter_config(self._source, self.name), conf, indent=1)
        self._conf = conf.name
        try:
            self._process = subprocess.Popen(
                ["pipewire", "-c", self._conf],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as e:
            logging.warning(f"No echo on {self._source}: {e}")

    @staticmethod
    def available() -> bool:
        return shutil.which("pipewire") is not None

    def stop(self) -> None:
        if self._process is not None:
            self._process.terminate()
            try:
                self._process.wait(timeout=_STOP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                self._process.kill()
        if self._conf is not None:
            os.unlink(self._conf)


def _filter_config(source: str, name: str) -> dict:
    """A PipeWire configuration (it reads JSON) that plays only a source's repeats."""
    taps = range(1, _REPEATS + 1)
    nodes = [
        {
            "type": "builtin",
            "name": "dull",
            "label": "bq_lowpass",
            "control": {"Freq": _DULL_ABOVE_HZ, "Q": 0.7},
        },
        *(
            {
                "type": "builtin",
                "name": f"repeat{i}",
                "label": "delay",
                "config": {"max-delay": 1.0},
                "control": {"Delay (s)": _REPEAT_S},
            }
            for i in taps
        ),
        {
            "type": "builtin",
            "name": "mix",
            "label": "mixer",
            "control": {f"Gain {i}": _DECAY ** (i - 1) for i in taps},
        },
    ]
    chain = ["dull", *(f"repeat{i}" for i in taps)]
    links = [
        {"output": f"{earlier}:Out", "input": f"{later}:In"}
        for earlier, later in zip(chain, chain[1:])
    ]
    links += [{"output": f"repeat{i}:Out", "input": f"mix:In {i}"} for i in taps]
    # Never remembering an old volume.
    stream = {"audio.position": ["MONO"], "state.restore-props": False}
    return {
        "context.spa-libs": {
            "audio.convert.*": "audioconvert/libspa-audioconvert",
            "support.*": "support/libspa-support",
        },
        "context.modules": [
            {"name": "libpipewire-module-rt", "flags": ["ifexists", "nofail"]},
            {"name": "libpipewire-module-protocol-native"},
            {"name": "libpipewire-module-client-node"},
            {"name": "libpipewire-module-adapter"},
            {
                "name": "libpipewire-module-filter-chain",
                "args": {
                    "node.description": "Ganja mic echo",
                    "filter.graph": {
                        "nodes": nodes,
                        "links": links,
                        "inputs": ["dull:In"],
                        "outputs": ["mix:Out"],
                    },
                    "capture.props": {
                        "node.name": f"{name}-in",
                        "target.object": source,
                        "node.dont-reconnect": True,
                        **stream,
                    },
                    "playback.props": {
                        "node.name": name,
                        "media.class": "Stream/Output/Audio",
                        **stream,
                    },
                },
            },
        ],
    }


class Echo:
    """The repeats of one mic's audio, a block at a time."""

    def __init__(self, samplerate: int) -> None:
        # What the next _REPEAT_S will repeat.
        self._line = np.zeros(int(samplerate * _REPEAT_S))
        self._at = 0
        # One pole, which dulls each repeat a little more than the last.
        self._smooth = float(np.exp(-2 * np.pi * _DULL_ABOVE_HZ / samplerate))
        self._last = 0.0

    def __call__(self, samples: np.ndarray) -> np.ndarray:
        """The repeats to play along with these samples (fewer than _REPEAT_S of them)."""
        places = (self._at + np.arange(len(samples))) % len(self._line)
        repeats = self._line[places]
        self._line[places] = self._dull(samples + _DECAY * repeats)
        self._at = (self._at + len(samples)) % len(self._line)
        return repeats

    def _dull(self, samples: np.ndarray) -> np.ndarray:
        out = np.empty(len(samples))
        last, smooth = self._last, self._smooth
        for i, sample in enumerate(samples.tolist()):
            last = sample + smooth * (last - sample)
            out[i] = last
        self._last = last
        return out
