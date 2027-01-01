"""Tests for SoundManager gating, auto-enable and the sounddevice passthrough."""

import os
import subprocess
import sys
import threading
import time
from array import array
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

from ganja.lib import sound_manager as sm
from ganja.lib.events import EventSystem
from ganja.lib.get_platform import is_windows
from ganja.lib.preference_manager import PreferenceManager

_REAL_PACTL = sm._pactl


@pytest.fixture(autouse=True)
def no_real_devices(monkeypatch):
    """Keep start() from watching, and helpers from calling, the host's real pactl."""
    monkeypatch.setattr(sm, "_device_fingerprint", lambda: None)
    monkeypatch.setattr(sm, "_pactl", lambda *args: None)


def _make_manager(tmp_path, enabled):
    preferences = PreferenceManager(config_file_path=str(tmp_path / "config.ini"))
    return sm.SoundManager(preferences=preferences, events=EventSystem(), enabled=enabled)


def test_unavailable_when_disabled_even_with_backend(tmp_path, monkeypatch):
    """available is False when the feature flag is off, regardless of backend."""
    monkeypatch.setattr(sm, "_HAS_PACTL", True)
    monkeypatch.setattr(sm, "_SOUNDDEVICE_AVAILABLE", True)

    manager = _make_manager(tmp_path, enabled=False)

    assert manager.available is False


def test_available_when_enabled_with_backend(tmp_path, monkeypatch):
    """available is True when enabled and a backend is present."""
    monkeypatch.setattr(sm, "_HAS_PACTL", True)
    monkeypatch.setattr(sm, "_SOUNDDEVICE_AVAILABLE", False)

    manager = _make_manager(tmp_path, enabled=True)

    assert manager.available is True


def test_unavailable_when_enabled_without_backend(tmp_path, monkeypatch):
    """available is False when enabled but no backend is present."""
    monkeypatch.setattr(sm, "_HAS_PACTL", False)
    monkeypatch.setattr(sm, "_SOUNDDEVICE_AVAILABLE", False)

    manager = _make_manager(tmp_path, enabled=True)

    assert manager.available is False


def test_activate_refused_when_disabled(tmp_path, monkeypatch):
    """activate() refuses to start a stream when the feature is disabled."""
    monkeypatch.setattr(sm, "_HAS_PACTL", False)
    monkeypatch.setattr(sm, "_SOUNDDEVICE_AVAILABLE", True)

    manager = _make_manager(tmp_path, enabled=False)

    assert manager.activate("0", 1.0) is False


def test_enumerate_empty_when_disabled(tmp_path, monkeypatch):
    """enumerate_devices() returns nothing when the feature is disabled."""
    monkeypatch.setattr(sm, "_HAS_PACTL", True)
    monkeypatch.setattr(sm, "_SOUNDDEVICE_AVAILABLE", True)

    manager = _make_manager(tmp_path, enabled=False)

    assert manager.enumerate_devices() == []


def test_start_noop_when_disabled(tmp_path, monkeypatch):
    """start() does not enumerate devices when the feature is disabled."""
    monkeypatch.setattr(sm, "_HAS_PACTL", True)
    monkeypatch.setattr(sm, "_SOUNDDEVICE_AVAILABLE", True)

    manager = _make_manager(tmp_path, enabled=False)
    called = False

    def fail():
        nonlocal called
        called = True
        return []

    monkeypatch.setattr(manager, "enumerate_devices", fail)
    manager.start()

    assert called is False


def test_start_reenables_a_saved_mic(tmp_path, monkeypatch):
    """An enabled mic comes back at startup, with nobody logged in.

    The mic is a server-side loopback restored by start(), long before any
    browser connects, so gating the socket handlers cannot reach it. A host
    who switched a mic on keeps it whether or not anyone has a session.
    """
    monkeypatch.setattr(sm, "_HAS_PACTL", True)
    monkeypatch.setattr(sm, "_SOUNDDEVICE_AVAILABLE", True)
    manager = _make_manager(tmp_path, enabled=True)

    device = {"label": "USB Mic", "deviceId": "3"}
    monkeypatch.setattr(manager, "enumerate_devices", lambda: manager._device_list)
    manager._device_list = [device]
    monkeypatch.setattr(
        manager, "load_settings", lambda: {"USB Mic": {"enabled": True, "volume": 0.6}}
    )
    activated = []
    monkeypatch.setattr(manager, "activate", lambda d, v: bool(activated.append((d, v))) or True)

    manager.start()

    assert activated == [("3", 0.6)]


