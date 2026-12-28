"""The stem worker: separates vocals from music, and tracks the vocals' pitch.

    python -m ganja.pipeline.workers.stem_worker MODEL_DIR

Separation uses a MelBand RoFormer (the lead vocals out, the rest of the
music left as the karaoke track); pitch is tracked with CREPE for the note
charts. Both are PyTorch networks, run on the graphics card when there is one
(NVIDIA through CUDA, AMD through ROCm), else the CPU. See protocol.py for
how the server talks to it.
"""

import gc
import logging
import os
import subprocess
import threading
from pathlib import Path

import numpy as np

from ganja.lib.chart import Note
from ganja.lib.note_cutting import (
    HOP_S,
    SAMPLERATE,
    SungCurve,
    cut_notes,
    free_sections,
    hear_voices,
    loud_enough,
    measure_attack,
    measure_level,
)
from ganja.pipeline.config import BUNDLED_MODELS, SEPARATION_MODEL
from ganja.pipeline.workers.graphics_card import pick_device, share_memory
from ganja.pipeline.workers.protocol import Cancelled, serve

# A singing voice, a low bass to a high soprano, as MIDI notes.
_LOWEST_NOTE = 35.5
_HIGHEST_NOTE = 85.0
# CREPE hears pitch as 360 bins, 20 cents apart, from this MIDI note up.
_BIN_NOTES = 23.4606 + 0.2 * np.arange(360)
# The pitch is averaged over the bins this close to the likeliest.
_BIN_REACH = 4
# Held pitches gather this much (0-1) around the semitones of a clear tuning.
# Songs measured 0.35-0.8, one sung in constant wide vibrato 0.11.
_GATHERED = 0.25
# Frames pitch-tracked at once on the graphics card.
_PITCH_BATCH = 512


class _State:
    def __init__(self, model_dir: str) -> None:
        import torch
        from audio_separator.separator import Separator

        self.device = _device(torch)
        self.model_dir = model_dir
        self.separator = Separator(
            log_level=logging.WARNING,
            model_file_dir=model_dir,
            output_format="WAV",
            # Half precision: 6x faster on a graphics card, and the stems are as good.
            use_autocast=True,
        )
        self.model: str | None = None

    def use_model(self, name: str) -> None:
        """Load a separator model, dropping the last one first: two at once
        need twice the graphics memory."""
        if name == self.model:
            return
        logging.info(f"Loading separator model {name}")
        self.model = None
        self.separator.model_instance = None
        _free(self.device)
        bundled = (BUNDLED_MODELS / name).is_file()
        self.separator.model_file_dir = str(BUNDLED_MODELS) if bundled else self.model_dir
        self.separator.load_model(model_filename=name)
        _free(self.device)
        self.model = name


def _device(torch):
    device = pick_device(torch)
    # For testing that a song fits a smaller card than this one.
    cap = os.environ.get("GANJA_CHART_MAX_VRAM_GB")
    if cap and device.type == "cuda":
        total = torch.cuda.get_device_properties(device).total_memory
        torch.cuda.set_per_process_memory_fraction(min(1.0, float(cap) * 2**30 / total))
    return device


def _free(device) -> None:
    import torch

    gc.collect()
    if device.type == "cuda":
        torch.cuda.empty_cache()


def separate(state: _State, wav: str, out_dir: str, model: str, cancel: threading.Event) -> dict:
    """Split a WAV into its vocals and the rest, as WAVs in out_dir, and how
    much quieter the vocals are than the rest (dB): a karaoke track's
    "vocals" are the separator's faint leftovers, far below the music."""
    state.use_model(model)
    instance = state.separator.model_instance
    state.separator.output_dir = instance.output_dir = out_dir
    # The separator catches errors and returns nothing, so a cancel is
    # remembered here rather than trusted to come back out.
    cancelled = threading.Event()

    def check(_module, _inputs):
        if cancel.is_set():
            cancelled.set()
            raise Cancelled()

    handle = instance.model_run.register_forward_pre_hook(check)
    try:
        outputs = state.separator.separate(wav)
    finally:
        handle.remove()
        instance.clear_gpu_cache()
        instance.clear_file_specific_paths()
        _free(state.device)
    if cancelled.is_set():
        raise Cancelled()
    stems = _identify_stems([os.path.join(out_dir, os.path.basename(p)) for p in outputs])
    stems["vocals_db"] = round(_loud_db(stems["vocals"]) - _loud_db(stems["rest"]), 1)
    return stems


