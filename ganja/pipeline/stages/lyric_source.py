"""The lyrics stage: which words to line up with the vocals, and any timing for them.

In order of preference:

1. What someone picked for the song on the processing page, or the
   captions or LRCLIB lyrics picked as it was downloaded: lyrics from
   Genius (with LRCLIB's timing for them, if it has the song), its captions
   (YouTube's automatic ones if its uploader made none), the LRCLIB lyrics, or
   none (write down what is sung).
2. The video's own captions, made by its uploader and timed to it: taken when
   they agree with the LRCLIB lyrics, or when there are none to check against
   (a music video's captions are often a translation).
3. The LRCLIB lyrics the lyrics lookup (lyrics.py) found for the song.
4. None: the vocals are transcribed.
"""

import json
import logging
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ganja.lib import duet, japanese, lrclib
from ganja.lib.genius import GeniusClient, GeniusUnavailable
from ganja.lib.genius_lyrics import normalize_lyric_line, parse_lyric_lines
from ganja.lib.karaoke_database import KaraokeDatabase
from ganja.lib.srt_prior import cue_spans_from_srt
from ganja.lib.youtube_dl import (
    CaptionsUnavailable,
    canonical_youtube_url,
    download_auto_captions,
    download_captions,
)
from ganja.pipeline.context import Phase, PipelineCancelled, StageContext

CAPTIONS_FILE = "captions.srt"
# Left when a video has no captions in the song's language, so they are not
# asked for again.
NO_CAPTIONS_FILE = "captions.none"
# Kept apart from the uploader's: never taken unless captions were asked for.
AUTO_CAPTIONS_FILE = "captions.auto.srt"
# Captions agree with the LRCLIB lyrics when this share of their lines pair up.
_CAPTIONS_AGREE = 0.5
_HAS_LETTER = re.compile(r"[^\W\d_]")


@dataclass
class LyricSheet:
    """The lyrics to line up: each line as shown, and as aligned word by word."""

    lines: list[str]
    align_lines: list[str]
    origin: str
    # Where lines are already thought to be sung, by line index, from the
    # captions or LRCLIB; the joint matcher's timing prior.
    cues: dict[int, tuple[float, float]] = field(default_factory=dict)
    # In a duet, who sings each line (duet.py).
    parts: list[duet.Parts] = field(default_factory=list)
    singers: list[str] = field(default_factory=list)

    @property
    def japanese(self) -> bool:
        return any(japanese.is_japanese(line) for line in self.lines)


def sheet_from_lines(
    texts: list[str], origin: str, parts: list[duet.Parts] | None = None
) -> LyricSheet:
    """A sheet from lyric lines, cleaned. Japanese is split into its words,
    which the joint matcher (made for spaced languages) lines up one by one."""
    cleaned = [normalize_lyric_line(t) for t in texts]
    kept = [i for i, line in enumerate(cleaned) if _HAS_LETTER.search(line)]
    lines = [cleaned[i] for i in kept]
    is_japanese = any(japanese.is_japanese(line) for line in lines)
    if is_japanese:
        align_lines = [" ".join(japanese.split_words(line)) for line in lines]
    else:
        align_lines = [" ".join(line.replace("(", "").replace(")", "").split()) for line in lines]
    return LyricSheet(lines, align_lines, origin, parts=[parts[i] for i in kept] if parts else [])


def lrclib_singers(lyrics_row: dict | None) -> list[str]:
    """The names of a duet's singers, as numbered in lrclib_lines."""
    stored = json.loads(lyrics_row["lyrics"] or "{}") if lyrics_row else {}
    timed_here = "method" in stored.get("source", {})
    return stored.get("lrclib_singers" if timed_here else "singers") or []


