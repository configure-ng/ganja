"""Tests for the model workers' own code, with the models (the AI add-on) faked."""

import json
import threading
import wave
from contextlib import nullcontext
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

from ganja.pipeline.config import DEREVERB_MODEL, SEPARATION_MODEL, WhisperConfig
from ganja.pipeline.workers import calls, graphics_card, stem_worker, whisper_worker
from ganja.pipeline.workers.graphics_card import pick_device
from ganja.pipeline.workers.protocol import Cancelled


def _wav(path, samples, rate=16000):
    with wave.Wave_write(str(path)) as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "NONE"))
        wav.writeframes((np.asarray(samples) * 32767).astype("<i2").tobytes())
    return str(path)


def _sine(hz, seconds=2.0, level=0.5, rate=16000):
    return level * np.sin(2 * np.pi * hz * np.arange(int(rate * seconds)) / rate)


# --- What the models run on ---


def _torch(*compute_units):
    """PyTorch, seeing graphics cards of these sizes."""
    torch = MagicMock()
    torch.device = str
    torch.cuda.is_available.return_value = bool(compute_units)
    torch.cuda.device_count.return_value = len(compute_units)
    torch.cuda.get_device_properties.side_effect = [
        SimpleNamespace(multi_processor_count=n) for n in compute_units
    ]
    return torch


def test_a_graphics_card_goes_before_the_processors_own_graphics():
    torch = _torch(2, 28)

    assert pick_device(torch) == "cuda"
    torch.cuda.set_device.assert_called_once_with(1)


def test_without_a_graphics_card_the_models_run_on_the_processor():
    torch = _torch()

    assert pick_device(torch) == "cpu"
    torch.cuda.set_device.assert_not_called()


# --- The stem worker ---


@pytest.mark.parametrize(
    "outputs, vocals",
    [
        (["song_(vocals)_x.wav", "song_(other)_x.wav"], 0),
        (["song_(Instrumental).wav", "song_(Vocals).wav"], 1),
        # De-reverbed vocals carry "(Vocals)" in both names.
        (["song_(Vocals)_(Reverb).wav", "song_(Vocals)_(Noreverb).wav"], 1),
    ],
)
def test_stems_are_told_apart_by_name(outputs, vocals):
    stems = stem_worker._identify_stems(outputs)

    assert stems == {"vocals": outputs[vocals], "rest": outputs[1 - vocals]}


def test_stems_that_cannot_be_told_apart_are_refused():
    with pytest.raises(RuntimeError, match="tell the stems apart"):
        stem_worker._identify_stems(["a.wav", "b.wav"])


@pytest.fixture
def audio(monkeypatch):
    """Recordings by path, in place of decoding files."""
    recordings = {}
    monkeypatch.setattr(stem_worker, "load_mono", lambda path: recordings[path])
    monkeypatch.setattr(stem_worker, "_free", lambda device: None)
    return recordings


class _Separator:
    """A separator state whose model runs its pre-hooks, as PyTorch's would."""

    def __init__(self):
        self.device = None
        self.used = []
        self.hooks = []
        handle = SimpleNamespace(remove=self.hooks.clear)
        run = SimpleNamespace(
            register_forward_pre_hook=lambda hook: (self.hooks.append(hook), handle)[1]
        )
        self.separator = MagicMock()
        self.separator.model_instance.model_run = run
        self.separator.separate.side_effect = self._separate

    def use_model(self, name):
        self.used.append(name)

    def _separate(self, wav):
        try:
            for hook in self.hooks:
                hook(None, None)
        except Cancelled:
            return []  # the real one swallows errors
        return ["song_(vocals).wav", "song_(other).wav"]


def test_separating_measures_how_quiet_the_vocals_are(audio):
    audio["/out/song_(vocals).wav"] = _sine(440, level=0.05)
    audio["/out/song_(other).wav"] = _sine(220, level=0.5)

    result = stem_worker.separate(_Separator(), "in.wav", "/out", "model", threading.Event())

    assert result["vocals"] == "/out/song_(vocals).wav"
    assert result["vocals_db"] == pytest.approx(-20.0, abs=0.2)


def test_separating_can_be_cancelled(audio):
    cancel = threading.Event()
    cancel.set()
    state = _Separator()

    with pytest.raises(Cancelled):
        stem_worker.separate(state, "in.wav", "/out", "model", cancel)
    assert state.hooks == []


@pytest.mark.parametrize("model", [None, DEREVERB_MODEL])
def test_songs_are_separated_with_the_model_asked_for(audio, model):
    audio["/out/song_(vocals).wav"] = audio["/out/song_(other).wav"] = _sine(440)
    state = _Separator()
    job = {"op": "separate", "wav": "in.wav", "out_dir": "/out", "model": model}

    stem_worker._handle(state, job, threading.Event())

    assert state.used == [model or SEPARATION_MODEL]


