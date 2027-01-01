"""The timing stage: when each word of the lyrics is sung, from the vocals.

With a lyric sheet, Whisper both force-aligns it to the vocals and, on its
own, transcribes them; the joint matcher (ganja.lib.joint_match) then
places each line from whichever of the two placed it best. Then, in turn:

- Singing where no word was heard is listened to again, as a busy graphics
  card can garble it.
- A vocal washed in reverb starves the transcription, so when it yields too
  few words the vocal is de-reverbed and both passes run again.
- Stretches between trusted lines that hold a doubtful one are re-aligned on
  their own (ganja.lib.windowed_realign).
- Timings from the captions or LRCLIB repair lines still misplaced and fill
  any left unplaced (ganja.lib.srt_prior).

Each refinement keeps the last good result if it fails. Lyrics with times of
their own fail if most lines are found nowhere, and any not picked by someone
fail if their words are not the ones heard. With no sheet, what
is sung is transcribed line by line. Sets ``line_objects`` (each line's text,
start, end and words), ``singers`` (a duet's names) and ``lyric_method``.
"""

import difflib
import logging
import wave
from collections.abc import Callable
from pathlib import Path

from ganja.lib import japanese
from ganja.lib.chart import Note
from ganja.lib.gap_align import (
    close_gap,
    drop_overlaid,
    drop_silent,
    drop_squeezed,
    find_gaps,
)
from ganja.lib.heard_lines import lines_heard
from ganja.lib.joint_match import match_words_to_lines_joint_with_stats
from ganja.lib.lyrics import in_thread
from ganja.lib.srt_prior import apply_srt_prior, fill_by_neighbours
from ganja.lib.sung_timing import sung_stretches, unheard_singing
from ganja.lib.text_language import language_of
from ganja.lib.token_align import _normalize_token
from ganja.lib.windowed_realign import (
    analyze_pass1,
    build_spans,
    merge_spans,
    replay_span,
    span_align_lines,
    span_needs_realign,
)
from ganja.lib.word_match import are_words_of, words_heard
from ganja.pipeline.config import DEREVERB_MODEL, PipelineConfig
from ganja.pipeline.context import Phase, PipelineCancelled, StageContext
from ganja.pipeline.stages.audio import run_ffmpeg
from ganja.pipeline.stages.lyric_source import LyricSheet
from ganja.pipeline.stages.results import LyricsMismatch, WrongLyrics, sung_notes
from ganja.pipeline.workers.calls import Workers, model_call
from ganja.pipeline.workers.protocol import WorkerDied, WorkerError

# Whisper can miss half a minute of singing, and a graphics card shared with a game
# garble it: how often to listen again for the words missed.
_LISTEN_AGAIN = 3
# Lyrics with this share of their lines in Japanese are Japanese.
_LEAST_JAPANESE = 0.35
# No more of a pause than this counts as time words could have been heard in.
_LONG_PAUSE_S = 10.0
# With fewer of the lines placed than this, the lyrics do not match what is heard.
_LEAST_PLACED = 0.5


def regroup_words(words: list[dict], tokens: list[str]) -> list[dict]:
    """Whisper's timed words, cut again at other word boundaries over the
    same text: one timed word per token, in order.

    Whisper times Japanese in its own sub-word pieces, and leaves some words
    out in any language. The text is matched character by character (spaces
    and case ignored), so pieces Whisper drops leave their characters' tokens
    to be timed by their neighbours.
    """
    chars: list[tuple[str, float, float]] = []
    for w in words:
        text = "".join(w["word"].split())
        span = (w["end"] - w["start"]) / max(1, len(text))
        chars += [
            (c, w["start"] + i * span, w["start"] + (i + 1) * span) for i, c in enumerate(text)
        ]
    wanted = "".join("".join(t.split()) for t in tokens)
    timed = "".join(c for c, _, _ in chars)
    at: dict[int, int] = {}
    folded = [[c.lower() for c in text] for text in (wanted, timed)]
    matcher = difflib.SequenceMatcher(None, *folded, autojunk=False)
    for block in matcher.get_matching_blocks():
        for k in range(block.size):
            at[block.a + k] = block.b + k

    out, pos, last_end = [], 0, words[0]["start"] if words else 0.0
    for token in tokens:
        length = len("".join(token.split()))
        hits = [at[i] for i in range(pos, pos + length) if i in at]
        pos += length
        if hits:
            start, end = chars[min(hits)][1], chars[max(hits)][2]
        else:
            start = end = last_end
        out.append({"word": token, "start": start, "end": end})
        last_end = end
    return out


