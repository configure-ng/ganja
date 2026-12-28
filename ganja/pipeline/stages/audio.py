"""The audio stage: the song's lead vocals separated from its music, and kept.

The music without the vocals is the karaoke track the song plays with; the
vocals are what the lyrics are lined up against and the note chart is made
from. Both are kept as AAC, in the song's files folder until they are put into
the song's own file (karaoke_files.py), so processing again (new lyrics, say)
skips the separation.
"""

import logging
import os
import shutil
import subprocess
from pathlib import Path

from ganja.lib.karaoke_file import KARAOKE_FILE, VOCALS_FILE, find_stems
from ganja.pipeline.config import PipelineConfig
from ganja.pipeline.context import (
    Background,
    CancelToken,
    KillProcess,
    Phase,
    StageContext,
)
from ganja.pipeline.workers.calls import model_call
from ganja.pipeline.workers.protocol import Worker, WorkerError

# A separated "vocals" stem this much quieter than the music is the
# separator's leftovers: the song is already a karaoke track. Measured: a
# music video's vocals sit 4 dB under its music, a karaoke track's 77 dB.
NO_VOCALS_DB = 20.0
# Quieter than leftovers ever are: silence, which a separation gone wrong gives.
_SILENCE_DB = 100.0
# Far longer than any step here takes on a song, even on a small computer.
_FFMPEG_TIMEOUT_S = 1800


def run_ffmpeg(args: list[str], cancel: CancelToken, phase: Phase | None) -> None:
    """Run ffmpeg as a step the run can cancel; raises if it fails."""
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args]
    process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    with cancel.activity(phase, KillProcess(process)):
        try:
            _, stderr = process.communicate(timeout=_FFMPEG_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise RuntimeError("ffmpeg has hung") from None
    if process.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {stderr.decode('utf-8', 'replace')[-500:]}")


def to_wav(
    source: Path, wav: Path, cancel: CancelToken, phase: Phase = Phase.EXTRACT, stream: str = "a:0"
) -> None:
    """Any audio or video as the 16-bit 44.1 kHz stereo WAV the models read."""
    run_ffmpeg(
        [
            "-i",
            str(source),
            "-map",
            f"0:{stream}",
            "-ac",
            "2",
            "-ar",
            "44100",
            "-sample_fmt",
            "s16",
            str(wav),
        ],
        cancel,
        phase,
    )


class SeparateStage:
    """Separate the vocals out, or reuse those kept; sets ``has_vocals``.

    The stems are kept by keep(), which the song's lyrics need not wait for."""

    name = "separate"

    def __init__(self, stem_worker: Worker, config: PipelineConfig) -> None:
        self._worker = stem_worker
        self._config = config

    def run(self, ctx: StageContext) -> None:
        if self._reuse(ctx):
            return

        song_wav = ctx.tmp_dir / "song.wav"
        to_wav(ctx.song_path, song_wav, ctx.cancel)
        result = self._separate(ctx, song_wav)
        if not result["vocals_db"] > -_SILENCE_DB:  # not a number, too
            logging.warning("The vocals came out silent, separating them again")
            result = self._separate(ctx, song_wav)
        ctx.artifacts["has_vocals"] = result["vocals_db"] > -NO_VOCALS_DB
        if not ctx.artifacts["has_vocals"]:
            logging.info(f"No lead vocals ({result['vocals_db']} dB): already a karaoke track")
            return
        logging.info(f"Vocals separated ({result['vocals_db']} dB against the music)")
        ctx.artifacts["vocals_wav"] = Path(result["vocals"])
        ctx.artifacts["rest_wav"] = Path(result["rest"])

    def _reuse(self, ctx: StageContext) -> bool:
        """Take the vocals separated before, if there are any that can be read."""
        kept = find_stems(str(ctx.song_path), ctx.files_dir)
        if kept is None:
            return False
        vocals_wav = ctx.tmp_dir / "vocals.wav"
        path, stream = kept.vocals
        try:
            to_wav(Path(path), vocals_wav, ctx.cancel, stream=stream)
        except RuntimeError as e:
            logging.warning(f"The vocals separated before cannot be read, separating again: {e}")
            return False
        logging.info("Using the vocals separated before")
        ctx.artifacts["vocals_wav"] = vocals_wav
        ctx.artifacts["has_vocals"] = True
        return True

    def _separate(self, ctx: StageContext, song_wav: Path) -> dict:
        """The song's stems, from the processor if the graphics card cannot:
        nothing else can be made without them."""

        def separate() -> dict:
            return model_call(
                ctx.cancel,
                Phase.SEPARATE,
                self._worker,
                "separate",
                wav=str(song_wav),
                out_dir=str(ctx.tmp_dir),
            )

        try:
            return separate()
        except WorkerError as e:
            logging.warning(f"Separating on the processor, which takes minutes longer: {e}")
            self._worker.stop()
            self._worker.leave_card()
            return separate()

    def keep(self, ctx: StageContext) -> None:
        """Encode the stems just separated, both at once, then move them into
        place together, so a cancel or a failure never leaves one without the
        other. Those kept before are left as they are."""
        if "rest_wav" not in ctx.artifacts:
            return
        stems = {VOCALS_FILE: ctx.artifacts["vocals_wav"], KARAOKE_FILE: ctx.artifacts["rest_wav"]}
        encodings = [
            Background(lambda wav=wav, name=name: self._encode(ctx, wav, ctx.tmp_dir / name))
            for name, wav in stems.items()
        ]
        for encoding in encodings:
            encoding.wait()
        for encoding in encodings:
            encoding.result()
        os.makedirs(ctx.files_dir, exist_ok=True)
        for name in stems:
            shutil.move(ctx.tmp_dir / name, ctx.files_dir / name)

    def _encode(self, ctx: StageContext, wav: Path, out: Path) -> None:
        run_ffmpeg(
            ["-i", str(wav), "-c:a", "aac", "-q:a", self._config.aac_quality, str(out)],
            ctx.cancel,
            None,
        )