class _Tensor(np.ndarray):
    """A NumPy array with the little of a PyTorch tensor's interface used."""

    def unsqueeze(self, axis):
        return np.expand_dims(self, axis).view(_Tensor)

    def squeeze(self, axis):
        return np.squeeze(np.asarray(self), axis).view(_Tensor)

    def cpu(self):
        return self

    def numpy(self):
        return np.asarray(self)


def _heard(notes, sure=0.9):
    """CREPE's answer: each frame's likelihoods, a peak at the note sung."""
    distance = stem_worker._BIN_NOTES[None] - np.array(notes, dtype=float)[:, None]
    return (sure * np.exp(-0.5 * (distance / 0.3) ** 2)).astype(np.float32)


def test_pitch_is_read_between_crepes_bins():
    midi, confidence = stem_worker.pitch_from_likelihoods(_heard([69.0, 57.54, 80.33]))

    assert midi == pytest.approx([69.0, 57.54, 80.33], abs=0.02)
    assert confidence == pytest.approx([0.9] * 3, abs=0.05)


def test_pitches_no_voice_sings_are_not_heard():
    likelihoods = _heard([92.0]) + _heard([60.0], sure=0.5)

    midi, confidence = stem_worker.pitch_from_likelihoods(likelihoods)

    assert midi[0] == pytest.approx(60.0, abs=0.05) and confidence[0] < 0.6


@pytest.mark.parametrize("tuning", [0.0, 0.3, -0.45])
def test_the_recordings_tuning_is_heard_from_held_notes(tuning):
    rng = np.random.default_rng(0)
    midi = np.repeat([60, 62, 64, 60, 67], 50) + tuning + rng.normal(0, 0.02, 250)

    heard = stem_worker.estimate_tuning(midi, np.full(250, 0.9), np.zeros(1))

    assert heard == pytest.approx(tuning, abs=0.03)


