"""Server-side microphone passthrough manager.

Enumerates system audio input devices and manages passthrough from
microphone inputs to speakers. Uses PulseAudio/PipeWire on Linux
(via pactl) and sounddevice (PortAudio) on Windows/macOS.

USB mics switch themselves on the first time they are seen, and plugging or
unplugging a device is picked up while running (Windows and Linux), so a
karaoke mic works without visiting the settings page.
"""

import ctypes
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from collections import Counter, deque
from collections.abc import Callable

import numpy as np
from flask_babel import _

from ganja.lib.events import EventSystem
from ganja.lib.get_platform import is_linux, is_windows
from ganja.lib.mic_echo import Echo, PipeWireEcho
from ganja.lib.preference_manager import PreferenceManager
from ganja.lib.watchdog import Watchdog

_HAS_PACTL = is_linux() and shutil.which("pactl") is not None

# pactl needs XDG_RUNTIME_DIR to reach the per-user PulseAudio/PipeWire socket.
# It is unset when ganja runs as a non-login service user (e.g. via systemd),
# so default it to the running user's runtime dir. Child pactl processes inherit
# os.environ, so setting it here is enough.
if _HAS_PACTL and not os.environ.get("XDG_RUNTIME_DIR"):
    # os.getuid is Unix-only; the _HAS_PACTL guard keeps this off Windows.
    os.environ["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"  # pylint: disable=no-member
    logging.info(
        "XDG_RUNTIME_DIR was unset; defaulting to %s for pactl",
        os.environ["XDG_RUNTIME_DIR"],
    )

# sounddevice is only needed on non-Linux platforms
_SOUNDDEVICE_AVAILABLE = False
sd = None
if not _HAS_PACTL:
    try:
        import sounddevice as sd

        _SOUNDDEVICE_AVAILABLE = True
    except (ImportError, OSError):
        pass

# Above 1.0 boosts quiet mics (USB game mics are often quiet), clipping at full scale.
_MAX_GAIN = 2.0
_DEFAULT_LATENCY_MS = 10
_MIN_LATENCY_MS = 10
_MAX_LATENCY_MS = 200
# How loud the echo is beside the voice, 0-1 as volume sliders go: a little.
_DEFAULT_ECHO = 0.5

# Size of each chunk handed from a mic's input stream to its output stream.
_BLOCK_MS = 5
# Chunks the input may run ahead of the output, beyond the latency setting,
# before the oldest is dropped. Absorbs the bursty delivery of audio drivers.
_DRIFT_SLACK_BLOCKS = 4

_HOTPLUG_POLL_SECONDS = 2.0

# Mic audio copied out for scoring: pitch needs no higher rate than this, and
# delivery every _CAPTURE_POLL_SECONDS, a pitch frame's worth, keeps the sung line
# on the TV close behind the voice.
_CAPTURE_SAMPLERATE = 48000
_CAPTURE_POLL_SECONDS = 0.02
_CAPTURE_LATENCY_MS = 10
# Undelivered capture chunks kept per mic before the oldest go (a few seconds).
_CAPTURE_BACKLOG_CHUNKS = 400

# A mic's connection now and then comes up losing part of every buffer, until it
# is opened afresh: checked once it, or the song's own recording, has settled,
# and every so often after.
_GAP_CHECK_DELAY_S = 3.0
_GAP_CHECK_INTERVAL_S = 30.0
_GAP_CHECK_SAMPLERATE = 48000
# For recording a second of sound.
_GAP_CHECK_TIMEOUT_S = 10.0
# Silences this long, this often, are gaps: at the largest usual buffer (1024)
# there are some 47 in the second recorded.
_MIN_GAP_SAMPLES = 16
_MIN_GAPS = 30
# In one song (or one wait between songs): each cuts the mic out for a second.
_MAX_RECONNECTS = 3
# Long enough closed for the sound system to stop the mic itself.
_RECONNECT_PAUSE_S = 1.0

# Windows virtual/alias device names that duplicate real devices
_VIRTUAL_INPUT_DEVICE_NAMES = {
    "Microsoft Sound Mapper - Input",
    "Primary Sound Capture Driver",
}


# Mic form factors that are not for singing into; they stay off unless switched on.
_NON_SINGING_FORM_FACTORS = {"webcam", "headset", "handset"}


def _pactl(*args: str) -> str | None:
    """Run pactl and return its stdout, or None on failure."""
    try:
        result = subprocess.run(
            ["pactl", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            # In English, whatever the system speaks: what it says is read back here.
            env=os.environ | {"LC_ALL": "C.UTF-8", "LANGUAGE": "C"},
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        logging.warning(f"pactl {args[0]} failed: {e}")
        return None
    if result.returncode != 0:
        logging.warning(f"pactl {' '.join(args)} failed: {result.stderr.strip()}")
        return None
    return result.stdout


def _is_real_source(name: str) -> bool:
    """Monitors echo the speakers and .echo-cancel sources are our own; neither is a mic."""
    return not name.endswith((".monitor", ".echo-cancel"))


def _on_pipewire() -> bool:
    return "on PipeWire" in (_pactl("info") or "")


def _loopback_latency_args(latency_ms: int) -> list[str]:
    """Arguments of module-loopback that set the mic's delay.

    PipeWire gives the whole sound card the smallest buffer any stream asks for,
    a third of what a loopback's latency_msec is, and a very small one makes
    everything crackle. The buffer is what needs the latency setting, so ask for
    it by itself, and for next to none of the delay the loopback adds on top.
    PulseAudio has no such buffer to ask for: there latency_msec is all there is.
    """
    if not _on_pipewire():
        return [f"latency_msec={latency_ms}"]
    buffer = f"node.latency={latency_ms * 48 // 3}/48000"
    return [
        "latency_msec=1",
        f"source_output_properties={buffer}",
        f"sink_input_properties={buffer}",
    ]


def _tell_apart(mics: list[dict]) -> list[dict]:
    """Number mics of the same name: settings and scores are kept by it.

    In the order of their system names, where there are any, so that each keeps
    its number whichever was plugged in first.
    """
    seen: Counter[str] = Counter()
    for mic in sorted(mics, key=lambda mic: mic.get("paSource", "")):
        label = mic["label"]
        seen[label] += 1
        if seen[label] > 1:
            mic["label"] = f"{label} {seen[label]}"
    return mics


def _pactl_list_sources() -> list[dict]:
    """List PulseAudio/PipeWire input sources via a single pactl call.

    The bus and form factor properties decide auto-enable: unlike labels
    ("Yeti Stereo Microphone Analog Stereo"), they reliably say USB.
    """
    output = _pactl("list", "sources")
    if output is None:
        return []

    sources: list[dict[str, str]] = []
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("Source #"):
            sources.append({"deviceId": stripped.split("#", 1)[1]})
            continue
        if not sources:
            continue
        match = re.match(
            r'(?:(Name|Description):\s+(.+)|(device\.bus|device\.form_factor) = "(.*)")',
            stripped,
        )
        if match:
            key = match.group(1) or match.group(3)
            sources[-1].setdefault(key, match.group(2) or match.group(4))

    return [
        {
            "deviceId": s["deviceId"],
            "label": s.get("Description", s["Name"]),
            "paSource": s["Name"],
            "autoEnable": s.get("device.bus") == "usb"
            and s.get("device.form_factor") not in _NON_SINGING_FORM_FACTORS,
        }
        for s in sources
        if s.get("Name") and _is_real_source(s["Name"])
    ]


def _pactl_source_names() -> tuple[str, ...] | None:
    """Names of the real input sources, cheaply, for spotting hot-plug."""
    output = _pactl("list", "short", "sources")
    if output is None:
        return None
    names = (line.split("\t")[1] for line in output.splitlines() if "\t" in line)
    return tuple(sorted(n for n in names if _is_real_source(n)))


def _find_sink_input(mark: str) -> str | None:
    """Index of the playing stream pactl lists with this line.

    PipeWire creates streams asynchronously, so give it a moment to appear.
    """
    for _ in range(20):
        output = _pactl("list", "sink-inputs") or ""
        current = None
        for line in output.splitlines():
            stripped = line.strip()
            if stripped.startswith("Sink Input #"):
                current = stripped.split("#", 1)[1]
            elif stripped == mark and current:
                return current
        time.sleep(0.05)
    logging.warning(f"No sink input found with {mark}")
    return None


class _ActiveMic:
    """State for a single active microphone."""

    def __init__(
        self,
        device_id: str,
        loopback_module_id: str | None,
        volume: float = 1.0,
        streams: list | None = None,
        passthrough: "_Passthrough | None" = None,
        echo_module_id: str | None = None,
        sink_input: str | None = None,
        label: str = "",
        capture_source: str | None = None,
        samplerate: int = _CAPTURE_SAMPLERATE,
    ) -> None:
        self.device_id = device_id
        self.volume = volume
        self.label = label
        # pactl source a scoring capture records from: the echo-cancelled one
        # when that is on, so the score hears what the speakers play.
        self.capture_source = capture_source
        self.samplerate = samplerate
        self.loopback_module_id = loopback_module_id
        self.streams = streams or []
        self.passthrough = passthrough
        self.echo_module_id = echo_module_id
        # The loopback's own playback stream: its volume is the mic's level in
        # Ganja alone, leaving the system mic level other apps use untouched.
        self.sink_input = sink_input
        # The mic's repeats, while it has some (Linux), and their playback stream.
        self.echo: PipeWireEcho | None = None
        self.echo_sink_input: str | None = None


class _Passthrough:
    """Carries one mic's audio from its input stream to an output stream.

    Two streams rather than one duplex stream: a USB mic and the PC's speakers
    run on separate clocks, often at different rates, which duplex cannot span.
    The bounded queue absorbs the drift between them: when the mic runs ahead
    the oldest audio is dropped, when it falls behind the output plays silence.

    Both callbacks run on PortAudio's own threads, so they touch only the
    deque (atomic appends and pops) and never log or take locks.
    """

    def __init__(
        self,
        gain: float,
        out_channels: int,
        max_queued_blocks: int,
        samplerate: int = 48000,
    ) -> None:
        self.gain = gain
        self.echo_gain = 0.0
        self._echo = Echo(samplerate)
        self._out_channels = out_channels
        self._queue: deque[bytes] = deque(maxlen=max_queued_blocks)
        self._pending = bytearray()
        # Raw mic audio is also copied here while a song is being scored.
        self.tap: deque[bytes] | None = None

    def on_input(self, indata, frames, time_info, status) -> None:
        data = bytes(indata)
        tap = self.tap
        if tap is not None:
            tap.append(data)
        voice = np.frombuffer(data, dtype=np.int16).astype(float)
        heard = self.gain * (voice + self.echo_gain * self._echo(voice))
        self._queue.append(_to_channels(heard, self._out_channels))

    def on_output(self, outdata, frames, time_info, status) -> None:
        needed = len(outdata)
        while len(self._pending) < needed and self._queue:
            self._pending += self._queue.popleft()
        chunk = bytes(self._pending[:needed])
        del self._pending[:needed]
        outdata[:] = chunk + b"\x00" * (needed - len(chunk))


class _Tap:
    """A copy of one mic's audio on its way to the score keeper."""

    def __init__(self, label: str, samplerate: int) -> None:
        self.label = label
        self.samplerate = samplerate
        self.chunks: deque[bytes] = deque(maxlen=_CAPTURE_BACKLOG_CHUNKS)
        self.process: subprocess.Popen | None = None


class SoundManager:
    """Manages microphone enumeration and audio passthrough.

    On Linux (with PulseAudio or PipeWire), uses pactl module-loopback for
    zero-code audio routing. On Windows/macOS, uses sounddevice (PortAudio),
    preferring WASAPI on Windows for its far lower latency than MME.
    """

    def __init__(
        self, preferences: PreferenceManager, events: EventSystem, enabled: bool = False
    ) -> None:
        self._preferences = preferences
        self._events = events
        self._enabled = enabled
        self._active_mics: dict[str, _ActiveMic] = {}
        self._device_list: list[dict] = []
        self._device_index: dict[str, dict] = {}
        self._watching = False
        self._capture_sink: Callable[[str, bytes, int], None] | None = None
        self._capture_generation = 0
        self._taps: dict[str, _Tap] = {}
        self._gap_checks: set[str] = set()
        self._reconnects: dict[str, int] = {}
        # Held to open or close mics: a loopback loaded twice for one mic by two at
        # once would play on for good.
        self._mics_lock = threading.RLock()
        # Held to start, change or stop the mics' echoes: one left over by two at
        # once would play on, at full volume, for good.
        self._echo_lock = threading.Lock()

        if enabled and not self.available:
            logging.warning(
                "sounddevice not available (missing PortAudio?). Microphone support disabled."
            )

    @property
    def available(self) -> bool:
        return self._enabled and (_HAS_PACTL or _SOUNDDEVICE_AVAILABLE)

    def enumerate_devices(self) -> list[dict]:
        """Query system audio input devices."""
        if not self.available:
            return []
        if _HAS_PACTL:
            return self._enumerate_pactl()
        if _SOUNDDEVICE_AVAILABLE:
            return self._enumerate_sounddevice()
        return []

    def _enumerate_pactl(self) -> list[dict]:
        """Enumerate mic devices via pactl."""
        self._device_list = _tell_apart(_pactl_list_sources())
        self._device_index = {d["deviceId"]: d for d in self._device_list}
        logging.info(f"Mic devices enumerated (pactl): {[m['label'] for m in self._device_list]}")
        return self._device_list

    def _enumerate_sounddevice(self) -> list[dict]:
        """Enumerate mic devices via sounddevice (Windows/macOS)."""
        if not self._active_mics:
            _reinit_portaudio()

        try:
            devices = sd.query_devices()
        except sd.PortAudioError as e:
            logging.error(f"Failed to query audio devices: {e}")
            return []

        preferred_hostapi = _preferred_hostapi()

        has_any_output = any(dev["max_output_channels"] > 0 for dev in devices)
        if not has_any_output:
            logging.warning("No audio output devices found; mic passthrough unavailable")
            return []

        mics = []
        for i, dev in enumerate(devices):
            if dev["max_input_channels"] <= 0:
                continue
            if dev["name"] in _VIRTUAL_INPUT_DEVICE_NAMES:
                continue
            if preferred_hostapi is not None and dev["hostapi"] != preferred_hostapi:
                continue
            mics.append({"deviceId": str(i), "label": dev["name"]})

        self._device_list = _tell_apart(mics)
        self._device_index = {d["deviceId"]: d for d in mics}
        logging.info(f"Mic devices enumerated (sounddevice): {[m['label'] for m in mics]}")
        return mics

    def get_enriched_devices(self, settings: dict | None = None) -> list[dict]:
        """Return device list merged with saved preference settings."""
        if settings is None:
            settings = self.load_settings()

        enriched = []
        for dev in self._device_list:
            label = dev["label"]
            saved = settings.get(label, {})
            enriched.append(
                {
                    "deviceId": dev["deviceId"],
                    "label": label,
                    "enabled": saved.get("enabled", False),
                    "volume": saved.get("volume", 1.0),
                }
            )
        return enriched

    def get_mic_settings_state(self) -> dict:
        """The settings all mics share. The echo is None where it cannot be made."""
        settings = self.load_settings()
        return {
            "latency_ms": int(settings.get("_latency_ms", _DEFAULT_LATENCY_MS)),
            "echo_cancel": bool(settings.get("_echo_cancel", False)),
            "echo": _echo_level(settings) if self._can_echo() else None,
        }

    def _can_echo(self) -> bool:
        return not _HAS_PACTL or (PipeWireEcho.available() and _on_pipewire())

    def set_echo(self, level: float) -> dict:
        """Set how loud the mics' echo is (0-1), heard at once.

        Returns the updated mic settings state dict.
        """
        settings = self.load_settings()
        settings["_echo"] = max(0.0, min(1.0, level))
        self.save_settings(settings)
        for active in list(self._active_mics.values()):
            self._apply_echo(active)
        return self.get_mic_settings_state()

    def _apply_echo(self, active: _ActiveMic) -> None:
        """Play a mic's repeats beside it as loud as they are set to be, starting or
        stopping them as needed."""
        # Starting takes a moment, in which the slider may move again or the mic go.
        with self._echo_lock:
            level = _echo_level(self.load_settings())
            if active.passthrough is not None:
                active.passthrough.echo_gain = level**3
                return
            if level == 0 or self._active_mics.get(active.device_id) is not active:
                self._stop_echo(active)
                return
            if active.echo is None:
                if not self._can_echo():
                    return
                active.echo = PipeWireEcho(active.capture_source, f"ganja-echo-{active.device_id}")
                active.echo.start()
                active.echo_sink_input = _find_sink_input(f'node.name = "{active.echo.name}"')
            _set_sink_input_volume(active.echo_sink_input, min(active.volume, _MAX_GAIN) * level)

    @staticmethod
    def _stop_echo(active: _ActiveMic) -> None:
        if active.echo is not None:
            active.echo.stop()
            active.echo = None

    def set_latency_ms(self, latency_ms: int) -> dict:
        """Set mic loopback latency and restart active mics to apply it.

        Returns the updated mic settings state dict.
        """
        latency_ms = max(_MIN_LATENCY_MS, min(_MAX_LATENCY_MS, latency_ms))
        settings = self.load_settings()
        settings["_latency_ms"] = latency_ms
        self.save_settings(settings)
        logging.info(f"Mic latency set to {latency_ms}ms")
        self._restart_active_mics(settings)
        return self.get_mic_settings_state()

    def get_echo_cancel(self) -> bool:
        """Whether echo cancellation is enabled for mic loopback (Linux only)."""
        return bool(self.load_settings().get("_echo_cancel", False))

    def set_echo_cancel(self, enabled: bool) -> dict:
        """Enable or disable echo cancellation and restart active mics.

        Returns the updated mic settings state dict.
        """
        settings = self.load_settings()
        settings["_echo_cancel"] = enabled
        self.save_settings(settings)
        logging.info(f"Echo cancellation {'enabled' if enabled else 'disabled'}")
        self._restart_active_mics(settings)
        return self.get_mic_settings_state()

    def _restart_active_mics(self, settings: dict) -> None:
        """Deactivate and re-activate all active mics to apply changed settings."""
        with self._mics_lock:
            active_snapshot = [(mic.device_id, mic.volume) for mic in self._active_mics.values()]
            self._close_all()
            for device_id, volume in active_snapshot:
                self._activate_with_settings(device_id, volume, settings)

    def activate(self, device_id: str, volume: float) -> bool:
        """Start audio passthrough for a microphone device."""
        if not self.available:
            return False
        with self._mics_lock:
            return self._activate_with_settings(device_id, volume, self.load_settings())

    def _activate_with_settings(self, device_id: str, volume: float, settings: dict) -> bool:
        """Activate a mic with pre-loaded settings (avoids redundant settings loads)."""
        if device_id in self._active_mics:
            self.update_volume(device_id, volume)
            return True

        latency_ms = int(settings.get("_latency_ms", _DEFAULT_LATENCY_MS))
        if _HAS_PACTL:
            echo_cancel = bool(settings.get("_echo_cancel", False))
            activated = self._activate_pactl(
                device_id, volume, echo_cancel=echo_cancel, latency_ms=latency_ms
            )
        elif _SOUNDDEVICE_AVAILABLE:
            activated = self._activate_sounddevice(device_id, volume, latency_ms)
        else:
            return False
        # A mic plugged in mid-song joins the scoring straight away.
        if activated and self._capture_sink is not None:
            self._tap(device_id)
        if activated:
            self._apply_echo(self._active_mics[device_id])
            self._start_gap_check(device_id)
        return activated

    def _activate_pactl(
        self, device_id: str, volume: float, *, echo_cancel: bool, latency_ms: int
    ) -> bool:
        """Activate mic passthrough via PulseAudio module-loopback.

        When echo cancellation is enabled, loads module-echo-cancel first
        to create a processed source, then loops that through to speakers.
        """
        dev = self._find_device(device_id)
        if dev is None:
            logging.error(f"Device {device_id} not found in device list")
            return False

        source_name = dev.get("paSource", dev["label"])
        echo_module_id = None

        # Optionally load echo cancellation
        if echo_cancel:
            echo_module_id = self._load_echo_cancel_module(source_name)
            if echo_module_id:
                source_name = f"{source_name}.echo-cancel"

        output = _pactl(
            "load-module",
            "module-loopback",
            f"source={source_name}",
            *_loopback_latency_args(latency_ms),
        )
        if output is None:
            logging.error(f"Failed to load loopback module for {dev['label']}")
            self._unload_module(echo_module_id)
            return False
        module_id = output.strip()

        active = _ActiveMic(
            device_id=device_id,
            loopback_module_id=module_id,
            volume=volume,
            echo_module_id=echo_module_id,
            sink_input=_find_sink_input(f"Owner Module: {module_id}"),
            label=dev["label"],
            capture_source=source_name,
        )
        self._active_mics[device_id] = active
        _set_sink_input_volume(active.sink_input, volume)
        logging.info(f"Mic activated (pactl loopback module {module_id}): {dev['label']}")
        return True

    def _activate_sounddevice(self, device_id: str, volume: float, latency_ms: int) -> bool:
        """Activate mic passthrough via sounddevice (Windows/macOS).

        Opens a mono input stream on the mic and an output stream on the
        default output of the same host API, joined by a _Passthrough. Both
        run at the output's rate; WASAPI's auto_convert resamples the mic.
        """
        idx = int(device_id)
        try:
            dev_info = sd.query_devices(idx)
            output_idx = _find_output_for_hostapi(dev_info["hostapi"])
            if output_idx is None:
                logging.error(f"No output device found on same host API as {dev_info['name']}")
                return False
            out_info = sd.query_devices(output_idx)
            hostapi_name = sd.query_hostapis(dev_info["hostapi"])["name"]
        except sd.PortAudioError as e:
            logging.error(f"Failed to query audio devices for mic {device_id}: {e}")
            return False

        samplerate = int(out_info["default_samplerate"])
        out_channels = min(out_info["max_output_channels"], 2)
        blocksize = samplerate * _BLOCK_MS // 1000
        passthrough = _Passthrough(
            gain=min(volume, _MAX_GAIN),
            out_channels=out_channels,
            max_queued_blocks=latency_ms // _BLOCK_MS + _DRIFT_SLACK_BLOCKS,
            samplerate=samplerate,
        )
        common = {
            "samplerate": samplerate,
            "dtype": "int16",
            "blocksize": blocksize,
            "latency": latency_ms / 1000,
        }
        if "WASAPI" in hostapi_name:
            common["extra_settings"] = sd.WasapiSettings(auto_convert=True)

        streams = []
        try:
            streams.append(
                sd.RawInputStream(device=idx, channels=1, callback=passthrough.on_input, **common)
            )
            streams.append(
                sd.RawOutputStream(
                    device=output_idx,
                    channels=out_channels,
                    callback=passthrough.on_output,
                    **common,
                )
            )
            for stream in streams:
                stream.start()
        except sd.PortAudioError as e:
            logging.error(f"Failed to activate mic {dev_info['name']}: {e}")
            _close_streams(streams)
            return False

        self._active_mics[device_id] = _ActiveMic(
            device_id=device_id,
            loopback_module_id=None,
            volume=volume,
            streams=streams,
            passthrough=passthrough,
            label=self._device_index.get(device_id, {}).get("label", dev_info["name"]),
            samplerate=samplerate,
        )
        logging.info(
            f"Mic activated ({hostapi_name}): '{dev_info['name']}' -> '{out_info['name']}' "
            f"({out_channels}ch @ {samplerate}Hz, {latency_ms}ms)"
        )
        return True

    def _load_echo_cancel_module(self, source_name: str) -> str | None:
        """Load PulseAudio module-echo-cancel for a source. Returns module ID or None."""
        output = _pactl(
            "load-module",
            "module-echo-cancel",
            f"source_name={source_name}.echo-cancel",
            f"source_master={source_name}",
            "aec_method=webrtc",
        )
        if output is None:
            logging.warning("Echo cancellation unavailable; continuing without it")
            return None
        logging.info(f"Echo cancellation loaded for source: {source_name}")
        return output.strip()

    def _unload_module(self, module_id: str | None) -> None:
        """Unload a PulseAudio module by ID, if set."""
        if module_id:
            _pactl("unload-module", module_id)

    def deactivate(self, device_id: str) -> None:
        """Stop audio passthrough for a microphone device."""
        with self._mics_lock:
            self._untap(device_id)
            active = self._active_mics.pop(device_id, None)
            if not active:
                return

            if active.loopback_module_id is not None:
                with self._echo_lock:
                    self._stop_echo(active)
                self._unload_module(active.loopback_module_id)
                self._unload_module(active.echo_module_id)
            else:
                _close_streams(active.streams)

            logging.info(f"Mic deactivated: device={device_id}")

    def update_volume(self, device_id: str, volume: float) -> None:
        """Update gain for an active microphone."""
        active = self._active_mics.get(device_id)
        if not active:
            return

        active.volume = volume
        gain = min(volume, _MAX_GAIN)

        if active.loopback_module_id is not None:
            _set_sink_input_volume(active.sink_input, gain)
            if active.echo is not None:
                self._apply_echo(active)
        elif active.passthrough is not None:
            active.passthrough.gain = gain

        logging.debug(f"Mic volume updated: device={device_id} vol={gain}")

    def rescan(self) -> list[dict]:
        """Re-read the device list and restart passthrough to match it.

        All mics are closed first: PortAudio only sees new devices after a
        re-init, which would cut any open stream anyway, and an unplugged
        mic's stream has to go regardless.
        """
        with self._mics_lock:
            self._close_all()
            self.enumerate_devices()
            self._activate_saved_mics()
            return self.get_enriched_devices()

    def start(self) -> None:
        """Enumerate devices, re-enable saved mics and watch for hot-plug."""
        if not self.available:
            return
        self.enumerate_devices()
        self._activate_saved_mics()

        if _device_fingerprint() is not None:
            self._watching = True
            threading.Thread(target=self._watch_hotplug, daemon=True).start()

    def stop(self) -> None:
        """Stop watching for devices and close all active mic streams."""
        self._watching = False
        self.set_capture(None)
        self._close_all()

    def set_capture(self, sink: Callable[[str, bytes, int], None] | None) -> None:
        """Copy every active mic's audio to sink(label, int16 pcm, samplerate); None stops.

        Mics that come or go while capturing (hot-plug, settings) are tapped
        and untapped with them.
        """
        if not self.available:
            return
        if sink is None:
            self._capture_sink = None
            self._capture_generation += 1
            for device_id in list(self._taps):
                self._untap(device_id)
            return
        starting = self._capture_sink is None
        self._capture_sink = sink
        self._reconnects.clear()
        for device_id in list(self._active_mics):
            if device_id not in self._taps:
                self._tap(device_id)
            self._start_gap_check(device_id)
        if starting:
            threading.Thread(
                target=self._deliver_capture, args=(self._capture_generation,), daemon=True
            ).start()

    def _start_gap_check(self, device_id: str) -> None:
        """Check a pactl mic in the background, unless a check is under way."""
        active = self._active_mics.get(device_id)
        if active is None or active.loopback_module_id is None:
            return
        if device_id not in self._gap_checks:
            self._gap_checks.add(device_id)
            threading.Thread(target=self._check_for_gaps, args=(device_id,), daemon=True).start()

    def _check_for_gaps(self, device_id: str) -> None:
        """Reconnect a mic whose connection loses part of every buffer.

        The chopped-up voice crackles in the speakers and has no pitch to follow.
        """
        try:
            while True:
                time.sleep(_GAP_CHECK_DELAY_S)
                active = self._active_mics.get(device_id)
                if not self._watching or active is None:
                    return
                if not _has_buffer_gaps(_record_second(active.capture_source)):
                    return
                reconnects = self._reconnects.get(device_id, 0)
                self._reconnects[device_id] = reconnects + 1
                if reconnects >= _MAX_RECONNECTS:
                    if reconnects == _MAX_RECONNECTS:
                        self._warn_of_gaps(active.label)
                    return
                logging.warning(f"Mic has gaps in its sound; reconnecting: {active.label}")
                self._reconnect(active)
        finally:
            self._gap_checks.discard(device_id)

    def _warn_of_gaps(self, label: str) -> None:
        # MSG: Warning shown when a microphone's sound keeps breaking up. %s is its name.
        message = _("%s is breaking up. Try a higher Latency under Microphones in Settings.")
        self._events.emit("notification", message % label, "warning")

    def _reconnect(self, active: _ActiveMic) -> None:
        self.deactivate(active.device_id)
        time.sleep(_RECONNECT_PAUSE_S)
        saved = self.load_settings().get(active.label, {})
        # Ganja may have closed, or the mic been switched off, during the pause.
        if self._watching and saved.get("enabled", False):
            self.activate(active.device_id, saved.get("volume", 1.0))

    def _tap(self, device_id: str) -> None:
        active = self._active_mics[device_id]
        if active.passthrough is not None:
            tap = _Tap(active.label, active.samplerate)
            active.passthrough.tap = tap.chunks
        else:
            tap = _Tap(active.label, _CAPTURE_SAMPLERATE)
            try:
                tap.process = subprocess.Popen(
                    [
                        "parec",
                        f"--device={active.capture_source}",
                        "--raw",
                        "--format=s16le",
                        f"--rate={_CAPTURE_SAMPLERATE}",
                        "--channels=1",
                        f"--latency-msec={_CAPTURE_LATENCY_MS}",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as e:
                logging.warning(f"Cannot record {active.label} for scoring: {e}")
                return
            threading.Thread(target=_read_capture, args=(tap,), daemon=True).start()
        self._taps[device_id] = tap

    def _untap(self, device_id: str) -> None:
        tap = self._taps.pop(device_id, None)
        if tap is None:
            return
        active = self._active_mics.get(device_id)
        if active is not None and active.passthrough is not None:
            active.passthrough.tap = None
        if tap.process is not None:
            tap.process.terminate()
            try:
                tap.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                tap.process.kill()

    def _deliver_capture(self, generation: int) -> None:
        """Hand captured audio to the sink in batches, until capture stops."""
        while self._capture_generation == generation:
            time.sleep(_CAPTURE_POLL_SECONDS)
            sink = self._capture_sink
            if sink is None:
                continue
            for tap in list(self._taps.values()):
                chunks = []
                while tap.chunks:
                    chunks.append(tap.chunks.popleft())
                if not chunks:
                    continue
                try:
                    sink(tap.label, b"".join(chunks), tap.samplerate)
                except Exception:  # the rest of the song is still scored
                    logging.exception(f"Could not score a moment of {tap.label}")

    def _close_all(self) -> None:
        with self._mics_lock:
            for device_id in list(self._active_mics.keys()):
                self.deactivate(device_id)

    def _activate_saved_mics(self) -> None:
        """Activate every enabled mic, first switching on any new USB mics."""
        settings = self.load_settings()
        if _auto_enable_new_mics(self._device_list, settings):
            self.save_settings(settings)

        for dev in self._device_list:
            label = dev["label"]
            saved = settings.get(label, {})
            if saved.get("enabled", False):
                volume = saved.get("volume", 1.0)
                if self.activate(dev["deviceId"], volume):
                    logging.info(f"Auto-activated saved mic: {label}")

    def _watch_hotplug(self) -> None:
        """Rescan when a device is added or removed, and check the mics for gaps."""
        last = _device_fingerprint()
        gaps_checked_at = time.monotonic()
        while self._watching:
            time.sleep(_HOTPLUG_POLL_SECONDS)
            checking = time.monotonic() - gaps_checked_at >= _GAP_CHECK_INTERVAL_S
            if checking:
                gaps_checked_at = time.monotonic()
                for device_id in list(self._active_mics):
                    self._start_gap_check(device_id)
            current = _device_fingerprint()
            if current is None or not self._watching:
                continue
            if current == last and not (checking and self._lost_a_mic()):
                continue
            last = current
            logging.info("Audio devices changed; rescanning microphones")
            self.rescan()
            self._events.emit("mic_devices_changed")

    def _lost_a_mic(self) -> bool:
        """Whether the sound system dropped a mic's passthrough: restarting it does."""
        ours = {mic.loopback_module_id for mic in self._active_mics.values()} - {None}
        modules = _pactl("list", "short", "modules") if ours else None
        if modules is None:
            return False
        return not ours <= {line.split("\t")[0] for line in modules.splitlines()}

    def _find_device(self, device_id: str) -> dict | None:
        """Find a device dict by its ID."""
        return self._device_index.get(device_id)

    def load_settings(self) -> dict:
        """Load and parse mic settings from preferences."""
        raw = self._preferences.get_or_default("mic_settings") or "{}"
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            logging.warning("mic_settings preference is malformed JSON; resetting")
            return {}

    def save_settings(self, settings: dict) -> None:
        """Persist mic settings to preferences."""
        self._preferences.set("mic_settings", json.dumps(settings))


def _echo_level(settings: dict) -> float:
    return float(settings.get("_echo", _DEFAULT_ECHO))


def _should_auto_enable(label: str) -> bool:
    """Whether a never-seen mic should switch itself on, judged by its name.

    For PortAudio, which reports nothing but a name. Karaoke and game mics
    present as USB audio; built-in laptop mics, webcams and headsets (USB
    too, but never sung into) stay off so they cannot feed back.
    """
    lowered = label.lower()
    return "usb" in lowered and not any(w in lowered for w in ("cam", "headset"))


def _auto_enable_new_mics(devices: list[dict], settings: dict) -> bool:
    """Enable USB mics with no saved state. Returns True if settings changed.

    The choice is saved, so switching a mic off later sticks.
    """
    changed = False
    for dev in devices:
        label = dev["label"]
        if label not in settings and dev.get("autoEnable", _should_auto_enable(label)):
            settings[label] = {"enabled": True, "volume": 1.0}
            logging.info(f"New USB mic detected, enabling: {label}")
            changed = True
    return changed


def _to_channels(samples: np.ndarray, channels: int) -> bytes:
    """Mono audio as int16, clipped at full scale and spread across the output channels."""
    clipped = np.clip(samples, -32768, 32767).astype(np.int16)
    return np.repeat(clipped, channels).tobytes()


def _close_streams(streams: list) -> None:
    for stream in streams:
        try:
            stream.stop()
            stream.close()
        except (sd.PortAudioError, OSError) as e:
            logging.warning(f"Error closing mic stream: {e}")


def _read_capture(tap: _Tap) -> None:
    """Collect a parec recording, as it comes, until it is stopped."""
    while chunk := tap.process.stdout.read1(_CAPTURE_SAMPLERATE // 10):
        tap.chunks.append(chunk)


def _record_second(source: str) -> np.ndarray:
    """A second of a pactl source's sound, as int16 samples; empty if it cannot be had."""
    command = [
        "parec",
        f"--device={source}",
        "--raw",
        "--format=s16le",
        f"--rate={_GAP_CHECK_SAMPLERATE}",
        "--channels=1",
        # Large, so that listening in does not itself shrink the sound card's buffer.
        "--latency-msec=100",
    ]
    try:
        with subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as process:
            # A sound system gone quiet sends nothing, and never ends it.
            with Watchdog(process, "parec", _GAP_CHECK_TIMEOUT_S):
                pcm = process.stdout.read(_GAP_CHECK_SAMPLERATE * 2)
            process.terminate()
    except OSError as e:
        logging.warning(f"Cannot check {source} for gaps: {e}")
        return np.empty(0, dtype=np.int16)
    return np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16)


def _has_buffer_gaps(samples: np.ndarray) -> bool:
    """Whether sound drops to pure silence once in every audio buffer.

    Buffers are a power of two long. Mains hum on a quiet mic is as regular, and
    a noise gate or a muted mic as silent, but none of them keeps that beat.
    """
    silent = np.concatenate(([False], samples == 0, [False]))
    edges = np.flatnonzero(np.diff(silent))
    starts, ends = edges[::2], edges[1::2]
    gaps = starts[ends - starts >= _MIN_GAP_SAMPLES]
    if len(gaps) < _MIN_GAPS:
        return False
    spacing = np.diff(gaps)
    typical = float(np.median(spacing))
    buffer = 2 ** round(np.log2(typical))
    regular = np.mean(np.abs(spacing - typical) <= 0.1 * typical)
    return abs(typical - buffer) <= 0.02 * buffer and bool(regular >= 0.8)


def _set_sink_input_volume(sink_input: str | None, volume: float) -> None:
    if sink_input is not None:
        _pactl("set-sink-input-volume", sink_input, f"{int(min(volume, _MAX_GAIN) * 100)}%")


def _device_fingerprint() -> tuple | None:
    """A cheap snapshot of the attached devices that changes on hot-plug.

    None where hot-plug cannot be watched (macOS: only a PortAudio re-init
    reveals new devices, and that would cut every open mic each poll).
    """
    if _HAS_PACTL:
        return _pactl_source_names()
    if _SOUNDDEVICE_AVAILABLE and is_windows():
        return _windows_device_counts()
    return None


def _windows_device_counts() -> tuple[int, int] | None:
    """Count of MME input and output devices, or None off Windows."""
    try:
        winmm = ctypes.windll.winmm  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return None
    return winmm.waveInGetNumDevs(), winmm.waveOutGetNumDevs()


def _preferred_hostapi() -> int | None:
    """WASAPI where present (Windows), else the default output's host API.

    PortAudio defaults to MME on Windows, whose buffering puts an audible
    echo between singing and hearing yourself; WASAPI shared mode does not.
    """
    try:
        for i, api in enumerate(sd.query_hostapis()):
            if "WASAPI" in api["name"] and api["default_output_device"] >= 0:
                return i
        return sd.query_devices(kind="output")["hostapi"]
    except (sd.PortAudioError, ValueError):
        return None


def _reinit_portaudio() -> None:
    """Force PortAudio to re-scan the system device list."""
    if not _SOUNDDEVICE_AVAILABLE:
        return
    try:
        sd._terminate()
        sd._initialize()
    except (sd.PortAudioError, OSError) as e:
        logging.warning(f"PortAudio re-init failed: {e}")


def _find_output_for_hostapi(hostapi_index: int) -> int | None:
    """Find the default output device on the given host API."""
    if not _SOUNDDEVICE_AVAILABLE:
        return None
    try:
        hostapi_info = sd.query_hostapis(hostapi_index)
        default_output = hostapi_info.get("default_output_device", -1)
        if default_output >= 0:
            return default_output
    except sd.PortAudioError:
        pass
    for i, dev in enumerate(sd.query_devices()):
        if dev["hostapi"] == hostapi_index and dev["max_output_channels"] > 0:
            return i
    return None
