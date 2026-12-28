"""The last stages: the timed lyrics and the note chart, into the song's record.

Both are timed to the video itself, unlike lyrics and charts made from an
original recording found elsewhere, so they need no offset to line up. The
lyrics are fitted to the same notes the chart is drawn from, so the two agree.
"""

import copy
import json
import logging
from collections.abc import Callable
from functools import partial

import numpy as np

from ganja.lib import chart, duet, pitch
from ganja.lib.karaoke_database import KaraokeDatabase
from ganja.lib.lyrics import build_lyrics
from ganja.lib.score_keeper import decode_audio
from ganja.lib.sung_timing import (
    backing_vocals,
    fit_to_singing,
    lead_melody,
    move_silent_lines,
    share_with_lyrics,
)
from ganja.pipeline.config import LEAD_MODEL
from ganja.pipeline.context import Background, Phase, StageContext
from ganja.pipeline.stages.audio import to_wav
from ganja.pipeline.stages.lyric_source import lrclib_lines, lrclib_singers
from ganja.pipeline.workers.calls import Workers, model_call
from ganja.pipeline.workers.protocol import WorkerDied, WorkerError

# Quieter than this share of a song's loud singing is silence: a soft last line is
# some 30 times weaker than the loudest, what separation leaves in a pause 1000.
_SILENCE = 0.01
# Lyrics up for less of the singing than this are not the song's, or are mistimed.
# Measured: lyrics timed well are up for over 0.99 of it, ones timed wrongly 0.07.
_LEAST_SUNG = 0.5


class LyricsMismatch(Exception):
    """The lyrics do not match the singing well enough to sing from."""


class WrongLyrics(LyricsMismatch):
    """The lyrics are another song's: their words are not the ones heard."""


def start_notes(workers: Workers, ctx: StageContext) -> Background:
    """Start pitch-tracking the vocals while their lyrics are found."""
    job = Background(lambda: _track_notes(workers, ctx, None))
    ctx.artifacts["notes_job"] = job
    return job


def sung_notes(
    workers: Workers, ctx: StageContext, phase: Phase | None = Phase.CHART
) -> list[chart.Note]:
    """The notes the vocals sing, pitch-tracked once a run for the lyrics and the chart."""
    if "notes" not in ctx.artifacts:
        job = ctx.artifacts.pop("notes_job", None)
        if job is None:
            sung = _track_notes(workers, ctx, phase)
        else:
            with ctx.cancel.activity(phase):
                sung = job.result()
        ctx.artifacts["notes"] = chart.from_rows(sung["notes"])
        ctx.artifacts["free_sections"] = sung["free"]
    return ctx.artifacts["notes"]


def _track_notes(workers: Workers, ctx: StageContext, phase: Phase | None) -> dict:
    vocals = str(ctx.artifacts["vocals_wav"])
    return model_call(ctx.cancel, phase, workers.stem, "notes", vocals=vocals)


def lyrics_json(
    line_objects: list[dict],
    origin: str,
    method: str,
    language: str | None,
    lrclib: list[list],
    singers: list[str] | None = None,
    lrclib_singers: list[str] | None = None,
) -> str | None:
    """The stored lyrics (see lyrics.py), each line with its words' timings:
    [start, end, word] rows the TV colours the line in by, and in a duet its
    parts (duet.py). The LRCLIB lyrics they replace are kept, for timing the song
    again from them, with the singers' names as numbered there.
    """
    timed = sorted((o for o in line_objects if o.get("words")), key=lambda o: o["start"])
    if not timed:
        return None
    lyrics = build_lyrics([(round(o["start"], 2), o["text"]) for o in timed])
    for line, obj in zip(lyrics["lines"], timed):
        line["end"] = round(obj["end"], 2)
        line["words"] = [
            [round(w["start"], 2), round(w["end"], 2), w["word"]] for w in obj["words"]
        ]
        if obj.get("parts"):
            line["parts"] = obj["parts"]
    lyrics["source"] = {"origin": origin, "method": method, "language": language}
    lyrics["lrclib"] = lrclib
    if singers:
        lyrics["singers"] = singers
    if lrclib_singers:
        lyrics["lrclib_singers"] = lrclib_singers
    return json.dumps(lyrics, ensure_ascii=False)