def _start_with_devices(tmp_path, monkeypatch, devices, saved):
    """Run start() against a fake device list; return (manager, activated)."""
    monkeypatch.setattr(sm, "_HAS_PACTL", True)
    manager = _make_manager(tmp_path, enabled=True)
    manager.save_settings(saved)
    monkeypatch.setattr(manager, "enumerate_devices", lambda: manager._device_list)
    manager._device_list = devices
    activated = []
    monkeypatch.setattr(manager, "activate", lambda d, v: bool(activated.append((d, v))) or True)
    manager.start()
    return manager, activated


def test_start_auto_enables_a_new_usb_mic(tmp_path, monkeypatch):
    """A never-seen USB mic is switched on and remembered, so it just works."""
    devices = [{"label": "Microphone (USB Microphone)", "deviceId": "4"}]

    manager, activated = _start_with_devices(tmp_path, monkeypatch, devices, {})

    assert activated == [("4", 1.0)]
    assert manager.load_settings() == {
        "Microphone (USB Microphone)": {"enabled": True, "volume": 1.0}
    }


def test_start_leaves_builtin_and_webcam_mics_off(tmp_path, monkeypatch):
    """Mics nobody sings into stay off, so they cannot feed back through the speakers."""
    devices = [
        {"label": "Microphone Array (Realtek(R) Audio)", "deviceId": "1"},
        {"label": "Microphone (USB Webcam C270)", "deviceId": "2"},
    ]

    manager, activated = _start_with_devices(tmp_path, monkeypatch, devices, {})

    assert activated == []
    assert manager.load_settings() == {}


def test_start_respects_a_usb_mic_switched_off(tmp_path, monkeypatch):
    """Auto-enable applies only to unseen mics; a host's off switch sticks."""
    devices = [{"label": "Microphone (USB Microphone)", "deviceId": "4"}]
    saved = {"Microphone (USB Microphone)": {"enabled": False, "volume": 0.5}}

    _, activated = _start_with_devices(tmp_path, monkeypatch, devices, saved)

    assert activated == []


def test_rescan_closes_mics_before_reactivating(tmp_path, monkeypatch):
    """Device ids shift on replug, so every stream is closed and reopened by label."""
    devices = [{"label": "USB Mic", "deviceId": "7"}]
    manager, _ = _start_with_devices(
        tmp_path, monkeypatch, devices, {"USB Mic": {"enabled": True, "volume": 0.8}}
    )
    manager._active_mics["3"] = sm._ActiveMic(device_id="3", loopback_module_id=None)
    order = []
    monkeypatch.setattr(manager, "deactivate", lambda d: order.append(("close", d)))
    monkeypatch.setattr(manager, "activate", lambda d, v: bool(order.append(("open", d))) or True)

    result = manager.rescan()

    assert order == [("close", "3"), ("open", "7")]
    assert result == [{"deviceId": "7", "label": "USB Mic", "enabled": True, "volume": 0.8}]


def _pcm(*samples: int) -> bytes:
    return array("h", samples).tobytes()


def test_passthrough_carries_input_to_output():
    passthrough = sm._Passthrough(gain=0.5, out_channels=2, max_queued_blocks=4)
    out = bytearray(8)

    passthrough.on_input(_pcm(10, 20), 2, None, None)
    passthrough.on_output(out, 2, None, None)

    assert bytes(out) == _pcm(5, 5, 10, 10)


def test_passthrough_boosts_with_clipping():
    passthrough = sm._Passthrough(gain=2.0, out_channels=1, max_queued_blocks=4)
    out = bytearray(6)

    passthrough.on_input(_pcm(100, 30000, -30000), 3, None, None)
    passthrough.on_output(out, 3, None, None)

    assert bytes(out) == _pcm(200, 32767, -32768)


def test_passthrough_plays_silence_when_mic_falls_behind():
    passthrough = sm._Passthrough(gain=1.0, out_channels=1, max_queued_blocks=4)
    out = bytearray(6)

    passthrough.on_input(_pcm(7), 1, None, None)
    passthrough.on_output(out, 3, None, None)

    assert bytes(out) == _pcm(7, 0, 0)


def test_passthrough_drops_oldest_audio_when_mic_runs_ahead():
    """Bounded backlog keeps clock drift from building into ever-growing delay."""
    passthrough = sm._Passthrough(gain=1.0, out_channels=1, max_queued_blocks=2)
    out = bytearray(4)

    for sample in (1, 2, 3):
        passthrough.on_input(_pcm(sample), 1, None, None)
    passthrough.on_output(out, 2, None, None)

    assert bytes(out) == _pcm(2, 3)


