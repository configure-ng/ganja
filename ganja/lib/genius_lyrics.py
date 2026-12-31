"""Lyric line parsing, and per-line normalization.

``parse_lyric_lines`` splits raw Genius lyrics text into per-line dicts,
producing a display ``text`` (parens preserved) and an ``align_text``
with bracket characters removed but their contents preserved — corpus
audit showed inline parens in Genius lyrics are almost always sung
backing vocals or call-and-response, not stage directions, so stripping
their contents was hiding real audible tokens from the matcher.

``normalize_lyric_line`` and ``clean_srt_line`` are per-line cleanups
shared by the lyric sheets
(:mod:`ganja.pipeline.stages.lyric_source`) and captions. Both strip HTML tags,
musical-note glyphs, ``[stage directions]``, and SRT's 2-line wraps;
``clean_srt_line`` additionally drops paren-stage-directions like
``(gentle music)`` since SRT parens are noise (unlike Genius parens).

Section headers ("[Verse 1: Sandy]") are no lines of their own: each line
carries the one it is under as ``section``, which tells the singers of a
duet apart (:mod:`ganja.lib.duet`).
"""

from __future__ import annotations

import re

_HEADER_RE = re.compile(r"^\s*\[([^\]]*)\]\s*$")

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_BRACKET_CONTENT_RE = re.compile(r"\[[^\]]*\]")
_PAREN_CONTENT_RE = re.compile(r"\([^)]*\)")
_MUSICAL_NOTE_RE = re.compile(r"[♪♫♬♩]")
_HAS_LETTER_RE = re.compile(r"[^\W\d_]")  # any Unicode letter (keeps non-Latin lyrics)
# "CHORUS: I've become so numb": which part of the song it is, not sung.
_SECTION_LABEL_RE = re.compile(
    r"^\W*(?:pre-?\s?chorus|chorus|verse|bridge|intro|outro|hook|refrain)\s*\d*\s*:", re.IGNORECASE
)
# "Music, Lyrics, Arrange : n-buna": who made it, on the video's title card.
_CREDIT_RE = re.compile(
    r"^(?:(?:music|lyrics?|words|arrange(?:d|ment)?|compose[dr]|written|produce[dr]|vocals?|video"
    r"|director|directed|movie|illustration|mix|subtitles?|作詞|作曲|編曲|歌|唄|映像|動画|字幕)"
    r"[\s,、・&/]*)+(?:by\s*)?[:：]",
    re.IGNORECASE,
)
_CURLY_QUOTES_TABLE = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})


def normalize_lyric_line(text: str) -> str:
    """Source-agnostic per-line cleanup.

    Collapses SRT's 2-line wraps to single spaces, strips HTML tags
    (``<i>``, ``<b>``…), strips ``[stage direction]`` content, removes
    musical-note glyphs (``♪`` / ``♫``), and normalizes curly quotes to
    ASCII. Does NOT touch parens — Genius parens carry sung backing
    vocals (see :func:`parse_lyric_lines`); SRT parens are stage
    directions and should be cleaned via :func:`clean_srt_line` instead.
    """
    text = text.replace("\n", " ")
    text = _HTML_TAG_RE.sub("", text)
    text = _BRACKET_CONTENT_RE.sub("", text)
    text = _MUSICAL_NOTE_RE.sub("", text)
    text = text.translate(_CURLY_QUOTES_TABLE)
    return " ".join(text.split())


def is_credit(text: str) -> bool:
    """Whether a caption says who made the song or its video; nothing sung."""
    return _CREDIT_RE.match(normalize_lyric_line(text)) is not None


def clean_srt_line(text: str) -> str:
    """SRT-route line cleanup. Applies :func:`normalize_lyric_line`,
    then drops ``(stage direction)`` content — SRT parens in our corpus
    are exclusively non-lyric annotations (``(gentle music)``,
    ``(laughs)``) — and a section's name before its lines. Returns ``""`` for lines that contain no letters
    after cleanup so the caller can drop them.
    """
    text = normalize_lyric_line(text)
    text = _PAREN_CONTENT_RE.sub("", text)
    text = _SECTION_LABEL_RE.sub("", text)
    text = " ".join(text.split())
    if not _HAS_LETTER_RE.search(text):
        return ""
    return text


def parse_lyric_lines(lyrics_text: str) -> list[dict]:
    """Split lyrics into per-line ``{text, align_text, section}`` dicts.

    - Blank lines are dropped, and bracket-only lines, which name the
      ``section`` of the lines after them.
    - Each line is passed through :func:`normalize_lyric_line` (drops
      HTML, musical notes, inline ``[stage directions]``, curly-quote
      normalization) — this output is the display ``text``.
    - ``align_text`` additionally removes ``(`` / ``)`` characters
      while keeping the enclosed words (e.g. ``"(I can't help) Falling
      in love"`` aligns as ``"I can't help Falling in love"``).
      Backing-vocal text in parens is sung in the audio, so the
      matcher needs those tokens too.
    - Lines that contain no letters after normalization are dropped
      (stray ``(``, ``)``, ``]``, ``'`` fragments that survive parsing
      would otherwise become empty matcher lines).
    """
    result: list[dict] = []
    section = None
    for line in lyrics_text.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if header := _HEADER_RE.match(stripped):
            section = header[1]
            continue
        display = normalize_lyric_line(stripped)
        if not _HAS_LETTER_RE.search(display):
            continue
        align_text = " ".join(display.replace("(", "").replace(")", "").split())
        result.append({"text": display, "align_text": align_text, "section": section})
    return result