def _loud_db(path: str) -> float:
    """How loud a recording's loud parts are (its 95th-percentile half second), in dB."""
    samples = load_mono(path)
    block = SAMPLERATE // 2
    n = max(1, len(samples) // block)
    rms = np.sqrt(np.mean(np.resize(samples, n * block).reshape(n, block) ** 2, axis=1) + 1e-12)
    return float(20 * np.log10(np.percentile(rms, 95)))


def _identify_stems(paths: list[str]) -> dict:
    """Which output is the vocals and which the rest.

    The de-reverb model's outputs are (Noreverb) and (Reverb), and are checked
    first: their names carry the input's, which already says "(Vocals)".
    """
    vocals = rest = None
    for path in paths:
        name = Path(path).name.lower()
        if "(noreverb)" in name:
            vocals = path
        elif "(reverb)" in name:
            rest = path
        elif "instrumental" in name or "no vocal" in name or "(other)" in name:
            rest = path
        elif "vocal" in name:
            vocals = path
    if not vocals or not rest:
        raise RuntimeError(f"Could not tell the stems apart: {paths}")
    return {"vocals": vocals, "rest": rest}


def load_mono(path: str, samplerate: int = SAMPLERATE) -> np.ndarray:
    """Any audio file as mono float samples, decoded by ffmpeg."""
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-ac", "1", "-ar", str(samplerate)]
        + ["-f", "f32le", "-"],
        capture_output=True,
        check=True,
    )
    return np.frombuffer(result.stdout, dtype=np.float32)


def frame_count(vocals: np.ndarray) -> int:
    """How many frames of HOP_S the vocals are tracked in."""
    return 1 + len(vocals) // int(SAMPLERATE * HOP_S)


def track_pitch(
    vocals: np.ndarray, wanted: np.ndarray, device, cancel: threading.Event
) -> np.ndarray:
    """How likely each of _BIN_NOTES is sung, 0-1, every HOP_S of the vocals.

    Only the frames wanted are tracked, the rest left at zeros: a third or more
    of a song's vocals is silence.
    """
    import torch
    import torchcrepe

    tracked = np.zeros((len(wanted), len(_BIN_NOTES)), dtype=np.float32)
    if not wanted.any():
        return tracked
    model = _pitch_model(device)
    hop = int(SAMPLERATE * HOP_S)
    audio = torch.from_numpy(np.array(vocals)).unsqueeze(0)
    likelihoods = []
    with torch.no_grad():
        batches = torchcrepe.preprocess(audio, SAMPLERATE, hop, _PITCH_BATCH, "cpu")
        framed = torch.cat(
            [
                batch[torch.from_numpy(wanted[i * _PITCH_BATCH :][: len(batch)])]
                for i, batch in enumerate(batches)
            ]
        )
        for batch in framed.split(_PITCH_BATCH):
            if cancel.is_set():
                raise Cancelled()
            # Every batch the same size: AMD cards tune their kernels for each
            # input shape they meet (minutes, once), so a last batch sized by
            # the song's length would be tuned afresh for every song.
            frames = len(batch)
            batch = torch.nn.functional.pad(batch, (0, 0, 0, _PITCH_BATCH - frames))
            likelihoods.append(model(batch.to(device))[:frames].cpu().numpy())
    tracked[wanted] = np.concatenate(likelihoods)
    return tracked


def _pitch_model(device):
    """CREPE, with the two layers that take most of its time worked out another
    way on a graphics card. Together 4x faster on an AMD RX 9070, for the same
    pitches to a thousandth of a semitone."""
    import torchcrepe

    if getattr(torchcrepe.infer, "capacity", None) != "full":
        torchcrepe.load.model(device, "full")
        model = torchcrepe.infer.model
        if device.type == "cuda":
            model.conv1.forward = _as_product(model.conv1)
            model.conv2.forward = _as_spectra(model.conv2)
    return torchcrepe.infer.model


def _as_product(conv):
    """A one-channel convolution with a long kernel as one matrix product."""
    size, step = conv.kernel_size[0], conv.stride[0]
    kernels = conv.weight.view(-1, size).T.half()

    def forward(x):
        windows = x[:, 0, :, 0].unfold(1, size, step)
        out = (windows.half() @ kernels).float() + conv.bias
        return out.transpose(1, 2).unsqueeze(-1)

    return forward