def test_hotplug_rescans_and_announces_only_on_change(tmp_path, monkeypatch):
    """A steady device count costs nothing; a plug or unplug rescans once and tells browsers."""
    manager = _make_manager(tmp_path, enabled=True)
    counts = iter([(1, 1), (1, 1), (2, 1), (2, 1)])

    def next_counts():
        try:
            return next(counts)
        except StopIteration:
            manager._watching = False
            return (2, 1)

    monkeypatch.setattr(sm, "_device_fingerprint", next_counts)
    monkeypatch.setattr(sm.time, "sleep", lambda _: None)
    rescans = []
    monkeypatch.setattr(manager, "rescan", lambda: rescans.append(1))
    announced = []
    manager._events.on("mic_devices_changed", lambda: announced.append(1))

    manager._watching = True
    manager._watch_hotplug()

    assert rescans == [1]
    assert announced == [1]


def test_latency_change_keeps_watching_for_hotplug(tmp_path, monkeypatch):
    """Reopening mics to apply a setting must not end the hot-plug watcher."""
    monkeypatch.setattr(sm, "_HAS_PACTL", True)
    manager = _make_manager(tmp_path, enabled=True)
    manager._watching = True

    manager.set_latency_ms(50)

    assert manager._watching is True


_PACTL_SOURCES = """Source #60
\tName: alsa_output.usb-Topping_DX5-00.sink.monitor
\tDescription: Monitor of DX5 II Headphones
\tProperties:
\t\tdevice.bus = "usb"
Source #62
\tName: alsa_input.usb-Blue_Yeti-00.analog-stereo
\tDescription: Yeti Stereo Microphone Analog Stereo
\tProperties:
\t\tdevice.bus = "usb"
\t\tdevice.form_factor = "microphone"
Source #63
\tName: alsa_input.usb-Logitech_C920-02.analog-stereo
\tDescription: HD Pro Webcam C920 Analog Stereo
\tProperties:
\t\tdevice.bus = "usb"
\t\tdevice.form_factor = "webcam"
Source #64
\tName: alsa_input.pci-0000_00_1f.3.analog-stereo
\tDescription: Built-in Audio Analog Stereo
\tProperties:
\t\tdevice.bus = "pci"
Source #65
\tName: alsa_input.usb-Blue_Yeti-00.analog-stereo.echo-cancel
\tDescription: Yeti (echo cancelled)
"""


def test_pactl_sources_auto_enable_by_bus_not_name(monkeypatch):
    """PipeWire's labels rarely say USB, so its bus and form factor decide.

    Monitors and our own echo-cancel sources are not mics at all.
    """
    monkeypatch.setattr(sm, "_pactl", lambda *args: _PACTL_SOURCES)

    sources = {s["label"]: s["autoEnable"] for s in sm._pactl_list_sources()}

    assert sources == {
        "Yeti Stereo Microphone Analog Stereo": True,
        "HD Pro Webcam C920 Analog Stereo": False,
        "Built-in Audio Analog Stereo": False,
    }


def _two_alike(first: str, second: str) -> str:
    return "".join(
        f"Source #{number}\n\tName: {name}\n\tDescription: USB Karaoke Mic\n"
        for number, name in ((70, first), (71, second))
    )


@pytest.mark.parametrize("swapped", [False, True])
def test_two_of_the_same_mic_are_told_apart(tmp_path, monkeypatch, swapped):
    """And each keeps its name, whichever was plugged in first."""
    names = ["alsa_input.usb-Mic-00.mono", "alsa_input.usb-Mic-00.mono.2"]
    monkeypatch.setattr(sm, "_HAS_PACTL", True)
    listed = _two_alike(*(reversed(names) if swapped else names))
    monkeypatch.setattr(sm, "_pactl", lambda *args: listed)

    devices = _make_manager(tmp_path, enabled=True).enumerate_devices()

    assert {d["paSource"]: d["label"] for d in devices} == {
        names[0]: "USB Karaoke Mic",
        names[1]: "USB Karaoke Mic 2",
    }


def test_two_rescans_at_once_leave_one_loopback(tmp_path, monkeypatch):
    """The settings page's button can be pressed as a mic is plugged in."""
    loaded = set()

    def pactl(*args):
        time.sleep(0.005)  # Lets the other rescan in, as a real call does.
        if args[:2] == ("load-module", "module-loopback"):
            loaded.add(module := str(len(calls)))
            calls.append(module)
            return module
        if args[0] == "unload-module":
            loaded.discard(args[1])
        return _PACTL_SOURCES if args == ("list", "sources") else ""

    calls = []
    monkeypatch.setattr(sm, "_HAS_PACTL", True)
    monkeypatch.setattr(sm, "_pactl", pactl)
    monkeypatch.setattr(sm, "_find_sink_input", lambda mark: None)
    manager = _make_manager(tmp_path, enabled=True)
    monkeypatch.setattr(manager, "_apply_echo", lambda active: None)

    rescans = [threading.Thread(target=manager.rescan) for _ in range(2)]
    for rescan in rescans:
        rescan.start()
    for rescan in rescans:
        rescan.join()

    assert len(calls) == 2 and loaded == {
        mic.loopback_module_id for mic in manager._active_mics.values()
    }