def test_vocals_become_the_notes_sung(monkeypatch, audio):
    fade = np.minimum(1, np.arange(32000, 0, -1) / 1600).astype(np.float32)
    audio["v.wav"] = np.concatenate(
        [_sine(440) * fade, np.zeros(8000, np.float32), _sine(523.25) * fade]
    )
    hop = 160

    def track(vocals, wanted, device, cancel):
        # Only what can be heard is worth the pitch model's time.
        assert wanted[50] and not wanted[225]
        at = np.arange(1 + len(vocals) // hop) * hop / 16000
        sung = (at < 2.0) | (at >= 2.5)
        return _heard(np.where(at < 2.25, 69.0, 72.0)) * sung[:, None]

    monkeypatch.setattr(stem_worker, "track_pitch", track)

    sung = stem_worker._handle(
        SimpleNamespace(device=SimpleNamespace(type="cpu")),
        {"op": "notes", "vocals": "v.wav"},
        None,
    )
    rows = sung["notes"]

    assert [pitch for _, _, pitch in rows] == [69.0, 72.0]
    assert rows[1][0] == pytest.approx(2.5, abs=0.05)
    assert sung["free"] == []


def test_harmonies_the_tracker_jumps_about_in_have_notes(monkeypatch, audio):
    """Bohemian Rhapsody's choirs: three voices at once, the tracker hearing now
    one, now another, sure of none, were charted as if nobody sang."""
    pytest.importorskip("librosa", reason="librosa is only in the AI add-on")
    chord = [62.0, 65.0, 69.0]
    audio["v.wav"] = sum(_sine(440 * 2 ** ((note - 69) / 12)) for note in chord)[:32000]

    def track(vocals, wanted, device, cancel):
        turns = np.random.default_rng(1).integers(0, 3, len(wanted))
        return _heard(np.array(chord)[turns], sure=0.4)

    monkeypatch.setattr(stem_worker, "track_pitch", track)

    notes, _ = stem_worker.sung_notes(audio["v.wav"], None, threading.Event())

    assert sum(n.length for n in notes) > 1.8
    # One voice is followed, not each in turn.
    assert len(notes) <= 3 and {round(n.pitch) for n in notes} <= {62, 65, 69}


def test_silent_vocals_have_no_notes():
    silence = np.zeros(16000, np.float32)

    assert stem_worker.sung_notes(silence, None, threading.Event()) == ([], [])


# --- The Whisper worker ---


def _result(*segments):
    """A stable-ts result from [(word, start, end), ...] segments."""
    return SimpleNamespace(
        segments=[
            SimpleNamespace(
                text=" ".join(w for w, _, _ in words),
                words=[
                    SimpleNamespace(word=f" {w}", start=s, end=e, probability=0.5)
                    for w, s, e in words
                ],
            )
            for words in segments
        ],
        regroup=lambda how: None,
    )


@pytest.fixture
def whisper(monkeypatch):
    monkeypatch.setattr(whisper_worker, "_end_job", lambda: None)
    monkeypatch.setattr(whisper_worker, "_half_precision", lambda model: nullcontext())
    state = whisper_worker._State.__new__(whisper_worker._State)
    state.config = WhisperConfig()
    state.device = "cpu"
    state.model = MagicMock()
    state.weights = {"encoder.conv1.weight": "as loaded"}
    state.model.refine.side_effect = lambda audio, result, **kwargs: result
    return state


HEARD = _result([("hello", 1.0, 1.5), ("world", 1.5, 2.0)], [])


def _job(whisper, op, **params):
    job = {"op": op, "audio": "v.wav", "language": "en", **params}
    return whisper_worker._handle(whisper, job, threading.Event())


def test_lyrics_are_aligned_then_refined(whisper):
    whisper.model.align.return_value = HEARD

    words = _job(whisper, "align", text="hello world")

    assert words[0] == {"word": "hello", "start": 1.0, "end": 1.5, "probability": 0.5}
    whisper.model.refine.assert_called_once()
    # None leaves stable-ts's own default.
    assert "failure_threshold" not in whisper.model.align.call_args.kwargs


def test_lyrics_none_of_which_could_be_placed_have_no_words(whisper):
    """stable-ts then trips over having no result; the song goes by what is heard."""

    def align(audio, text, language, **kwargs):
        None.language = language

    whisper.model.align.side_effect = align

    assert _job(whisper, "align", text="hello world") == []
    whisper.model.refine.assert_not_called()


def test_each_job_starts_from_the_weights_as_loaded(whisper):
    """Weights damaged on the card must not be taken back for the next song."""
    whisper.model.transcribe.side_effect = RuntimeError("the card failed")

    with pytest.raises(RuntimeError):
        _job(whisper, "transcribe")

    whisper.model.load_state_dict.assert_called_once_with(whisper.weights, assign=True)


@pytest.mark.parametrize("build, shares", [("2.14.1+rocm7.2", False), ("2.14.1+cu128", True)])
def test_amd_cards_are_spared_the_memory_setting_that_garbles_models(monkeypatch, build, shares):
    monkeypatch.setattr(graphics_card, "version", lambda package: build)
    monkeypatch.setattr(graphics_card.os, "environ", environ := {})

    graphics_card.share_memory()

    assert ("PYTORCH_CUDA_ALLOC_CONF" in environ) is shares


def _failing_refine(whisper, monkeypatch, error):
    monkeypatch.setattr(whisper_worker, "_fatal_errors", lambda: (MemoryError,))
    whisper.model.align.return_value = HEARD
    whisper.model.refine.side_effect = error


def test_words_keep_their_timings_when_refining_them_fails(whisper, monkeypatch):
    """Dust in the Wind: words piled up at one instant left two samples to refine."""
    error = RuntimeError("Padding size should be less than the corresponding input dimension")
    _failing_refine(whisper, monkeypatch, error)

    words = _job(whisper, "align", text="hello world")

    assert [(w["word"], w["start"]) for w in words] == [("hello", 1.0), ("world", 1.5)]


@pytest.mark.parametrize("error", [MemoryError(), Cancelled()])
def test_refining_out_of_memory_or_cancelled_stops_the_job(whisper, monkeypatch, error):
    _failing_refine(whisper, monkeypatch, error)

    with pytest.raises(type(error)):
        _job(whisper, "align", text="hello world")


def test_transcribing_for_the_matcher_is_not_refined(whisper):
    whisper.model.transcribe.return_value = HEARD

    assert [w["word"] for w in _job(whisper, "transcribe")] == ["hello", "world"]
    whisper.model.refine.assert_not_called()


def test_transcribing_line_by_line_leaves_out_empty_ones(whisper):
    whisper.model.transcribe.return_value = HEARD

    (line,) = _job(whisper, "transcribe_lines")

    assert (line["text"], line["start"], line["end"]) == ("hello world", 1.0, 2.0)


@pytest.mark.parametrize("handle", [stem_worker._handle, whisper_worker._handle])
def test_an_unknown_job_is_refused(handle, whisper):
    with pytest.raises(ValueError, match="unknown job"):
        handle(whisper, {"op": "dance", "audio": "", "language": ""}, threading.Event())


def test_the_worker_is_started_with_the_servers_config(monkeypatch):
    started = MagicMock()
    monkeypatch.setattr(whisper_worker, "_State", started)
    monkeypatch.setattr(whisper_worker, "share_memory", lambda: None)
    config = WhisperConfig(model="tiny")

    whisper_worker._load(["/models", json.dumps(asdict(config))])

    started.assert_called_once_with("/models", config)


# --- Starting them ---


@pytest.mark.parametrize(
    "missing, charts, karaoke",
    [(None, True, True), ("stable_whisper", True, False), ("torch", False, False)],
)
def test_what_the_add_on_allows_goes_by_what_is_installed(monkeypatch, missing, charts, karaoke):
    monkeypatch.setattr(calls, "find_spec", lambda module: module != missing)

    assert calls.charts_available() is charts
    assert calls.available() is karaoke