def sung_language(workers: Workers, ctx: StageContext) -> str:
    """The language the vocals are sung in, heard by Whisper; once a run."""
    if "language" not in ctx.artifacts:
        ctx.artifacts["language"] = model_call(
            ctx.cancel,
            Phase.TRANSCRIBE,
            workers.whisper,
            "language",
            audio=str(ctx.artifacts["vocals_wav"]),
        )
        logging.info(f"Lyrics: sung in {ctx.artifacts['language']}")
    return ctx.artifacts["language"]


def _wav_duration(path: Path) -> float:
    with wave.open(str(path)) as wav:
        return wav.getnframes() / wav.getframerate()


class LyricAlignStage:
    name = "align"

    def __init__(self, workers: Workers, config: PipelineConfig, run: Callable = in_thread) -> None:
        self._workers = workers
        self._config = config
        # The matcher is pure Python and can take seconds: off the server's loop.
        self._run = run

    def run(self, ctx: StageContext) -> None:
        sheet: LyricSheet | None = ctx.artifacts.get("sheet")
        vocals = Path(ctx.artifacts["vocals_wav"])
        written_in = _language_written(sheet) if sheet is not None else None
        if written_in:
            ctx.artifacts["language"] = written_in
        language = sung_language(self._workers, ctx)

        if sheet is None or not sheet.lines:
            lines = self._hear(ctx, "transcribe_lines", vocals, language)
            if language == "ja":
                for line in lines:
                    line["words"] = regroup_words(line["words"], japanese.split_words(line["text"]))
            ctx.artifacts["line_objects"] = lines_heard(lines)
            ctx.artifacts["singers"] = []
            ctx.artifacts["lyric_method"] = "transcribe"
            return
        line_objects = self._joint(ctx, sheet, vocals, language)
        if sheet.parts:
            for obj in line_objects:
                obj["parts"] = sheet.parts[obj["line_id"]]
        ctx.artifacts["line_objects"] = line_objects
        ctx.artifacts["singers"] = sheet.singers
        ctx.artifacts["lyric_method"] = f"{sheet.origin}+joint"

    def _call(self, ctx: StageContext, phase: Phase, op: str, **params):
        return model_call(ctx.cancel, phase, self._workers.whisper, op, **params)

    def _notes(self, ctx: StageContext) -> list[Note]:
        """The notes sung; none if they could not be tracked."""
        try:
            return sung_notes(self._workers, ctx, phase=None)
        except (WorkerError, WorkerDied) as e:
            logging.warning(f"Lyrics: not checked against the singing, its pitch failed: {e}")
            return []

    def _hear(self, ctx: StageContext, op: str, audio: Path, language: str) -> list[dict]:
        """What a transcribing job hears, as words or as lines, listening again to
        the passages where singing goes unheard, each on its own."""
        notes = self._notes(ctx)

        def missed(heard: list[dict]) -> list[tuple[float, float]]:
            words = [w for item in heard for w in item.get("words", [item])]
            return unheard_singing(words, notes)

        heard = self._call(ctx, Phase.TRANSCRIBE, op, audio=str(audio), language=language)
        for _ in range(_LISTEN_AGAIN):
            passages = missed(heard)
            if not passages:
                break
            logging.info("Lyrics: some of the singing was not heard, listening again")
            try:
                for start, end in passages:
                    again = self._hear_passage(ctx, op, audio, language, start, end)
                    if again:
                        others = [w for w in heard if _is_text(w) and not start <= w["start"] < end]
                        heard = sorted(others + again, key=lambda w: w["start"])
            except (WorkerError, WorkerDied) as e:
                logging.warning(f"Lyrics: could not listen again, keeping what was heard: {e}")
                break
            if missed(heard) == passages:  # wordless singing, not a garbled passage
                break
        for start, end in missed(heard):
            logging.warning(
                f"Lyrics: no words heard from {_clock(start)} to {_clock(end)}, "
                "the lines there may be mistimed"
            )
        return heard

    def _hear_passage(
        self, ctx: StageContext, op: str, audio: Path, language: str, start: float, end: float
    ) -> list[dict]:
        """What is heard in one passage. Whisper takes its half minutes as they come,
        and hears nothing in some that begin with a pause: this one begins as it is sung."""
        piece = ctx.tmp_dir / "passage.wav"
        try:
            _cut(ctx, Phase.TRANSCRIBE, audio, piece, start, end)
            heard = self._call(ctx, Phase.TRANSCRIBE, op, audio=str(piece), language=language)
        finally:
            piece.unlink(missing_ok=True)
        for item in heard:
            for timed in [item, *item.get("words", [])]:
                timed["start"] += start
                timed["end"] += start
        return [item for item in heard if _is_text(item)]

    def _align(
        self,
        ctx: StageContext,
        audio: Path,
        lines: list[str],
        align_lines: list[str],
        language: str,
    ) -> list[dict]:
        """Forced alignment: one timed word per matched token of align_lines."""
        text = "\n".join(lines if language == "ja" else align_lines)
        words = self._call(
            ctx, Phase.ALIGN, "align", audio=str(audio), text=text, language=language
        )
        # Whisper times Japanese in pieces of words, times a dash as a word, and leaves
        # out words it gives no time to: from there on, words would be taken for others.
        tokens = [t for line in align_lines for t in line.split() if _normalize_token(t)]
        return regroup_words(words, tokens)

    def _transcribe(self, ctx: StageContext, audio: Path, language: str) -> list[dict]:
        """What is heard, word by word; once a run, whichever lyrics are tried."""
        heard = ctx.artifacts.setdefault("transcribed", {})
        if (audio, language) not in heard:
            heard[audio, language] = self._listen(ctx, audio, language)
        return heard[audio, language]

    def _listen(self, ctx: StageContext, audio: Path, language: str) -> list[dict]:
        words = self._hear(ctx, "transcribe", audio, language)
        if language == "ja" and words:
            words = regroup_words(words, japanese.split_words("".join(w["word"] for w in words)))
        return words

    def _joint(
        self, ctx: StageContext, sheet: LyricSheet, vocals: Path, language: str
    ) -> list[dict]:
        cfg = self._config
        align_words, transcribe_words = self._both_passes(ctx, sheet, vocals, language)

        if transcribe_words is None:
            transcribe_words = []
        elif self._washed_in_reverb(ctx, transcribe_words, vocals):
            retried = self._dereverb_retry(ctx, sheet, vocals, language)
            if retried is not None:
                vocals, align_words, transcribe_words = retried

        self._check_words(ctx, sheet, words_heard(transcribe_words, language))
        line_objects, stats = self._run(
            lambda: match_words_to_lines_joint_with_stats(
                align_words,
                transcribe_words,
                sheet.lines,
                sheet.align_lines,
                alpha=cfg.joint_alpha,
                margin_s=cfg.joint_margin_s,
                max_edit_ratio=cfg.joint_max_edit_ratio,
            )
        )
        logging.info(f"Lyrics: joint match placed {_placed(line_objects)}/{len(sheet.lines)} lines")
        if cfg.joint_windowed_realign:
            try:
                line_objects = self._realign_windows(
                    ctx, sheet, vocals, language, line_objects, stats, align_words, transcribe_words
                )
            except PipelineCancelled:
                raise
            except Exception:  # a refinement must never fail the song
                logging.exception("Lyrics: re-aligning stretches failed, keeping the first pass")
        line_objects = drop_squeezed(line_objects)
        prior: dict = {}
        if cfg.joint_timing_prior and sheet.cues:
            notes = self._notes(ctx)
            try:
                line_objects, prior = self._run(
                    lambda: apply_srt_prior(
                        line_objects,
                        transcribe_words,
                        sheet.lines,
                        sheet.align_lines,
                        sheet.cues,
                        margin_s=cfg.joint_margin_s,
                        max_edit_ratio=cfg.joint_max_edit_ratio,
                        source=sheet.origin,
                        sung=sung_stretches(notes) if notes else None,
                    )
                )
                logging.info(f"Lyrics: {sheet.origin} timing {_describe_prior(prior)}")
            except Exception:  # a refinement must never fail the song
                logging.exception(f"Lyrics: the {sheet.origin} timing failed, keeping the audio's")
        line_objects = drop_overlaid(line_objects)
        first_placed = line_objects
        line_objects = self._close_gaps(ctx, sheet, vocals, language, line_objects)
        if prior.get("bailed"):
            line_objects = fill_by_neighbours(
                line_objects, sheet.lines, sheet.align_lines, sheet.cues, sheet.origin
            )
        # A line taken out of a rest goes back there if no better place was found.
        line_objects = [
            old if old.get("words") and not new.get("words") else new
            for new, old in zip(line_objects, first_placed)
        ]
        placed = _placed(line_objects)
        # The lines they came with times for are better shown at those.
        if sheet.cues and placed < _LEAST_PLACED * len(sheet.lines):
            raise LyricsMismatch(f"only {placed} of {len(sheet.lines)} lines found in the vocals")
        # Times from a longer recording run on past a video that fades out early.
        ends = _wav_duration(vocals)
        return [
            {**obj, "words": []} if obj.get("words") and obj["words"][0]["start"] > ends else obj
            for obj in line_objects
        ]

    def _check_words(self, ctx: StageContext, sheet: LyricSheet, heard: str) -> None:
        """Fail on another song's lyrics, whatever their timing, unless someone picked them."""
        ctx.artifacts["words_heard"] = heard
        choice = ctx.lyrics_choice or {}
        by_hand = choice.get("source") or ("genius" if "genius" in choice else None)
        if sheet.origin == by_hand and not choice.get("auto"):
            return
        right = self._run(lambda: are_words_of(sheet.lines, heard))
        if right is None:
            logging.info("Lyrics: too little was heard to tell whether they are this song's")
        elif not right:
            raise WrongLyrics(f"the {sheet.origin} lyrics are not the words heard")

    def _both_passes(
        self, ctx: StageContext, sheet: LyricSheet, vocals: Path, language: str
    ) -> tuple[list[dict], list[dict] | None]:
        """The words as aligned and as transcribed. The lines can be placed by
        either alone, so one may fail: no words aligned, or None transcribed."""
        failure = None
        try:
            align_words = self._align(ctx, vocals, sheet.lines, sheet.align_lines, language)
        except (WorkerError, WorkerDied) as e:
            logging.warning(f"Lyrics: aligning failed, going by what is heard: {e}")
            align_words, failure = [], e
        try:
            return align_words, self._transcribe(ctx, vocals, language)
        except (WorkerError, WorkerDied) as e:
            if failure is not None:
                raise
            logging.warning(f"Lyrics: transcribing failed, going by the alignment: {e}")
            return align_words, None

    def _washed_in_reverb(
        self, ctx: StageContext, transcribe_words: list[dict], vocals: Path
    ) -> bool:
        if self._config.dereverb_yield_wpm <= 0:
            return False
        try:
            seconds = _wav_duration(vocals)
        except (wave.Error, OSError, EOFError):
            return False
        if stretches := sung_stretches(self._notes(ctx)):
            # Words are not to be heard in a long intro or solo.
            ends = [0.0] + [end for _, end in stretches]
            starts = [start for start, _ in stretches] + [seconds]
            pauses = [start - end for end, start in zip(ends, starts)]
            seconds -= sum(max(0.0, pause - _LONG_PAUSE_S) for pause in pauses)
        if seconds <= 0:
            return False
        wpm = len(transcribe_words) / (seconds / 60)
        if wpm >= self._config.dereverb_yield_wpm:
            return False
        logging.warning(f"Lyrics: only {wpm:.0f} words a minute heard; de-reverbing the vocals")
        return True

    def _dereverb_retry(
        self, ctx: StageContext, sheet: LyricSheet, vocals: Path, language: str
    ) -> tuple[Path, list[dict], list[dict]] | None:
        """Both passes again on the vocals de-reverbed, or None to keep the first."""
        try:
            dry = model_call(
                ctx.cancel,
                Phase.DEREVERB,
                self._workers.stem,
                "separate",
                wav=str(vocals),
                out_dir=str(ctx.tmp_dir),
                model=DEREVERB_MODEL,
            )["vocals"]
            dry = Path(dry)
            return (
                dry,
                self._align(ctx, dry, sheet.lines, sheet.align_lines, language),
                self._transcribe(ctx, dry, language),
            )
        except PipelineCancelled:
            raise
        except Exception as e:  # a refinement must never fail the song
            logging.warning(f"Lyrics: de-reverbing failed, keeping the vocals as they were: {e}")
            return None

    def _realign_windows(
        self,
        ctx: StageContext,
        sheet: LyricSheet,
        vocals: Path,
        language: str,
        line_objects: list[dict],
        stats: dict,
        align_words: list[dict],
        transcribe_words: list[dict],
    ) -> list[dict]:
        cfg = self._config
        anchors, suspects = analyze_pass1(
            sheet.align_lines,
            line_objects,
            stats,
            transcribe_words,
            margin_s=cfg.joint_margin_s,
            max_edit_ratio=cfg.joint_max_edit_ratio,
        )
        if not suspects or not anchors:
            # Nothing doubtful; or nothing trusted to bound a stretch, when
            # re-aligning the whole song would only repeat the first pass.
            return line_objects
        spans = build_spans(anchors, len(sheet.lines), _wav_duration(vocals))
        todo = [s for s in spans if span_needs_realign(s, suspects)]
        if not todo:
            return line_objects
        logging.info(f"Lyrics: re-aligning {len(todo)} of {len(spans)} stretches")
        results = [
            self._realign_span(ctx, sheet, vocals, language, span, transcribe_words)
            for span in todo
        ]
        return merge_spans(line_objects, todo, results, len(sheet.lines), align_words)

    def _close_gaps(
        self,
        ctx: StageContext,
        sheet: LyricSheet,
        vocals: Path,
        language: str,
        line_objects: list[dict],
    ) -> list[dict]:
        """The lines still missing or timed by a cue alone, aligned between their neighbours."""
        notes = self._notes(ctx)
        if not notes or not _placed(line_objects):
            return line_objects
        line_objects = before = drop_silent(line_objects, notes)
        duration, tried = _wav_duration(vocals), []
        # Lines found may bound the ones beside them better: those are tried once more.
        for _ in range(2):
            for gap in find_gaps(line_objects, sheet.origin, duration):
                if gap in tried:
                    continue
                tried.append(gap)
                words = self._align_stretch(
                    ctx, sheet, vocals, language, (gap.first, gap.last), (gap.start, gap.end)
                )
                if words:
                    line_objects = close_gap(
                        line_objects, gap, words, sheet.lines, sheet.align_lines, notes
                    )
        logging.info(
            f"Lyrics: {_placed(line_objects) - _placed(before)} missing lines found between "
            f"others, {_placed(line_objects)}/{len(sheet.lines)} in all"
        )
        return line_objects

    def _align_stretch(
        self,
        ctx: StageContext,
        sheet: LyricSheet,
        vocals: Path,
        language: str,
        lids: tuple[int, int],
        times: tuple[float, float],
    ) -> list[dict]:
        """The words of some lines, first to last, aligned over a stretch of the vocals
        alone, in the song's time; none if that fails."""
        some = slice(lids[0], lids[1] + 1)
        piece = ctx.tmp_dir / "stretch.wav"
        try:
            _cut(ctx, Phase.REALIGN, vocals, piece, *times)
            words = self._align(ctx, piece, sheet.lines[some], sheet.align_lines[some], language)
        except PipelineCancelled:
            raise
        except Exception as e:  # a refinement must never fail the song
            logging.warning(f"Lyrics: re-aligning lines {lids[0]}-{lids[1]} failed: {e}")
            return []
        finally:
            piece.unlink(missing_ok=True)
        for w in words:
            w["start"] += times[0]
            w["end"] += times[0]
        return words

    def _realign_span(
        self,
        ctx: StageContext,
        sheet: LyricSheet,
        vocals: Path,
        language: str,
        span: dict,
        transcribe_words: list[dict],
    ):
        """One stretch re-aligned on its own; None keeps the first pass for it."""
        if span_align_lines(span, sheet.align_lines) is None:
            return None
        lids, times = (span["lid_lo"], span["lid_hi"]), (span["t0"], span["t1"])
        words = self._align_stretch(ctx, sheet, vocals, language, lids, times)
        return replay_span(
            span,
            words,
            transcribe_words,
            sheet.lines,
            sheet.align_lines,
            alpha=self._config.joint_alpha,
            margin_s=self._config.joint_margin_s,
            max_edit_ratio=self._config.joint_max_edit_ratio,
        )