def test_pactl_source_names_ignore_our_own_sources(monkeypatch):
    """Loading echo-cancel adds a source; that must not read as a hot-plug and loop."""
    short = (
        "62\talsa_input.usb-Yeti\tPipeWire\ts16le 2ch 48000Hz\tRUNNING\n"
        "65\talsa_input.usb-Yeti.echo-cancel\tPipeWire\ts16le 2ch 48000Hz\tRUNNING\n"
        "60\talsa_output.usb-DX5.monitor\tPipeWire\ts32le 2ch 48000Hz\tIDLE\n"
    )
    monkeypatch.setattr(sm, "_pactl", lambda *args: short)

    assert sm._pactl_source_names() == ("alsa_input.usb-Yeti",)


@pytest.mark.parametrize(
    "server, expected",
    [
        (
            "Server Name: PulseAudio (on PipeWire 1.6.12)",
            [
                "latency_msec=1",
                "source_output_properties=node.latency=320/48000",
                "sink_input_properties=node.latency=320/48000",
            ],
        ),
        ("Server Name: pulseaudio", ["latency_msec=20"]),
    ],
)
def test_loopback_latency_sizes_the_buffer_on_pipewire(server, expected, monkeypatch):
    """PipeWire: the setting is the buffer, without the same delay again on top."""
    monkeypatch.setattr(sm, "_pactl", lambda *args: server)

    assert sm._loopback_latency_args(20) == expected


def test_pactl_volume_sets_the_loopback_not_the_system_mic(tmp_path, monkeypatch):
    """The mic slider changes what Ganja plays, not the mic level other apps record."""
    monkeypatch.setattr(sm, "_HAS_PACTL", True)
    sink_inputs = "Sink Input #300\n\tDriver: PipeWire\n\tOwner Module: 42\n"
    calls = []

    def fake_pactl(*args):
        calls.append(args)
        return {"load-module": "42\n", "list": sink_inputs}.get(args[0], "")

    monkeypatch.setattr(sm, "_pactl", fake_pactl)
    manager = _make_manager(tmp_path, enabled=True)
    manager._device_list = [{"deviceId": "62", "label": "Yeti", "paSource": "yeti"}]
    manager._device_index = {"62": manager._device_list[0]}

    assert manager.activate("62", 1.5)
    manager.update_volume("62", 0.5)

    volume_calls = [c for c in calls if "volume" in c[0]]
    assert volume_calls == [
        ("set-sink-input-volume", "300", "150%"),
        ("set-sink-input-volume", "300", "50%"),
    ]


class _FakeThread:
    started: list = []

    def __init__(self, target, args=(), daemon=None):
        self.target, self.args = target, args

    def start(self):
        _FakeThread.started.append(self)


@pytest.fixture
def capturing(tmp_path, monkeypatch):
    """A manager with mic passthrough available and background threads held back."""
    monkeypatch.setattr(sm, "_HAS_PACTL", True)
    _FakeThread.started = []
    monkeypatch.setattr(sm.threading, "Thread", _FakeThread)
    return _make_manager(tmp_path, enabled=True)


def _deliver_once(manager, monkeypatch):
    """Run the capture delivery loop for a single batch."""
    monkeypatch.setattr(sm.time, "sleep", lambda _: setattr(manager, "_capture_generation", -1))
    deliver = next(t for t in _FakeThread.started if t.target == manager._deliver_capture)
    deliver.target(*deliver.args)


def test_capture_copies_a_streamed_mic_to_the_score_keeper(capturing, monkeypatch):
    """Windows/macOS: the passthrough's own input is copied, no second recording."""
    passthrough = sm._Passthrough(gain=1.0, out_channels=2, max_queued_blocks=4)
    capturing._active_mics["5"] = sm._ActiveMic(
        device_id="5",
        loopback_module_id=None,
        passthrough=passthrough,
        label="USB Mic",
        samplerate=48000,
    )
    received = []

    capturing.set_capture(lambda *args: received.append(args))
    passthrough.on_input(_pcm(1, 2), 2, None, None)
    passthrough.on_input(_pcm(3), 1, None, None)
    _deliver_once(capturing, monkeypatch)

    assert received == [("USB Mic", _pcm(1, 2, 3), 48000)]


