"""The Whisper worker: lines lyrics up with a song's vocals, or writes them down.

    python -m ganja.pipeline.workers.whisper_worker MODEL_DIR CONFIG_JSON

Runs stable-ts (Whisper with word timings) with the model loaded once. Jobs:

- ``align``: forced alignment of known lyrics, then refined word starts; one
  word per lyric token, the joint matcher's align candidates.
- ``transcribe``: what is sung, word by word, the matcher's other candidates.
- ``transcribe_lines``: what is sung, line by line, for songs with no lyrics.
- ``language``: the language sung, when the lyrics do not say.

Each job checks for a cancel before every encoder pass. See protocol.py.
"""

import gc
import json
import logging
import os
import threading
import warnings
from collections import Counter
from dataclasses import asdict

import numpy as np

from ganja.pipeline.config import (
    AlignKwargs,
    RefineKwargs,
    TranscribeKwargs,
    WhisperConfig,
)
from ganja.pipeline.workers.graphics_card import pick_device, share_memory
from ganja.pipeline.workers.protocol import (
    STAND_IN,
    Cancelled,
    cancel_between_chunks,
    serve,
)


def _kwargs(section) -> dict:
    """A config section as keyword arguments; None leaves stable-ts's default."""
    return {k: v for k, v in asdict(section).items() if v is not None}


def _words(result) -> list[dict]:
    """A stable-ts result as [{word, start, end, probability?}], in order."""
    words = []
    for segment in result.segments:
        for word in segment.words:
            entry = {"word": word.word.strip(), "start": word.start, "end": word.end}
            if getattr(word, "probability", None) is not None:
                entry["probability"] = round(word.probability, 4)
            words.append(entry)
    return words


def _lines(result) -> list[dict]:
    """Each transcribed segment as a lyric line with its word timings."""
    lines = []
    for segment in result.segments:
        if not segment.words:
            continue
        words = [{"word": w.word.strip(), "start": w.start, "end": w.end} for w in segment.words]
        lines.append(
            {
                "text": segment.text.strip(),
                "words": words,
                "start": words[0]["start"],
                "end": words[-1]["end"],
            }
        )
    return lines


class _State:
    def __init__(self, model_dir: str, config: WhisperConfig) -> None:
        import stable_whisper
        import torch

        self.config = config
        self.device = pick_device(torch)
        logging.info(f"Loading Whisper {config.model} for {self.device}")
        # Moved to the graphics card by its first job: the separator may be on it now.
        self.model = stable_whisper.load_model(config.model, device="cpu", download_root=model_dir)
        self.weights = self.model.state_dict()

    def run(self, cancel: threading.Event, fn):
        self.model.to(self.device)
        try:
            with _half_precision(self.model), cancel_between_chunks(self.model.encoder, cancel):
                return fn()
        finally:
            # Off the card between jobs: a 6 GB one has no room for the separator beside it.
            # Back to the weights as loaded, not the card's: should those be
            # damaged, this job alone suffers.
            self.model.load_state_dict(self.weights, assign=True)
            self.model.to("cpu")
            _end_job()

    def align(self, audio: str, text: str, language: str, cancel: threading.Event):
        """The text's words timed, or None if not one could be placed: stable-ts
        then sets the language of a result it does not have."""
        kwargs = _kwargs(self.config.align)
        try:
            return self.run(
                cancel, lambda: self.model.align(audio, text, language=language, **kwargs)
            )
        except AttributeError as e:
            if not str(e).startswith("'NoneType' object has no attribute 'language'"):
                raise
            return None

    def refine(self, audio: str, result, cancel: threading.Event):
        """Truer word starts, moved in place: words not reached if it fails
        keep theirs. It does on words piled up at one instant, for which it
        cuts a sliver of the vocals too short to listen to."""
        if STAND_IN in os.environ:  # 20 minutes for a song, for slightly truer word starts
            return result
        try:
            self.run(
                cancel, lambda: self.model.refine(audio, result, **_kwargs(self.config.refine))
            )
        except (*_fatal_errors(), Cancelled):
            raise
        except Exception as e:  # a refinement must never fail the song
            logging.warning(f"Word starts not all refined, keeping them as they were: {e}")
        return result

    def transcribe(self, audio: str, language: str | None, cancel: threading.Event):
        result = self.run(
            cancel,
            lambda: self.model.transcribe(
                audio, language=language, **_kwargs(self.config.transcribe)
            ),
        )
        if self.config.regroup:
            result.regroup(self.config.regroup)
        return result