def _as_spectra(conv):
    """A convolution over many channels as products of its spectra."""
    import torch

    # CREPE's second layer slides over 191 samples; 192 has a faster transform.
    length = 192
    kernels = torch.fft.rfft(conv.weight[..., 0], length).conj().permute(2, 1, 0)

    def forward(x):
        spectra = torch.fft.rfft(x[..., 0], length).permute(2, 0, 1)
        out = torch.fft.irfft((spectra @ kernels).permute(1, 2, 0), length)
        fits = x.shape[2] - conv.kernel_size[0] + 1
        return (out[..., :fits] + conv.bias[:, None]).unsqueeze(-1)

    return forward


def pitch_from_likelihoods(likelihoods: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Pitch and confidence from CREPE's (frames, 360) bins.

    torchcrepe's own decoders add random noise to every pitch, up to 20 cents,
    to hide the bins; a chart wants the pitch itself.
    """
    voice = (_BIN_NOTES >= _LOWEST_NOTE) & (_BIN_NOTES <= _HIGHEST_NOTE)
    peak = np.where(voice, likelihoods, 0).argmax(axis=1)
    bins = peak[:, None] + np.arange(-_BIN_REACH, _BIN_REACH + 1)
    inside = (bins >= 0) & (bins < len(_BIN_NOTES))
    bins = np.clip(bins, 0, len(_BIN_NOTES) - 1)
    weights = np.take_along_axis(likelihoods, bins, axis=1) * inside
    midi = (weights * _BIN_NOTES[bins]).sum(axis=1) / np.maximum(weights.sum(axis=1), 1e-9)
    return midi, likelihoods[np.arange(len(peak)), peak]


def estimate_tuning(midi: np.ndarray, confidence: np.ndarray, vocals: np.ndarray) -> float:
    """How far a recording sits from A = 440 Hz, in semitones, -0.5 to 0.5.

    Old records and videos run fast or slow by up to half a semitone, where
    notes rounded to A = 440 Hz would land on either side at random. It is
    where the steadily held pitches gather between semitones; a singer with
    too much vibrato to hold any is judged by the spectrum instead, which is
    a little less exact.
    """
    steady = (confidence > 0.6) & (np.abs(np.gradient(midi)) < 0.08)
    if steady.any():
        gathered = np.exp(2j * np.pi * midi[steady]).mean()
        if abs(gathered) >= _GATHERED:
            return float(np.angle(gathered) / (2 * np.pi))

    import librosa

    return float(librosa.estimate_tuning(y=vocals, sr=SAMPLERATE, n_fft=8192))


def sung_notes(
    vocals: np.ndarray, device, cancel: threading.Event
) -> tuple[list[Note], list[tuple[float, float]]]:
    """The notes the vocals sing, and the sections where no voice leads."""
    if not np.any(vocals):
        return [], []
    frames = frame_count(vocals)
    level = measure_level(vocals, frames)
    likelihoods = track_pitch(vocals, loud_enough(level), device, cancel)
    midi, confidence = pitch_from_likelihoods(likelihoods)
    tuning = estimate_tuning(midi, confidence, vocals)
    curve = SungCurve(
        midi=midi,
        confidence=confidence,
        level=level,
        attack=measure_attack(vocals, frames),
        tuning=tuning,
        voices=hear_voices(vocals, likelihoods, _BIN_NOTES, confidence, tuning),
    )
    return cut_notes(curve), free_sections(curve)


def _notes(state: _State, vocals_path: str, cancel: threading.Event) -> dict:
    """What separated vocals sing: "notes" as [start, length, pitch] rows, and
    the "free" sections as [start, end] rows."""
    notes, free = sung_notes(load_mono(vocals_path), state.device, cancel)
    _free(state.device)
    return {
        "notes": [[round(n.start, 3), round(n.length, 3), round(n.pitch, 2)] for n in notes],
        "free": [[round(start, 2), round(end, 2)] for start, end in free],
    }


def _handle(state: _State, job: dict, cancel: threading.Event):
    if job["op"] == "separate":
        return separate(
            state, job["wav"], job["out_dir"], job.get("model") or SEPARATION_MODEL, cancel
        )
    if job["op"] == "notes":
        return _notes(state, job["vocals"], cancel)
    raise ValueError(f"unknown job {job['op']}")


def _load(args: list[str]) -> _State:
    share_memory()
    for name in ("audio_separator", "audio_separator.separator"):
        logging.getLogger(name).setLevel(logging.WARNING)
    state = _State(args[0])
    state.use_model(SEPARATION_MODEL)
    logging.info(f"Stem worker ready on {state.device}")
    return state


def main() -> None:
    import torch

    serve(_load, _handle, fatal=(torch.cuda.OutOfMemoryError, MemoryError))


if __name__ == "__main__":
    main()