def test_capture_records_a_pactl_mic_from_its_loopback_source(capturing, monkeypatch):
    """Linux: parec records the source the loopback plays, echo-cancelled if that is on."""
    launched = []

    class FakeProcess:
        def __init__(self, cmd, **kwargs):
            launched.append(cmd)
            self.terminated = False

        def terminate(self):
            self.terminated = True

        def wait(self, timeout):
            return 0

    monkeypatch.setattr(sm.subprocess, "Popen", FakeProcess)
    capturing._active_mics["62"] = sm._ActiveMic(
        device_id="62", loopback_module_id="42", label="Yeti", capture_source="yeti.echo-cancel"
    )

    capturing.set_capture(lambda *args: None)
    process = capturing._taps["62"].process
    capturing.set_capture(None)

    assert launched == [
        [
            "parec",
            "--device=yeti.echo-cancel",
            "--raw",
            "--format=s16le",
            "--rate=48000",
            "--channels=1",
            "--latency-msec=10",
        ]
    ]
    assert process.terminated and capturing._taps == {}


def test_a_mic_plugged_in_mid_song_joins_the_capture(capturing, monkeypatch):
    capturing.set_capture(lambda *args: None)
    passthrough = sm._Passthrough(gain=1.0, out_channels=1, max_queued_blocks=4)

    def plug_in(device_id, volume, **settings):
        capturing._active_mics[device_id] = sm._ActiveMic(
            device_id=device_id, loopback_module_id=None, passthrough=passthrough, label="New"
        )
        return True

    monkeypatch.setattr(capturing, "_activate_pactl", plug_in)
    capturing.activate("9", 1.0)

    assert passthrough.tap is not None
    capturing.deactivate("9")
    assert passthrough.tap is None and capturing._taps == {}


def test_an_error_while_scoring_does_not_end_the_scoring(capturing, monkeypatch):
    passthrough = sm._Passthrough(gain=1.0, out_channels=1, max_queued_blocks=4)
    capturing._active_mics["5"] = sm._ActiveMic(
        device_id="5", loopback_module_id=None, passthrough=passthrough, label="USB Mic"
    )
    received = []

    def sink(label, pcm, samplerate):
        received.append(pcm)
        if len(received) == 1:
            raise ValueError("bad moment")
        capturing._capture_generation = -1

    capturing.set_capture(sink)
    monkeypatch.setattr(
        sm.time, "sleep", lambda _: passthrough.on_input(_pcm(len(received)), 1, None, None)
    )
    deliver = next(t for t in _FakeThread.started if t.target == capturing._deliver_capture)
    deliver.target(*deliver.args)

    assert received == [_pcm(0), _pcm(1)]


def test_capture_is_a_no_op_without_mic_support(tmp_path, monkeypatch):
    _FakeThread.started = []
    monkeypatch.setattr(sm.threading, "Thread", _FakeThread)
    manager = _make_manager(tmp_path, enabled=False)

    manager.set_capture(lambda *args: None)

    assert _FakeThread.started == []


def _second_of_mic(kind):
    rng = np.random.default_rng(1)
    t = np.arange(48000)
    room = np.round(rng.normal(0, 6, 48000))
    voice = np.round(3000 * np.sin(2 * np.pi * 220 * t / 48000) + room)
    chopped = t % 256 < 105
    return {
        "room": room,
        "voice": voice,
        "muted": np.zeros(48000),
        "hum": np.round(0.8 * np.sin(2 * np.pi * 60 * t / 48000)),
        "gapped room": np.where(chopped, 0, room),
        "gapped voice": np.where(chopped, 0, voice),
        "gapped large buffer": np.where(t % 1024 < 105, 0, voice),
    }[kind].astype(np.int16)


@pytest.mark.parametrize(
    "kind, gapped",
    [
        ("room", False),
        ("voice", False),
        ("muted", False),
        ("hum", False),
        ("gapped room", True),
        ("gapped voice", True),
        ("gapped large buffer", True),
    ],
)
def test_buffer_gaps_are_told_from_quiet(kind, gapped):
    assert sm._has_buffer_gaps(_second_of_mic(kind)) is gapped


@pytest.fixture
def gappy(capturing, monkeypatch):
    """A saved, active pactl mic, with pauses skipped and its (de)activations logged."""
    monkeypatch.setattr(sm.time, "sleep", lambda _: None)
    capturing._watching = True
    capturing.save_settings({"Yeti": {"enabled": True, "volume": 1.5}})
    capturing.log = []

    def connect(device_id, volume, **settings):
        capturing.log.append(("on", volume))
        capturing._active_mics[device_id] = sm._ActiveMic(
            device_id=device_id, loopback_module_id="42", label="Yeti", capture_source="yeti"
        )
        return True

    monkeypatch.setattr(capturing, "_activate_pactl", connect)
    capturing.activate("62", 1.5)
    return capturing