def _sound_in(vocals: str) -> Callable[[float, float], bool]:
    """Tells whether anything sounds in the vocals between two times."""
    audio = decode_audio(vocals)
    if audio is None:
        return lambda start, end: True
    hop = pitch.BACKING_SAMPLERATE // 100
    level = np.abs(audio[: len(audio) // hop * hop]).reshape(-1, hop).max(axis=1)
    quietest = np.percentile(level, 95) * _SILENCE
    return lambda start, end: bool((level[int(start * 100) : int(end * 100) + 1] > quietest).any())


class FitToSingingStage:
    """Whisper starts a word after a pause where the last one ended; move the
    words onto when the vocals are sung (sung_timing.py)."""

    name = "fit"

    def __init__(self, workers: Workers) -> None:
        self._workers = workers

    def run(self, ctx: StageContext) -> None:
        try:
            notes = sung_notes(self._workers, ctx)
        except (WorkerError, WorkerDied) as e:
            logging.warning(f"Lyrics: kept Whisper's timings, the vocals' pitch failed: {e}")
            return
        fitted = copy.deepcopy(ctx.artifacts["line_objects"])
        try:
            move_silent_lines(fitted, notes, _sound_in(str(ctx.artifacts["vocals_wav"])))
            fit_to_singing(fitted, notes)
            swapped = duet.lower_voice_first(fitted, notes)
        except Exception:  # a refinement must never fail the song
            logging.exception("Lyrics: kept Whisper's timings, fitting them to the singing failed")
            return
        ctx.artifacts["line_objects"] = fitted
        if swapped:
            ctx.artifacts["singers"] = ctx.artifacts["singers"][::-1]
        logging.info("Lyrics: fitted to the singing")


def share_sung(workers: Workers, ctx: StageContext, lines: list[dict]) -> float:
    """How much of the singing these lines are up for; all of it if the singing
    could not be tracked, when there is nothing to judge them by."""
    try:
        notes = sung_notes(workers, ctx, phase=None)
    except (WorkerError, WorkerDied) as e:
        logging.warning(f"Lyrics: not checked against the singing, its pitch failed: {e}")
        return 1.0 if lines else 0.0
    return share_with_lyrics(lines, notes)


def can_sing_from(workers: Workers, ctx: StageContext, db: KaraokeDatabase) -> bool:
    """Whether the lyrics the song now has are up for enough of its singing."""
    row = db.get_lyrics(str(ctx.song_path))
    if row is None or not row["lyrics"]:
        return False
    lines = [
        line | {key: line[key] + row["offset"] for key in ("t", "end") if key in line}
        for line in json.loads(row["lyrics"])["lines"]
    ]
    return share_sung(workers, ctx, lines) >= _LEAST_SUNG


def show_untimed_lyrics(db: KaraokeDatabase, ctx: StageContext) -> None:
    """Once timing a song's lyrics to its vocals has failed, show the best
    there is: those it has, or the captions with a time for each line."""
    song = str(ctx.song_path)
    row = db.get_lyrics(song)
    if row is None:
        return
    if not row["lyrics"]:
        sheet = ctx.artifacts.get("sheet")
        if sheet is None or not sheet.cues:
            return
        lyrics = build_lyrics(
            sorted((round(start, 2), sheet.lines[i]) for i, (start, _) in sheet.cues.items())
        )
        lyrics["source"] = {"origin": sheet.origin, "method": "cues", "language": None}
        lyrics["lrclib"] = []
        db.set_lyrics(song, json.dumps(lyrics, ensure_ascii=False), 0.0)
        row = db.get_lyrics(song)
    elif "method" in json.loads(row["lyrics"]).get("source", {}):
        return  # Timed by an earlier run, and shown as the room left them.
    db.set_lyrics_display(song, "on", row["offset"])
    logging.info("Lyrics: showing them line by line instead")


class SaveLyricsStage:
    """Keep the timed lyrics, unless they leave most of the singing without words."""

    name = "save_lyrics"

    def __init__(self, db: KaraokeDatabase, workers: Workers) -> None:
        self._db = db
        self._workers = workers

    def run(self, ctx: StageContext) -> None:
        sheet = ctx.artifacts.get("sheet")
        row = ctx.artifacts.get("published") or self._db.get_lyrics(str(ctx.song_path))
        stored = lyrics_json(
            ctx.artifacts["line_objects"],
            sheet.origin if sheet else "transcribed",
            ctx.artifacts["lyric_method"],
            ctx.artifacts.get("language"),
            lrclib_lines(row),
            ctx.artifacts.get("singers"),
            lrclib_singers(row),
        )
        if stored is None:
            logging.info("Lyrics: no line could be timed, keeping what the song had")
            return
        share = share_sung(self._workers, ctx, json.loads(stored)["lines"])
        logging.info(f"Lyrics: up for {share:.0%} of the singing")
        if share < _LEAST_SUNG:
            raise LyricsMismatch(f"the timed lines cover only {share:.0%} of the singing")
        song = str(ctx.song_path)
        mode = (self._db.get_lyrics(song) or {}).get("mode")
        self._db.set_lyrics(song, stored, 0.0)
        # The vocals are gone from the music: shown by default, they are what
        # there is to sing from. Made again, they stay in romaji or kana.
        kept = json.loads(stored)["japanese"] and mode in ("romaji", "kana")
        self._db.set_lyrics_display(song, mode if kept else "on", 0.0)
        ctx.artifacts["lyrics_saved"] = True


class NoteChartStage:
    """The note chart, from the separated vocals' pitch: the lead's notes alone.

    The vocals hold the backing too, whose notes in harmony with the lead cannot
    be told from it by pitch, so the lead is separated out once more. That
    waits for the lyrics, which come up first and say what there is to sing."""

    name = "chart"

    def __init__(self, db: KaraokeDatabase, workers: Workers) -> None:
        self._db = db
        self._workers = workers

    def run(self, ctx: StageContext) -> None:
        song = str(ctx.song_path)
        notes = sung_notes(self._workers, ctx)
        if not notes:
            self._db.set_chart(song, None, "missing")
            ctx.artifacts["chart"] = "missing"
            return
        row = self._db.get_chart(song)
        lyrics = json.loads(self._db.get_lyrics(song)["lyrics"] or "{}") if row else {}
        lines = lyrics.get("lines", [])
        # Charts are drawn shifted by the lyrics offset: that of lyrics found
        # elsewhere (when timing these failed), or set by someone since.
        shift = row["offset"] if row else 0.0

        def shifted(notes: list[chart.Note]) -> list[chart.Note]:
            return [chart.Note(n.start - shift, n.length, n.pitch) for n in notes]

        notes = shifted(notes)
        if any(line.get("words") for line in lines):
            notes = lead_melody(shifted(self._lead_notes(ctx)) or notes, notes, lines)
        free = [[start - shift, end - shift] for start, end in ctx.artifacts["free_sections"]]
        notes = chart.outside(notes, free + backing_vocals(lines))
        duet.give_notes_singers(notes, lines)
        self._db.set_chart(song, chart.to_json(notes, "generated", free=free), "found")
        ctx.artifacts["chart"] = "found"
        logging.info(f"Chart: {len(notes)} notes")

    def _lead_notes(self, ctx: StageContext) -> list[chart.Note]:
        """The notes of the lead alone, none if that failed: its model could not be
        downloaded, say. It is taken out of the song itself: out of the vocals
        it came with more of the backing."""
        song_wav = ctx.tmp_dir / "song.wav"
        try:
            if not song_wav.is_file():
                to_wav(ctx.song_path, song_wav, ctx.cancel, Phase.CHART)
            call = partial(model_call, ctx.cancel, Phase.CHART, self._workers.stem)
            stems = call("separate", wav=str(song_wav), out_dir=str(ctx.tmp_dir), model=LEAD_MODEL)
            return chart.from_rows(call("notes", vocals=stems["vocals"])["notes"])
        except (WorkerError, WorkerDied, RuntimeError) as e:
            logging.warning(f"Chart: made from all the vocals, separating the lead failed: {e}")
            return []
