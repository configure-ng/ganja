"""LRCLIB (https://lrclib.net): an open database of lyrics timed line by line.

Two uses: the lyrics a song is shown with when nothing better is found
(lyrics.py), and a timing prior for lining lyrics up with a song's vocals
(lyric_align.py). The prior pairs each lyric line with an LRCLIB line by
text, so lines the audio cannot place still land near where they belong.
"""

import difflib
import logging
import re
import time

import requests

from ganja.lib.text_folding import fold_to_ascii

SEARCH_URL = "https://lrclib.net/api/search"
ENTRY_URL = "https://lrclib.net/api/get"
# LRCLIB asks clients to name themselves; nothing about the user goes with it.
_USER_AGENT = "Ganja (https://github.com/configure-ng/ganja)"
_TIMEOUT_S = 15
# Politeness delay after a structured search, per LRCLIB's API guidelines.
_POLITE_SLEEP_S = 0.3

_LRC_TAG = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
# A header of the file that someone gave a time, like "ar: Queen", or the heading
# of an act ("第一幕 Chapter 1"); nothing sung.
_LRC_HEADER = re.compile(
    r"\[?(?:(?:ar|al|ti|au|by|re|ve|length|offset):|.*\.lrc\b|(?:第\w{1,2}|終)[幕章]\b)",
    re.IGNORECASE,
)
# Straight/curly apostrophes, backtick, acute accent.
_APOSTROPHES = re.compile("['‘’`´]")
_HTML_TAG = re.compile(r"<[^>]+>")
_FEATURING = re.compile(r"\b(?:ft|feat|featuring)\b\.?(?=\s+\w)", re.IGNORECASE)
# Letters of any script survive: Japanese lines must still compare.
_NON_WORD = re.compile(r"[^\w ]+")

# Trailing feature credits ("(Ft. Yebba)", "feat. X") and trailing qualifiers
# ("(Live At Abbey Road)") that make a structured search miss the canonical
# recording. Only trailing groups go: a leading one is usually part of the
# title ("(I Can't Get No) Satisfaction").
_FEAT = re.compile(r"\s*[(\[]?\s*(?:feat\.?|ft\.?|featuring)\b.*$", re.IGNORECASE)
_TRAILING_PAREN = re.compile(r"\s*[(\[][^)\]]*[)\]]\s*$")

# A line has no end stamp of its own: it ends where the next begins, and the
# last one is held this long.
LAST_LINE_HOLD_S = 4.0

# Minimum text similarity for a lyric line and an LRCLIB line to pair. 0.65
# admits cross-split mis-pairs ("a whole new world" ~ "whole new world with
# you"); 0.85 drops them while keeping "waitin'"/"waiting" paired.
_MAP_MIN_RATIO = 0.85
# Cost of skipping a line in the pairing: small but nonzero, so contiguous
# runs beat scattered skips when the match scores tie.
_MAP_GAP_COST = 0.05


def parse_lrc(lrc: str) -> list[tuple[float, str]]:
    """(start seconds, text) per line, in time order; an empty text is a break.

    A line with several time tags repeats at each. Where a time has two lines
    (a translation under the original), the first is kept. Headers are left out.
    """
    lines: dict[float, str] = {}
    for raw in lrc.splitlines():
        tags = list(_LRC_TAG.finditer(raw))
        if not tags:
            continue
        text = raw[tags[-1].end() :].strip()
        if _LRC_HEADER.match(text):
            continue
        for tag in tags:
            start = round(int(tag.group(1)) * 60 + float(tag.group(2)), 2)
            lines.setdefault(start, text)
    return sorted(lines.items())


def cue_spans(lines: list[tuple[float, str]]) -> tuple[list[str], list[tuple[float, float]]]:
    """The sung lines' texts and (start, end) spans: each ends where the next
    line (or break) begins."""
    texts, spans = [], []
    for i, (start, text) in enumerate(lines):
        if not text:
            continue
        end = lines[i + 1][0] if i + 1 < len(lines) else start + LAST_LINE_HOLD_S
        texts.append(text)
        spans.append((start, end))
    return texts, spans


def normalize_line(text: str) -> str:
    """Casefolded, word-characters-only form used to pair lyric lines.

    Apostrophes are deleted, not spaced, so "don't" == "dont"; homoglyphs and
    accents fold to ASCII so a watermarked line still pairs.
    """
    # Apostrophes before folding: NFKD splits the acute accent into a space
    # and a combining mark, which would turn "don´t" into "don t".
    text = _APOSTROPHES.sub("", _HTML_TAG.sub(" ", text.lower()))
    return " ".join(_NON_WORD.sub(" ", fold_to_ascii(text)).replace("_", " ").split())