def _run_gap_check(manager):
    checks = [t for t in _FakeThread.started if t.target == manager._check_for_gaps]
    assert len(checks) == 1
    checks[0].target(*checks[0].args)


def test_a_mic_with_gaps_is_reconnected_until_it_is_clean(gappy, monkeypatch):
    heard = iter(["gapped voice", "gapped voice", "voice"])
    monkeypatch.setattr(sm, "_record_second", lambda source: _second_of_mic(next(heard)))

    _run_gap_check(gappy)

    assert gappy.log == [("on", 1.5)] * 3
    assert "62" in gappy._active_mics and not gappy._gap_checks


def test_reconnecting_gives_up_on_a_mic_that_stays_gapped(gappy, monkeypatch):
    """It is left on, with one warning, until the next song."""
    monkeypatch.setattr(sm, "_record_second", lambda source: _second_of_mic("gapped voice"))
    warnings = []
    gappy._events.on("notification", lambda message, category: warnings.append(category))

    _run_gap_check(gappy)
    gappy._check_for_gaps("62")

    assert len(gappy.log) == 1 + sm._MAX_RECONNECTS
    assert "62" in gappy._active_mics
    assert warnings == ["warning"]

    gappy.set_capture(lambda *args: None)
    assert gappy._reconnects == {}


def test_mics_are_checked_for_gaps_while_running(gappy, monkeypatch):
    _FakeThread.started = []
    gappy._gap_checks.clear()
    ticks = iter([0, 10, 31, 31])
    monkeypatch.setattr(sm.time, "monotonic", lambda: next(ticks))
    polls = iter([True, False])

    def poll(_):
        gappy._watching = next(polls)

    monkeypatch.setattr(sm.time, "sleep", poll)
    gappy._watch_hotplug()

    assert [t.target for t in _FakeThread.started] == [gappy._check_for_gaps]


def test_closing_ganja_mid_reconnect_leaves_the_mic_off(gappy, monkeypatch):
    monkeypatch.setattr(sm, "_record_second", lambda source: _second_of_mic("gapped voice"))
    deactivate = gappy.deactivate

    def close(device_id):
        deactivate(device_id)
        gappy._watching = False

    monkeypatch.setattr(gappy, "deactivate", close)

    _run_gap_check(gappy)

    assert gappy._active_mics == {} and len(gappy.log) == 1


def _program(tmp_path, monkeypatch, name, script):
    """Put a stand-in for a program first on the path."""
    program = tmp_path / name
    program.write_text(f"#!/bin/sh\n{script}\n")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)


@pytest.mark.skipif(is_windows(), reason="stands in for a Linux program")
def test_a_recorder_that_sends_nothing_does_not_hold_up_the_gap_check(tmp_path, monkeypatch):
    _program(tmp_path, monkeypatch, "parec", "exec sleep 60")
    # In a program of its own, with gevent patched in as in the app.
    check = """
from gevent import monkey; monkey.patch_all()
from ganja.lib import sound_manager as sm
sm._GAP_CHECK_TIMEOUT_S = 0.2
print(len(sm._record_second("yeti")))
"""
    done = subprocess.run(
        [sys.executable, "-c", check], capture_output=True, text=True, timeout=30, check=True
    )
    assert done.stdout == "0\n"


@pytest.mark.skipif(is_windows(), reason="stands in for a Linux program")
def test_pactl_is_asked_in_english(tmp_path, monkeypatch):
    """It is translated: a German one lists "Quelle #62", which is no mic to us."""
    _program(tmp_path, monkeypatch, "pactl", 'echo "$LC_ALL $LANGUAGE"')
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    monkeypatch.setenv("LANGUAGE", "de")

    assert _REAL_PACTL("list", "sources") == "C.UTF-8 C\n"


@pytest.mark.parametrize("modules, lost", [("41\tmodule-loopback\t\n", False), ("", True)])
def test_a_restarted_sound_system_is_noticed(tmp_path, monkeypatch, modules, lost):
    manager = _make_manager(tmp_path, enabled=True)
    manager._active_mics["62"] = sm._ActiveMic(device_id="62", loopback_module_id="41")
    monkeypatch.setattr(sm, "_pactl", lambda *args: modules)

    assert manager._lost_a_mic() is lost