def lrclib_lines(lyrics_row: dict | None) -> list[list]:
    """The song's LRCLIB lyrics as [start in the video, text] rows, breaks
    included, and in a duet each line's parts after them (duet.py): as the lyrics lookup stored them, or kept beside the lyrics this
    pipeline stored over them (results.py)."""
    if not lyrics_row or not lyrics_row["lyrics"]:
        return []
    stored = json.loads(lyrics_row["lyrics"])
    if "method" in stored.get("source", {}):  # timed by this pipeline
        return stored.get("lrclib", [])
    offset = lyrics_row["offset"]
    return [
        [line["t"] + offset, line["text"]] + ([line["parts"]] if "parts" in line else [])
        for line in stored["lines"]
    ]


class LyricSourceStage:
    """Choose the song's lyric sheet (``sheet``, None to transcribe)."""

    name = "lyrics"

    def __init__(
        self,
        db: KaraokeDatabase,
        genius: Callable[[], GeniusClient],
        get_duration: Callable[[str], float | None],
        language: Callable[[StageContext], str],
        name_singers: Callable[[str, list[str]], dict | None] = lambda song, lines: None,
        fetch_captions: Callable[[str, str, str], str | None] = download_captions,
        fetch_auto_captions: Callable[[str, str], str | None] = download_auto_captions,
    ) -> None:
        self._db = db
        self._genius = genius
        self._get_duration = get_duration
        # The language sung (lyric_align.sung_language): captions are fetched in it.
        self._language = language
        # Published lyrics with the same words that name a duet's singers, as a row.
        self._name_singers = name_singers
        self._fetch_captions = fetch_captions
        self._fetch_auto_captions = fetch_auto_captions

    def run(self, ctx: StageContext) -> None:
        with ctx.cancel.activity(Phase.LYRICS):
            sheet = self._choose(ctx)
        ctx.artifacts["sheet"] = sheet
        if sheet is None:
            logging.info("Lyrics: none to line up, the vocals will be transcribed")
        else:
            logging.info(
                f"Lyrics: {len(sheet.lines)} lines from {sheet.origin}"
                + (f", {len(sheet.cues)} with timing" if sheet.cues else "")
            )

    def _choose(self, ctx: StageContext) -> LyricSheet | None:
        song = str(ctx.song_path)
        choice = ctx.lyrics_choice or {}
        if "genius" in choice:
            sheet = self._genius_sheet(song, int(choice["genius"]))
            if sheet is not None:
                return sheet
        source = choice.get("source")
        if source == "transcribe":
            return None
        stored = self._published_sheet(ctx)
        if source == "lrclib":
            return stored
        try:
            captions = self._captions_sheet(self._captions(ctx, stored))
            if captions is None and source == "captions":
                captions = self._captions_sheet(self._auto_captions(ctx))
        except PipelineCancelled:
            raise
        except Exception:  # there are other lyrics to go by, or the vocals
            logging.exception("Lyrics: the captions could not be used")
            captions = None
        if captions is not None and (source == "captions" or self._agrees(captions, stored)):
            if stored is not None and stored.parts:
                paired = lrclib.map_lines_to_cues(captions.lines, stored.lines)
                captions.parts = [
                    stored.parts[paired[i]] if i in paired else []
                    for i in range(len(captions.lines))
                ]
                captions.singers = stored.singers
            return captions
        return stored

    def _published_sheet(self, ctx: StageContext) -> LyricSheet | None:
        """The LRCLIB lyrics the song has, or for one timed before without its
        singers, ones that name them (``published``, a row to keep beside the new)."""
        song = str(ctx.song_path)
        row = self._db.get_lyrics(song)
        stored = self._stored_sheet(row)
        if stored is None or stored.parts:
            return stored
        if "method" not in json.loads(row["lyrics"]).get("source", {}):
            return stored  # just looked up
        named = self._name_singers(song, stored.lines)
        if named is None:
            return stored
        logging.info("Lyrics: found the same with a duet's singers named")
        ctx.artifacts["published"] = named
        return self._stored_sheet(named)

    def _stored_sheet(self, row: dict | None) -> LyricSheet | None:
        rows = lrclib_lines(row)
        if not rows:
            return None
        timed = [(t, text) for t, text, *_ in rows]
        parts = [row[2] for row in rows if len(row) > 2]
        sheet = sheet_from_lines([text for _, text in timed], "lrclib", parts)
        sheet.singers = lrclib_singers(row)
        sheet.cues = lrclib.cue_spans_for_lines(timed, sheet.lines)
        return sheet

    def _genius_sheet(self, song: str, genius_id: int) -> LyricSheet | None:
        try:
            found = self._genius().fetch_song(genius_id)
        except GeniusUnavailable as e:
            logging.warning(f"Lyrics: Genius failed, using the next best: {e}")
            return None
        lines = parse_lyric_lines(found.text)
        parts, singers = duet.read_sections([line["section"] for line in lines]) or ([], [])
        sheet = sheet_from_lines([line["text"] for line in lines], "genius", parts)
        sheet.singers = singers
        if not sheet.lines:
            return None
        logging.info(f"Lyrics: Genius {found.title!r} by {found.artist!r}")
        # LRCLIB's timing for the same song, from a recording that may start
        # elsewhere: the prior finds the offset and checks it holds.
        records = lrclib.search_track(found.title, found.artist)
        chosen = lrclib.select_candidate(records, sheet.lines, self._get_duration(song))
        if chosen is not None:
            timed = lrclib.parse_lrc(chosen["syncedLyrics"])
            sheet.cues = lrclib.cue_spans_for_lines(timed, sheet.lines)
        return sheet

    def _captions_sheet(self, path: Path | None) -> LyricSheet | None:
        if path is None:
            return None
        texts, spans = cue_spans_from_srt(path.read_text(encoding="utf-8"))
        if not texts:
            return None
        sheet = sheet_from_lines(texts, "captions")
        if not sheet.lines:
            return None
        # Cleaning may drop lines; time the ones kept by their text.
        sheet.cues = lrclib.cue_spans_for_lines(
            [(start, text) for text, (start, _) in zip(texts, spans)], sheet.lines
        )
        return sheet

    def _captions(self, ctx: StageContext, stored: LyricSheet | None) -> Path | None:
        """The video's captions in the song's language, fetched once and kept."""
        kept, none = ctx.files_dir / CAPTIONS_FILE, ctx.files_dir / NO_CAPTIONS_FILE
        if kept.is_file():
            return kept
        if none.is_file():
            return None
        url = self._video_url(ctx)
        if url is None:
            return None
        # Captions in another language than the one sung are a translation.
        if stored is not None and stored.japanese:
            language = ctx.artifacts["language"] = "ja"
        else:
            language = self._language(ctx)
        os.makedirs(ctx.files_dir, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="ganja-captions-") as tmp:
            try:
                found = self._fetch_captions(url, language, tmp)
            except CaptionsUnavailable as e:
                logging.warning(f"Lyrics: the captions could not be fetched: {e}")
                return None
            if found is None:
                none.touch()
                return None
            shutil.move(found, kept)
        return kept

    def _auto_captions(self, ctx: StageContext) -> Path | None:
        """YouTube's automatic captions of the video, kept once fetched."""
        kept = ctx.files_dir / AUTO_CAPTIONS_FILE
        if kept.is_file():
            return kept
        url = self._video_url(ctx)
        if url is None:
            return None
        os.makedirs(ctx.files_dir, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="ganja-captions-") as tmp:
            try:
                found = self._fetch_auto_captions(url, tmp)
            except CaptionsUnavailable as e:
                logging.warning(f"Lyrics: the automatic captions could not be fetched: {e}")
                return None
            if found is None:
                return None
            shutil.move(found, kept)
        return kept

    def _video_url(self, ctx: StageContext) -> str | None:
        _, youtube_id = self._db.get_song_identity(str(ctx.song_path))
        return canonical_youtube_url(youtube_id) if youtube_id else None

    @staticmethod
    def _agrees(captions: LyricSheet, stored: LyricSheet | None) -> bool:
        if stored is None:
            return True
        paired = lrclib.map_lines_to_cues(captions.lines, stored.lines)
        return len(paired) >= _CAPTIONS_AGREE * len(captions.lines)