def _language_written(sheet: LyricSheet) -> str | None:
    """The language the lyrics are in; None if they do not tell. A song mostly in
    another language with some lines in Japanese is listened to in the other."""
    own = sum(japanese.is_japanese(line) for line in sheet.lines)
    if own and own >= _LEAST_JAPANESE * len(sheet.lines):
        return "ja"
    return language_of(sheet.lines)


def _is_text(heard: dict) -> bool:
    """Whether a word or line has any: Whisper writes punctuation alone for what it
    could make nothing of."""
    return any(c.isalnum() for c in heard.get("text", heard.get("word", "")))


def _cut(
    ctx: StageContext, phase: Phase, audio: Path, piece: Path, start: float, end: float
) -> None:
    """A stretch of a WAV as one of its own: seeking as an input option is sample-exact."""
    stretch = ["-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", str(audio), str(piece)]
    run_ffmpeg(stretch, ctx.cancel, phase)


def _clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def _placed(line_objects: list[dict]) -> int:
    return sum(1 for obj in line_objects if obj.get("words"))


def _describe_prior(stats: dict) -> str:
    if stats.get("bailed"):
        return f"not used ({stats['bailed']})"
    return f"moved {stats.get('n_snapped', 0)} lines, filled {stats.get('n_filled', 0)}"