def _half_precision(model):
    """Run a job in half precision on a graphics card, as Whisper's own decoding
    does. Measured on an AMD RX 9070: 30 s of song encoded in 0.05 s, not 1.0,
    and the words timed the same."""
    import torch

    return torch.autocast("cuda", dtype=torch.float16, enabled=model.device.type == "cuda")


def _end_job() -> None:
    """Stop the audio decoders a cancelled job left running, and hand back
    the graphics memory the job used."""
    import torch

    try:
        from stable_whisper.audio import AudioLoader
    except ImportError:
        AudioLoader = None
    if AudioLoader is not None:
        # Looking at every object touches deprecated torch ones, which warn.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            loaders = [obj for obj in gc.get_objects() if isinstance(obj, AudioLoader)]
        for loader in loaders:
            for process in (
                getattr(loader, "_process", None),
                getattr(loader, "_extra_process", None),
            ):
                if process is not None and process.poll() is None:
                    process.kill()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def detect_language(state: _State, audio: str) -> str:
    """The language the vocals are most likely sung in over the whole song, the
    louder half minutes counting for more: any one alone may be shouts or an English hook.
    """
    import whisper

    samples = whisper.load_audio(audio)
    window = whisper.audio.N_SAMPLES
    likely: Counter = Counter()
    for start in range(0, len(samples), window):
        piece = samples[start : start + window]
        mel = whisper.log_mel_spectrogram(whisper.pad_or_trim(piece), state.model.dims.n_mels)
        _, probs = state.model.detect_language(mel.to(state.model.device))
        loudness = float(np.sqrt(np.square(piece).sum() / window))
        for language, probability in probs.items():
            likely[language] += loudness * probability
    return likely.most_common(1)[0][0]


def _handle(state: _State, job: dict, cancel: threading.Event):
    op = job["op"]
    audio = job["audio"]
    if op == "language":
        return state.run(cancel, lambda: detect_language(state, audio))
    language = job["language"]
    if op == "align":
        aligned = state.align(audio, job["text"], language, cancel)
        return _words(state.refine(audio, aligned, cancel)) if aligned else []
    if op == "transcribe":
        # Unrefined: lines the matcher takes from here are placed by it, and
        # their word timings are close enough for that.
        return _words(state.transcribe(audio, language, cancel))
    if op == "transcribe_lines":
        return _lines(state.refine(audio, state.transcribe(audio, language, cancel), cancel))
    raise ValueError(f"unknown job {op}")


def _load(args: list[str]) -> _State:
    share_memory()
    raw = json.loads(args[1])
    config = WhisperConfig(
        model=raw["model"],
        align=AlignKwargs(**raw["align"]),
        transcribe=TranscribeKwargs(**raw["transcribe"]),
        refine=RefineKwargs(**raw["refine"]),
        regroup=raw["regroup"],
    )
    # stable-ts warns of every partly aligned pass; the joint matcher recovers
    # those lines and logs its own summary.
    logging.getLogger("stable_whisper").setLevel(logging.ERROR)
    warnings.filterwarnings("ignore", category=UserWarning, module="stable_whisper")
    # Whisper loads its alignment heads with torch.jit, which torch says will go.
    warnings.filterwarnings("ignore", category=FutureWarning, module="torch")
    state = _State(args[0], config)
    logging.info("Whisper worker ready")
    return state


def _fatal_errors() -> tuple[type[BaseException], ...]:
    """What leaves the model unusable, so that the worker must start again."""
    import torch

    return torch.cuda.OutOfMemoryError, MemoryError


def main() -> None:
    serve(_load, _handle, fatal=_fatal_errors())


if __name__ == "__main__":
    main()