class _FakeSoundDevice:
    """A Windows PC: a mic and speakers under both the old MME and WASAPI."""

    class PortAudioError(Exception):
        pass

    APIS = [
        {"name": "MME", "default_output_device": 2},
        {"name": "Windows WASAPI", "default_output_device": 4},
    ]
    DEVICES = [
        {"name": "Microsoft Sound Mapper - Input", "hostapi": 0, "max_input_channels": 2},
        {"name": "Yeti", "hostapi": 0, "max_input_channels": 2},
        {"name": "Speakers", "hostapi": 0, "max_output_channels": 2},
        {"name": "Yeti Stereo Microphone", "hostapi": 1, "max_input_channels": 2},
        {"name": "Speakers (Realtek)", "hostapi": 1, "max_output_channels": 8},
    ]

    def __init__(self):
        self.streams = []
        self.refuse_output = False

    def query_devices(self, index=None, kind=None):
        blank = {"max_input_channels": 0, "max_output_channels": 0, "default_samplerate": 48000.0}
        devices = [blank | device for device in self.DEVICES]
        return devices if index is None else devices[index]

    def query_hostapis(self, index=None):
        return self.APIS if index is None else self.APIS[index]

    def WasapiSettings(self, auto_convert):
        return {"auto_convert": auto_convert}

    def _stream(self, **options):
        stream = SimpleNamespace(options=options, start=MagicMock(), stop=MagicMock())
        stream.close = MagicMock()
        self.streams.append(stream)
        return stream

    RawInputStream = _stream

    def RawOutputStream(self, **options):
        if self.refuse_output:
            raise self.PortAudioError("in use")
        return self._stream(**options)

    def _terminate(self):
        pass

    _initialize = _terminate


@pytest.fixture
def windows_mics(tmp_path, monkeypatch):
    """A manager on that PC, and the PC."""
    pc = _FakeSoundDevice()
    monkeypatch.setattr(sm, "_HAS_PACTL", False)
    monkeypatch.setattr(sm, "_SOUNDDEVICE_AVAILABLE", True)
    monkeypatch.setattr(sm, "sd", pc, raising=False)
    manager = _make_manager(tmp_path, enabled=True)
    monkeypatch.setattr(manager, "_start_gap_check", lambda device_id: None)
    return manager, pc


def test_windows_lists_each_mic_once_under_the_quicker_api(windows_mics):
    manager, _pc = windows_mics

    assert manager.enumerate_devices() == [{"deviceId": "3", "label": "Yeti Stereo Microphone"}]


def test_a_windows_mic_is_carried_to_the_speakers_of_its_api(windows_mics):
    manager, pc = windows_mics
    manager.enumerate_devices()

    assert manager.activate("3", 0.8)

    mic, speakers = (stream.options for stream in pc.streams)
    assert (mic["device"], mic["channels"]) == (3, 1)
    assert (speakers["device"], speakers["channels"]) == (4, 2)
    assert mic["samplerate"] == speakers["samplerate"] == 48000
    assert mic["extra_settings"] == {"auto_convert": True}
    assert all(stream.start.called for stream in pc.streams)


def test_a_mic_whose_speakers_are_refused_is_closed_again(windows_mics):
    manager, pc = windows_mics
    manager.enumerate_devices()
    pc.refuse_output = True

    assert not manager.activate("3", 0.8)

    (mic,) = pc.streams
    mic.close.assert_called_once()
    assert manager._active_mics == {}


def test_a_new_latency_reopens_the_mic_at_the_volume_it_had(windows_mics):
    manager, pc = windows_mics
    manager.enumerate_devices()
    manager.activate("3", 0.8)
    manager.update_volume("3", 0.4)

    manager.set_latency_ms(50)

    assert [stream.close.called for stream in pc.streams] == [True, True, False, False]
    assert pc.streams[-1].options["latency"] == 0.05
    assert manager._active_mics["3"].passthrough.gain == 0.4


@pytest.mark.parametrize("supported", [True, False])
def test_echo_cancelling_goes_between_the_mic_and_the_speakers(tmp_path, monkeypatch, supported):
    """And without it the mic is still heard."""
    asked = []

    def pactl(*args):
        asked.append(args)
        if "module-echo-cancel" in args:
            return "7\n" if supported else None
        return "8\n" if args[0] == "load-module" else ""

    monkeypatch.setattr(sm, "_HAS_PACTL", True)
    monkeypatch.setattr(sm, "_pactl", pactl)
    monkeypatch.setattr(sm, "_find_sink_input", lambda mark: "9")
    manager = _make_manager(tmp_path, enabled=True)
    monkeypatch.setattr(manager, "_start_gap_check", lambda device_id: None)
    manager._device_index = {"1": {"deviceId": "1", "label": "Yeti", "paSource": "yeti"}}
    manager.set_echo_cancel(True)

    assert manager.activate("1", 1.0)

    (loopback,) = (args for args in asked if "module-loopback" in args)
    assert loopback[2] == ("source=yeti.echo-cancel" if supported else "source=yeti")
    manager.deactivate("1")
    unloaded = [args[1] for args in asked if args[0] == "unload-module"]
    assert unloaded == (["8", "7"] if supported else ["8"])