def map_lines_to_cues(lyric_lines: list[str], cue_texts: list[str]) -> dict[int, int]:
    """Lyric line index -> cue index, by fuzzy order-preserving alignment.

    Needleman-Wunsch on per-line similarity rather than exact block matching:
    when a chorus appears twice on both sides but the first instances differ
    slightly, exact matching pairs instance 2 with instance 1 and shifts every
    cue by a whole chorus.
    """
    a = [normalize_line(t) for t in lyric_lines]
    b = [normalize_line(t) for t in cue_texts]
    n, m = len(a), len(b)
    sim = [[0.0] * m for _ in range(n)]
    for i in range(n):
        if not a[i]:
            continue
        sm = difflib.SequenceMatcher(autojunk=False)
        sm.set_seq2(a[i])
        for j in range(m):
            if not b[j]:
                continue
            sm.set_seq1(b[j])
            if sm.real_quick_ratio() < _MAP_MIN_RATIO or sm.quick_ratio() < _MAP_MIN_RATIO:
                continue
            ratio = sm.ratio()
            if ratio >= _MAP_MIN_RATIO:
                sim[i][j] = ratio

    # h[i][j]: best score aligning a[:i] with b[:j].
    h = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            best = h[i - 1][j - 1] + sim[i - 1][j - 1] if sim[i - 1][j - 1] else None
            skip = max(h[i - 1][j], h[i][j - 1]) - _MAP_GAP_COST
            h[i][j] = skip if best is None or skip > best else best

    mapping: dict[int, int] = {}
    i, j = n, m
    while i > 0 and j > 0:
        if sim[i - 1][j - 1] and h[i][j] == h[i - 1][j - 1] + sim[i - 1][j - 1]:
            mapping[i - 1] = j - 1
            i -= 1
            j -= 1
        elif h[i - 1][j] >= h[i][j - 1]:
            i -= 1
        else:
            j -= 1
    return mapping


def cue_spans_for_lines(
    timed: list[tuple[float, str]], lyric_lines: list[str]
) -> dict[int, tuple[float, float]]:
    """{lyric line index: (start, end)} for the lines that pair with a timed line."""
    texts, spans = cue_spans(timed)
    return {lid: spans[ci] for lid, ci in map_lines_to_cues(lyric_lines, texts).items()}


class LrclibUnavailable(Exception):
    """LRCLIB could not be asked, which says nothing of whether it has a song."""


def _get_json(url: str, params: dict | None = None) -> list | dict | None:
    """LRCLIB's answer, None if it has no such entry; raises LrclibUnavailable."""
    try:
        response = requests.get(
            url, params=params, headers={"User-Agent": _USER_AGENT}, timeout=_TIMEOUT_S
        )
        if response.status_code == requests.codes.not_found:
            return None
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as e:
        raise LrclibUnavailable(f"{url} {params or ''} failed: {e}") from e


def _search(params: dict) -> list[dict]:
    results = _get_json(SEARCH_URL, params)
    return results if isinstance(results, list) else []


def get_entry(lrclib_id: int) -> dict | None:
    """One LRCLIB entry by its id, or None if it has no timed lyrics."""
    entry = _get_json(f"{ENTRY_URL}/{lrclib_id}")
    return entry if isinstance(entry, dict) and entry.get("syncedLyrics") else None


def search_lrclib(query: str) -> list[dict]:
    """LRCLIB's matches for a free-text query, for a page to list: none if it
    cannot be asked."""
    try:
        return query_lrclib(query)
    except LrclibUnavailable as e:
        logging.warning(f"LRCLIB: {e}")
        return []


def query_lrclib(query: str) -> list[dict]:
    """LRCLIB's matches for a free-text query, with timed lyrics only; raises
    LrclibUnavailable."""
    # A guest's name is in the entry, but "ft." may be written "feat." there. Nobody is
    # named after the one in "Little Feat - Willin'".
    query = " ".join(_FEATURING.sub(" ", query).split())
    return [r for r in _search({"q": query}) if r.get("syncedLyrics") and not r.get("instrumental")]


def clean_key(track: str, artist: str) -> tuple[str, str]:
    """Tidy a title and artist for a structured search: no feature credits or
    trailing qualifiers. Falls back to the original if cleaning empties one."""
    clean_track = _strip_trailing_parens(_FEAT.sub("", track))
    clean_artist = _strip_trailing_parens(_FEAT.sub("", artist))
    return clean_track or track.strip(), clean_artist or artist.strip()


def _strip_trailing_parens(text: str) -> str:
    previous = None
    while previous != text:
        previous = text
        text = _TRAILING_PAREN.sub("", text).strip()
    return text


def search_track(track: str, artist: str) -> list[dict]:
    """LRCLIB's records for a title and artist (a Genius pick's), timed or not."""
    track, artist = clean_key(track, artist)
    try:
        results = _search({"track_name": track, "artist_name": artist})
    except LrclibUnavailable as e:  # the lyrics do without its timing
        logging.warning(f"LRCLIB: {e}")
        return []
    time.sleep(_POLITE_SLEEP_S)
    return results


def select_candidate(records: list[dict], sheet: list[str], duration: float | None) -> dict | None:
    """The timed record whose lines best pair with the lyric sheet, ties going
    to the one nearest the video's length.

    No timing is judged here: the prior's own anchor check does that, so a
    record with the right words but the wrong timing is ignored there.
    """
    best, best_key = None, None
    for record in records:
        if not record.get("syncedLyrics"):
            continue
        texts, _ = cue_spans(parse_lrc(record["syncedLyrics"]))
        if not texts:
            continue
        rate = len(map_lines_to_cues(sheet, texts)) / len(sheet) if sheet else 0.0
        try:
            length = float(record.get("duration") or 0.0)
        except (TypeError, ValueError):
            length = 0.0
        key = (rate, -abs(length - duration) if duration is not None else 0.0)
        if best_key is None or key > best_key:
            best, best_key = record, key
    return best