@pytest.fixture
def echoing(tmp_path, monkeypatch):
    """A manager on PipeWire with one mic, the pactl calls it made, and its echoes."""
    calls = []
    echoes = []

    def pactl(*args):
        calls.append(args)
        return {"info": "Server Name: PulseAudio (on PipeWire 1.6)", "load-module": "42\n"}.get(
            args[0], ""
        )

    class FakeEcho:
        available = staticmethod(lambda: True)

        def __init__(self, source, name):
            self.source, self.name, self.playing = source, name, None
            echoes.append(self)

        def start(self):
            self.playing = True

        def stop(self):
            self.playing = False

    monkeypatch.setattr(sm, "_HAS_PACTL", True)
    monkeypatch.setattr(sm, "_pactl", pactl)
    monkeypatch.setattr(sm, "PipeWireEcho", FakeEcho)
    monkeypatch.setattr(
        sm, "_find_sink_input", lambda mark: "echo" if "ganja-echo" in mark else "voice"
    )
    manager = _make_manager(tmp_path, enabled=True)
    monkeypatch.setattr(manager, "_start_gap_check", lambda device_id: None)
    manager._device_index = {"1": {"deviceId": "1", "label": "Yeti", "paSource": "yeti"}}
    volumes = lambda: [c[1:] for c in calls if c[0] == "set-sink-input-volume"]
    return manager, echoes, volumes


def test_a_mic_has_a_little_echo_that_follows_its_volume(echoing):
    manager, _echoes, volumes = echoing
    manager.activate("1", 1.0)
    manager.update_volume("1", 0.6)

    assert volumes() == [("voice", "100%"), ("echo", "50%"), ("voice", "60%"), ("echo", "30%")]


def test_changing_the_echo_leaves_the_voice_alone(echoing):
    manager, echoes, volumes = echoing
    manager.activate("1", 1.0)
    before = len(volumes())

    assert manager.set_echo(0.8)["echo"] == 0.8
    assert volumes()[before:] == [("echo", "80%")]
    manager.set_echo(0)
    assert [echo.playing for echo in echoes] == [False]
    manager.set_echo(0.2)
    assert [echo.playing for echo in echoes] == [False, True]


def test_the_echo_moved_from_two_phones_at_once_is_still_one(echoing, monkeypatch):
    manager, echoes, _volumes = echoing
    manager.set_echo(0)
    manager.activate("1", 1.0)
    monkeypatch.setattr(sm, "_on_pipewire", lambda: time.sleep(0.02) or True)

    phones = [threading.Thread(target=manager.set_echo, args=(level,)) for level in (0.5, 0.7)]
    for phone in phones:
        phone.start()
    for phone in phones:
        phone.join()

    assert [echo.playing for echo in echoes] == [True]


def test_the_echo_goes_with_its_mic(echoing):
    manager, echoes, _volumes = echoing
    manager.activate("1", 1.0)
    manager.deactivate("1")

    assert [echo.playing for echo in echoes] == [False]


def test_plain_pulseaudio_has_no_echo_to_offer(echoing, monkeypatch):
    manager, echoes, _volumes = echoing
    monkeypatch.setattr(sm, "_on_pipewire", lambda: False)

    assert manager.activate("1", 1.0)
    assert echoes == [] and manager.get_mic_settings_state()["echo"] is None


def test_a_windows_mic_repeats_in_the_speakers_but_not_to_the_score(windows_mics):
    manager, _pc = windows_mics
    manager.enumerate_devices()
    manager.set_echo(1.0)
    manager.activate("3", 1.0)
    passthrough = manager._active_mics["3"].passthrough
    passthrough.tap = scored = []
    block = np.zeros(240, dtype=np.int16)
    played = []
    for i in range(200):  # a second, with a clap at its start
        block[:] = 8000 if i == 0 else 0
        passthrough.on_input(block.tobytes(), 240, None, None)
        out = bytearray(240 * 4)
        passthrough.on_output(out, 240, None, None)
        played.append(np.abs(np.frombuffer(out, dtype=np.int16)).max())

    heard = [i for i, level in enumerate(played) if level > 1000]
    assert heard[0] == 0 and heard[1] == 34  # 170 ms on
    assert played[0] == 8000 and 8000 > played[34] > played[68] > played[102]
    assert sum(np.frombuffer(chunk, dtype=np.int16).any() for chunk in scored) == 1
