"""Timed lyrics for songs whose video shows none, with romaji and kana for Japanese.

Karaoke tracks have no vocals to transcribe, so lyrics come from LRCLIB, an
open database of lyrics timed line by line. Those timings follow the original
recording, and a karaoke video rarely starts where the recording does (title
cards, a longer intro). So the original is fetched from YouTube too and the two
are lined up by their harmony (the chroma the singing scores use): music in
the same key at the same moment has the same chords, vocals or not.

Lookups run once per song, at download or on first play, one at a time in the
background. The TV shows them only when someone turns them on, per song.
"""

import difflib
import json
import logging
import re
import tempfile
import zlib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from statistics import median

import numpy as np
from gevent import get_hub, sleep, spawn

from ganja.lib import duet, japanese, pitch
from ganja.lib.events import EventSystem
from ganja.lib.karaoke_database import KaraokeDatabase
from ganja.lib.lrclib import LrclibUnavailable, get_entry, parse_lrc, query_lrclib
from ganja.lib.metadata_parser import normalize_for_comparison
from ganja.lib.score_keeper import decode_audio
from ganja.lib.word_match import are_words_of
from ganja.lib.youtube_dl import download_audio, get_search_results

JAPANESE_MODES = ["off", "on", "romaji", "kana"]
OTHER_MODES = ["off", "on"]

# A title saying a recording has no lead vocals, so no words are sung in it.
# "inst" only as a word of its own: "Against All Odds" is a song.
NO_VOCALS_TITLE = re.compile(
    r"karaoke|instrumental|(?<![a-z])inst(?![a-z])|off\s*vocal|カラオケ|ニコカラ|オフボーカル",
    re.IGNORECASE,
)

_LATIN_LETTER = re.compile(r"[a-z\u00c0-\u024f]", re.IGNORECASE)
# Words of a search that say nothing of whose song it is, or which.
_SMALL = {"the", "of", "and", "an", "in", "on", "to", "by", "feat", "ft"}
# A song with more of its lines than this in another script is sung in both.
_MAX_STRAY_SHARE = 0.1
# A few lines of English pass for romaji: "no, no, no".
_ROMAJI_LINES_SHARE = 0.2
# How much nearer the video's length an entry in an unwanted script must be to win.
_UNWANTED_SCRIPT_GAP_S = 2.0
# The same for a duet's entry that does not say who sings what, if another does.
_UNNAMED_SINGERS_GAP_S = 2.0
# What an entry that does not say how long its recording runs counts as being off.
_UNKNOWN_LENGTH_GAP_S = 5.0
# The same for one with verses missing: less of the words than this, next to the
# usual entry for a recording this near in length.
_WHOLE = 0.85
_SAME_RECORDING_S = 4.0
_VERSES_MISSING_GAP_S = 5.0
# And for one that has this many lines no longer than this: whoever timed it ran
# out of song, as with an edit's length given to the whole song's lyrics.
_RUSHED_LINES = 5
_RUSHED_S = 0.5
_RUSHED_GAP_S = 5.0
# Two entries are of one song when their words are this alike, 0-1.
_SAME_WORDS = 0.8

# How far apart the karaoke video and the original may start, either way.
_MAX_OFFSET_S = 60.0
# How much more than their lengths differ two recordings may start apart.
_OFFSET_SLACK_S = 15.0
# The original found on YouTube must be within this of the lyrics' duration,
# or it is a different cut and its timings would not carry over.
_ORIGINAL_DURATION_SLACK_S = 4.0
_GUESTS = re.compile(r"\b(?:feat|ft|featuring|with|duet)\b(.*)", re.IGNORECASE)
# The best alignment must beat the best one elsewhere by this ratio to be
# trusted; measured peaks run 2-3x, a song against a different song ~1.1x.
_MIN_PEAK_RATIO = 1.4
# Search results tried against the video when looking for an original by name.
_MAX_ORIGINALS_TRIED = 3
# Lags this close to the best (in chroma rows) are the same peak, not a rival.
_PEAK_WIDTH_ROWS = 20
# LRCLIB is now and then too busy to answer: how often to ask, and how far apart.
_LRCLIB_ATTEMPTS = 3
_LRCLIB_WAIT_S = 5


@dataclass
class Found:
    """What a lookup found: the lyrics row JSON, how far to shift it, and the
    YouTube URL of the original recording it was lined up against, if any."""

    lyrics: str
    offset: float
    original: str | None = None


@dataclass
class Aligned:
    """An original recording found on YouTube and where it sits against the video."""

    url: str
    offset: float


def build_lyrics(lines: list[tuple[float, str]]) -> dict:
    """The stored form: each line with its romaji, kana and furigana when the
    song is Japanese, so playing it works nothing out."""
    lyrics = {
        "japanese": any(japanese.is_japanese(text) for _, text in lines),
        "lines": [{"t": start, "text": text} for start, text in lines],
    }
    if lyrics["japanese"]:
        add_readings(lyrics)
    return lyrics


def add_readings(lyrics: dict) -> None:
    """Give each line of Japanese lyrics its romaji, kana and furigana."""
    for line in lyrics["lines"]:
        text = line["text"]
        line["romaji"] = japanese.to_romaji(text) if text else ""
        line["kana"] = japanese.to_kana(text) if text else ""
        line["segments"] = japanese.segments(text)
    lyrics["readings"] = japanese.READINGS_VERSION


def pick_entry(results: list[dict], query: str, duration: float | None) -> dict | None:
    """The entry most likely to be this song.

    It must share its title with the query; one sharing the artist too wins,
    then the one nearest the video's length, then LRCLIB's own order. The title's
    own words name no artist: some entries have the title in the artist's place. One with
    a few lines in a script the rest is not in, which most cannot sing from,
    gives way to one of nearly the same length without. So does one in romaji to
    one in Japanese, which is what is heard in the vocals and has romaji made for it,
    a duet's to one that names its singers, and one with verses missing to a whole one.
    """
    query_norm = normalize_for_comparison(query)

    def matches(field: str, words: str = query_norm) -> bool:
        norm = normalize_for_comparison(field)
        return bool(norm) and (
            norm in words
            or any(word in norm for word in words.split() if len(word) >= 2 and word not in _SMALL)
        )

    def matches_artist(entry: dict) -> bool:
        title_words = Counter(normalize_for_comparison(entry.get("trackName", "")).split())
        others = []
        for word in query_norm.split():
            if title_words[word]:
                title_words[word] -= 1  # once: "Bad Company" is by Bad Company
            else:
                others.append(word)
        return matches(entry.get("artistName", ""), " ".join(others))

    def misfit(entry: dict) -> float:
        lrc = entry.get("syncedLyrics", "")
        unwanted = _has_stray_script(lrc) or (in_japanese and _is_romaji(lrc))
        unnamed = is_duet and not _names_singers(entry)
        in_part = _length_sung(entry) < _WHOLE * usual_length
        return (
            _length_gap(entry, duration)
            + (_UNWANTED_SCRIPT_GAP_S if unwanted else 0)
            + (_UNNAMED_SINGERS_GAP_S if unnamed else 0)
            + (_VERSES_MISSING_GAP_S if in_part else 0)
            + (_RUSHED_GAP_S if _is_rushed(entry) else 0)
        )

    named = [
        r
        for r in results
        if matches(r.get("trackName", "")) and not NO_VOCALS_TITLE.search(r.get("trackName", ""))
    ]
    in_japanese = any(japanese.is_japanese(r.get("syncedLyrics", "")) for r in named)
    is_duet = any(map(_names_singers, named))
    as_long = [r for r in named if _length_gap(r, duration) <= _SAME_RECORDING_S]
    usual_length = median(map(_length_sung, as_long)) if as_long else 0
    candidates = [(not matches_artist(r), misfit(r), i, r) for i, r in enumerate(named)]
    return min(candidates, key=lambda c: c[:3])[3] if candidates else None


def _has_stray_script(lrc: str) -> bool:
    """Whether a few lines of lyrics in Latin letters are in other ones alone:
    "Bohemian Rhapsody" with its "Bismillah" in Arabic."""
    lines = [text for _, text in parse_lrc(lrc) if any(c.isalpha() for c in text)]
    strays = sum(not _LATIN_LETTER.search(text) for text in lines)
    return 0 < strays <= _MAX_STRAY_SHARE * len(lines)


def _is_romaji(lrc: str) -> bool:
    """Whether the Japanese in an entry, which may be mostly English, is in romaji."""
    texts = [text for _, text in parse_lrc(lrc) if text]
    if japanese.is_romaji(" ".join(texts)):
        return True
    return not japanese.is_japanese(lrc) and sum(
        map(japanese.is_romaji, texts)
    ) > _ROMAJI_LINES_SHARE * len(texts)


def _is_rushed(entry: dict) -> bool:
    starts = [start for start, text in parse_lrc(entry.get("syncedLyrics") or "") if text]
    rushed = sum(0 < after - start < _RUSHED_S for start, after in zip(starts, starts[1:]))
    return rushed >= _RUSHED_LINES


def _length_sung(entry: dict) -> float:
    """How much an entry has to sing, in syllables or so, whichever script it is in."""
    return sum(japanese.syllables(text) for _, text in parse_lrc(entry.get("syncedLyrics") or ""))


def _credits(entry: dict) -> str:
    """The singers of an entry. Of its title, only guests: the "(Ho)" and "(Hey)"
    of "Ho Hey" are no singers."""
    guests = _GUESTS.search(entry.get("trackName", ""))
    return f"{entry.get('artistName', '')} {guests[1] if guests else ''}"


def _names_singers(entry: dict) -> bool:
    texts = [text for _, text in parse_lrc(entry.get("syncedLyrics", ""))]
    return duet.read_names(texts, _credits(entry)) is not None


def _with_singers(entry: dict) -> dict:
    """The entry, or another of the same recording that names a duet's singers.

    A song from Japan entered by its title in Latin letters has its own in the
    artist's place, and that finds the entries people in Japan made.
    """
    title = entry.get("artistName", "")
    if _names_singers(entry) or not japanese.is_japanese(title):
        return entry
    words = _all_words(entry)
    for other in _ask_lrclib(query_lrclib, title):
        if (
            _length_gap(other, entry.get("duration")) <= _UNNAMED_SINGERS_GAP_S
            and _names_singers(other)
            and _same_words(words, _all_words(other))
        ):
            return other
    return entry


def _same_words(a: str, b: str) -> bool:
    return difflib.SequenceMatcher(None, a, b, False).ratio() >= _SAME_WORDS


def _all_words(entry: dict) -> str:
    """An entry's lyrics as letters alone, without the singers' names."""
    texts = [text for _, text in parse_lrc(entry["syncedLyrics"])]
    named = duet.read_names(texts, _credits(entry))
    return "".join(c for text in (named[0] if named else texts) for c in text if c.isalnum())


def _length_gap(entry: dict, duration: float | None) -> float:
    if not duration:
        return 0.0
    if not entry.get("duration"):
        return _UNKNOWN_LENGTH_GAP_S
    sung = [start for start, text in parse_lrc(entry.get("syncedLyrics") or "") if text]
    # Timed to another recording than it says, if it goes on past its end.
    return max(abs(entry["duration"] - duration), max(sung, default=0) - duration)


def alignment_offset(karaoke: np.ndarray, original: np.ndarray) -> float | None:
    """Seconds the karaoke track runs behind the original, or None if they do not match.

    Both are chroma from pitch.backing_chroma. Every transposition is tried,
    since karaoke tracks are sometimes in a different key from the record. One
    starting much later than the other must be longer too: a song that repeats
    itself lines up with itself a verse away as well.
    """
    a, b = _comparable(karaoke), _comparable(original)
    if len(a) == 0 or len(b) == 0:
        return None
    max_lag = int(_MAX_OFFSET_S / pitch.CHROMA_HOP_S)
    best_scores, best_lag = None, 0
    for shift in range(12):
        lags, scores = _cross_correlate(a, np.roll(b, shift, axis=1), max_lag)
        if best_scores is None or scores.max() > best_scores.max():
            best_scores, best_lag = scores, lags[np.argmax(scores)]
    elsewhere = best_scores[np.abs(lags - best_lag) > _PEAK_WIDTH_ROWS]
    peak = best_scores.max()
    if peak <= 0 or (len(elsewhere) and peak < _MIN_PEAK_RATIO * max(elsewhere.max(), 1e-9)):
        return None
    if (abs(best_lag) - abs(len(a) - len(b))) * pitch.CHROMA_HOP_S > _OFFSET_SLACK_S:
        return None
    return round(float(best_lag * pitch.CHROMA_HOP_S), 2)


def _comparable(chroma: np.ndarray) -> np.ndarray:
    """Chroma rows as unit-length contrast vectors, centred so silence scores nothing."""
    standout = np.clip(chroma - np.median(chroma, axis=1, keepdims=True), 0, None)
    unit = standout / (np.linalg.norm(standout, axis=1, keepdims=True) + 1e-9)
    return unit - unit.mean(axis=0)


def _cross_correlate(a: np.ndarray, b: np.ndarray, max_lag: int) -> tuple[np.ndarray, np.ndarray]:
    """Mean similarity of a[i + lag] to b[i] for each lag in +-max_lag."""
    size = 1 << int(np.ceil(np.log2(len(a) + len(b))))
    spectrum = np.fft.rfft(a, size, axis=0) * np.conj(np.fft.rfft(b, size, axis=0))
    full = np.fft.irfft(spectrum.sum(axis=1), size)
    lags = np.arange(-max_lag, max_lag + 1)
    overlap = np.minimum(len(a) - lags, len(b)) - np.maximum(0, -lags)
    return lags, full[lags % size] / np.maximum(overlap, 1)


def find_original(entry: dict) -> list[str]:
    """YouTube URLs that may be the recording the lyrics were timed against, best first."""
    query = f"{entry.get('artistName', '')} {entry.get('trackName', '')}".strip()
    try:
        results = get_search_results(query)
    except Exception as e:  # yt-dlp failing must not fail the lookup
        logging.warning(f"Lyrics: no original found for {query!r}: {e}")
        return []
    urls = []
    for result in results:
        seconds = duration_seconds(result.duration)
        if seconds is None or NO_VOCALS_TITLE.search(result.title):
            continue
        if abs(seconds - (entry.get("duration") or 0)) <= _ORIGINAL_DURATION_SLACK_S:
            urls.append(result.url)
    return urls[:_MAX_ORIGINALS_TRIED]


def duration_seconds(duration: str) -> int | None:
    """'4:22' to 262."""
    minutes, _, seconds = duration.partition(":")
    return int(minutes) * 60 + int(seconds) if minutes.isdigit() and seconds.isdigit() else None


def measure_offset(
    song_path: str, entry: dict, run: Callable = lambda f, *args: f(*args)
) -> Aligned | None:
    """Line the lyrics up with this video: the original they follow, and the
    seconds to add to their timings."""
    # The first match can be age-restricted or region-locked; try the next.
    for url in find_original(entry):
        offset = align_to(song_path, url, run)
        if offset is not None:
            return Aligned(url, offset)
    return None


def align_to(song_path: str, url: str, run: Callable = lambda f, *args: f(*args)) -> float | None:
    """Seconds this video runs behind the recording at url, or None if they do not match."""
    with tempfile.TemporaryDirectory(prefix="ganja-lyrics-") as tmp:
        original_path = download_audio(url, tmp)
        if original_path is None:
            return None
        original, karaoke = decode_audio(original_path), decode_audio(song_path)
        if original is None or karaoke is None:
            return None
        return run(
            lambda: alignment_offset(pitch.backing_chroma(karaoke), pitch.backing_chroma(original))
        )


def locate_original(
    song_path: str,
    query: str,
    duration: float | None,
    run: Callable = lambda f, *args: f(*args),
) -> Aligned | None:
    """Find the original recording of a song by searching YouTube for it.

    For songs with no lyrics entry to say which recording to look for: each
    likely result is tried against the video, and the first whose music lines
    up with it is taken. A cover or another song does not line up.
    """
    try:
        results = get_search_results(query)
    except Exception as e:  # yt-dlp failing must not fail the lookup
        logging.warning(f"Original: search for {query!r} failed: {e}")
        return None
    tried = 0
    for result in results:
        seconds = duration_seconds(result.duration)
        if seconds is None or NO_VOCALS_TITLE.search(result.title):
            continue
        if duration and abs(seconds - duration) > _MAX_OFFSET_S:
            continue
        offset = align_to(song_path, result.url, run)
        if offset is not None:
            logging.info(f"Original: {result.title!r} lines up, {offset:+.1f}s against the video")
            return Aligned(result.url, offset)
        tried += 1
        if tried >= _MAX_ORIGINALS_TRIED:
            break
    return None


def _ask_lrclib(ask: Callable, what: str | int):
    """LRCLIB's answer, asking again if it does not give one; raises
    LrclibUnavailable in the end, so the song is looked up another time."""
    for attempt in range(1, _LRCLIB_ATTEMPTS + 1):
        try:
            return ask(what)
        except LrclibUnavailable as e:
            if attempt == _LRCLIB_ATTEMPTS:
                raise
            logging.info(f"Lyrics: asking LRCLIB again: {e}")
            sleep(_LRCLIB_WAIT_S)


def find_lyrics(
    song_path: str,
    query: str,
    duration: float | None,
    run: Callable = lambda f, *args: f(*args),
    lrclib_id: int | None = None,
) -> Found | None:
    """Look a song up and line its lyrics up with the video; None if not found.
    Raises LrclibUnavailable if that could not be told.

    The LRCLIB entry someone picked is taken over the search's best match.
    """
    entry = _ask_lrclib(get_entry, lrclib_id) if lrclib_id is not None else None
    if entry is None:
        entry = pick_entry(_ask_lrclib(query_lrclib, query), query, duration)
        if entry is not None:
            entry = _with_singers(entry)
    if entry is None:
        logging.info(f"Lyrics: none found for {query!r}")
        return None
    lines = parse_lrc(entry["syncedLyrics"])
    if not any(text for _, text in lines):
        return None
    named = duet.read_names([text for _, text in lines], _credits(entry))
    if named:
        lines = [(start, text) for (start, _), text in zip(lines, named[0])]
    lyrics = run(build_lyrics, lines)
    if named:
        for line, parts in zip(lyrics["lines"], named[1]):
            line["parts"] = parts
        lyrics["singers"] = named[2]
    lyrics["source"] = {"lrclib_id": entry.get("id"), "duration": entry.get("duration")}
    try:
        aligned = measure_offset(song_path, entry, run)
    except Exception:  # the lyrics are found, and can be timed without it
        logging.exception("Lyrics: could not line them up with the original")
        aligned = None
    lyrics["aligned"] = aligned is not None
    logging.info(
        f"Lyrics: found {entry.get('trackName')!r} by {entry.get('artistName')!r}"
        + (f", {aligned.offset:+.1f}s against the video" if aligned else ", unaligned")
    )
    return Found(
        lyrics=json.dumps(lyrics, ensure_ascii=False),
        offset=aligned.offset if aligned else 0.0,
        original=aligned.url if aligned else None,
    )


def find_entry_heard(
    queries: list[str],
    duration: float | None,
    heard: str,
    run: Callable = lambda f, *args: f(*args),
) -> dict | None:
    """The LRCLIB entry with the words heard in a song's vocals, once the best
    match by name turned out to be another song. Each half of a "title - artist"
    query is searched too, as one of the two may be what misled the search."""
    searches = queries + [half for query in queries for half in re.split(r"\s+-\s+", query)]
    for search in dict.fromkeys(searches):
        right = [
            entry
            for entry in _ask_lrclib(query_lrclib, search)
            if run(are_words_of, [text for _, text in parse_lrc(entry["syncedLyrics"])], heard)
        ]
        if right:
            return pick_entry(right, search, duration) or right[0]
    return None


def in_thread(f: Callable, *args):
    """Run CPU-bound work off the gevent loop, so the server keeps answering."""
    return get_hub().threadpool.apply(f, args)


def next_in_line(
    pending: list[str], now_playing: str | None, queue_position: Callable[[str], int | None]
) -> str:
    """Take the next song to work on from pending: the one playing, then songs
    in the singing queue in their order, then the rest as they came."""
    if now_playing in pending:
        pending.remove(now_playing)
        return now_playing
    queued = [
        (pos, i) for i, song in enumerate(pending) if (pos := queue_position(song)) is not None
    ]
    return pending.pop(min(queued)[1] if queued else 0)


class LyricsManager:
    """Looks up each song's lyrics once and keeps how the room wants them shown."""

    def __init__(
        self,
        db: KaraokeDatabase,
        events: EventSystem,
        get_now_playing: Callable[[], str | None],
        get_query: Callable[[str, dict], str],
        get_duration: Callable[[str], float | None],
        notify: Callable[[], None],
        is_enabled: Callable[[str], bool] = lambda song: True,
        find: Callable[..., Found | None] = find_lyrics,
        find_heard: Callable[..., dict | None] = find_entry_heard,
        spawn: Callable = spawn,
        run: Callable = in_thread,
        queue_position: Callable[[str], int | None] = lambda song: None,
    ) -> None:
        self._db = db
        self._queue_position = queue_position
        self._events = events
        self._get_now_playing = get_now_playing
        self._get_query = get_query
        self._get_duration = get_duration
        self._notify = notify
        self._is_enabled = is_enabled
        self._find = find
        self._find_heard = find_heard
        self._spawn = spawn
        self._run = run
        self._pending: list[str] = []
        self._picked: dict[str, int] = {}
        self._searching: str | None = None
        self._working = False
        # The duet whose mics take each other's part, until another song plays.
        self._swapped: str | None = None
        events.on("playback_started", self._on_playback_started)
        events.on("song_path_changed", self._on_path_changed)

    def _on_path_changed(self, old_path: str, new_path: str) -> None:
        """Carry a renamed song's lookup over to its new path."""
        if old_path in self._picked:
            self._picked[new_path] = self._picked.pop(old_path)
        if old_path in self._pending:
            self._pending[self._pending.index(old_path)] = new_path
        elif old_path == self._searching:
            self.request(new_path)

    def _on_playback_started(self) -> None:
        song = self._get_now_playing()
        if song != self._swapped:
            self._swapped = None
        if song:
            self.request(song)

    def request(self, song_path: str) -> None:
        """Look a song's lyrics up in the background, unless that has been done."""
        if not self._is_enabled(song_path) or self.is_looking_up(song_path):
            return
        row = self._db.get_lyrics(song_path)
        if row is None or row["status"] is not None:
            return
        self._pending.append(song_path)
        if not self._working:
            self._working = True
            self._spawn(self._work)

    def is_looking_up(self, song_path: str) -> bool:
        """Whether a song's lookup is under way or waiting its turn."""
        return song_path == self._searching or song_path in self._pending

    def pick(self, song_path: str, lrclib_id: int) -> None:
        """Have a song's next lookup take this LRCLIB entry, whatever it had before."""
        self._picked[song_path] = lrclib_id
        self._db.forget_lyrics(song_path)

    def _work(self) -> None:
        try:
            while self._pending:
                # The song playing, then those queued to sing: someone may be waiting.
                song = self._searching = next_in_line(
                    self._pending, self._get_now_playing(), self._queue_position
                )
                self._changed(song)
                try:
                    self._look_up(song)
                except LrclibUnavailable as e:  # looked up again when next played
                    logging.warning(f"Lyrics: could not look {song} up: {e}")
                except Exception:  # one bad song must not stop the rest
                    logging.exception(f"Lyrics: lookup failed for {song}")
                finally:
                    self._searching = None
                self._changed(song)
                # The note chart is made from the original the lookup found.
                self._events.emit("lyrics_looked_up", song)
        finally:
            self._working = False

    def _look_up(self, song_path: str) -> None:
        row = self._db.get_lyrics(song_path)
        if row is None:
            return
        picked = self._picked.get(song_path)
        found = self._find(
            song_path,
            self._get_query(song_path, row),
            self._get_duration(song_path),
            self._run,
            picked,
        )
        if self._picked.get(song_path) != picked:
            # Another entry was picked, or the song renamed, as this one was found.
            self._look_up(song_path)
            return
        self._picked.pop(song_path, None)
        self._store(song_path, found)
        if found is not None and picked is not None:
            # Picked to be sung from, even if the song turns out to have no
            # vocals for the pipeline to time them to.
            self._db.set_lyrics_display(song_path, "on", found.offset)

    def _store(self, song_path: str, found: Found | None) -> None:
        if found is None:
            self._db.set_lyrics(song_path, None)
            return
        self._db.set_lyrics(song_path, found.lyrics, found.offset)
        if found.original:
            self._db.set_original(song_path, found.original, found.offset)

    def replace_wrong(self, song_path: str, heard: str) -> None:
        """Drop lyrics that are another song's, for ones with the words heard if
        there are any."""
        row = self._db.get_lyrics(song_path)
        if row is None:
            return
        self._store(song_path, None)
        # By the file's name too: the metadata found may be the other song's.
        queries = [self._get_query(song_path, row), self._get_query(song_path, {})]
        duration = self._get_duration(song_path)
        try:
            entry = self._find_heard(queries, duration, heard, self._run)
            if entry is None:
                logging.info("Lyrics: no others found with the words heard")
                return
            found = self._find(song_path, queries[0], duration, self._run, entry["id"])
        except LrclibUnavailable as e:
            logging.warning(f"Lyrics: could not look for others: {e}")
            return
        self._store(song_path, found)

    def name_singers(self, song_path: str, lines: list[str]) -> dict | None:
        """For a song with these published lyrics, ones that name a duet's singers
        too, as a lyrics row not stored; None if there are none. A song made before
        singers were told apart has its lyrics without them."""
        query = self._get_query(song_path, self._db.get_lyrics(song_path) or {})
        duration = self._get_duration(song_path)
        try:
            entry = pick_entry(_ask_lrclib(query_lrclib, query), query, duration)
            entry = entry and _with_singers(entry)
            if entry is None or not _names_singers(entry):
                return None
            words = "".join(c for line in lines for c in line if c.isalnum())
            if not _same_words(words, _all_words(entry)):
                return None
            found = self._find(song_path, query, duration, self._run, entry["id"])
        except LrclibUnavailable as e:
            logging.warning(f"Lyrics: could not look for a duet's singers: {e}")
            return None
        return {"lyrics": found.lyrics, "offset": found.offset} if found else None

    def _changed(self, song_path: str) -> None:
        if song_path == self._get_now_playing():
            self._notify()

    def state(self, song_path: str | None) -> dict | None:
        """What the phone needs to show the lyrics controls for a song."""
        if not song_path:
            return None
        row = self._db.get_lyrics(song_path)
        if row is None:
            return None
        if self.is_looking_up(song_path):
            status = "searching"
        else:
            status = row["status"]
        lyrics = json.loads(row["lyrics"]) if row["lyrics"] else {}
        modes = JAPANESE_MODES if lyrics.get("japanese") else OTHER_MODES
        is_duet = any(line.get("parts") for line in lyrics.get("lines", []))
        return {
            "status": status,
            "modes": modes,
            "mode": row["mode"] if row["mode"] in modes else "off",
            "offset": row["offset"],
            # Changes when the lyrics do (timed again by the karaoke pipeline,
            # say), so the TV fetches them again.
            "version": zlib.crc32(row["lyrics"].encode()) if row["lyrics"] else None,
            # In a duet (duet.py), the singers' names if known, and whether mic 1
            # takes the second part rather than the first.
            "duet": (
                {"singers": lyrics.get("singers"), "swapped": song_path == self._swapped}
                if is_duet
                else None
            ),
        }

    def lines(self, song_path: str | None) -> dict | None:
        """A song's lyrics for the TV to show, or None if it has none."""
        row = self._db.get_lyrics(song_path) if song_path else None
        if not row or not row["lyrics"]:
            return None
        lyrics = json.loads(row["lyrics"])
        if lyrics.get("japanese") and lyrics.get("readings") != japanese.READINGS_VERSION:
            self._run(add_readings, lyrics)
            stored = json.dumps(lyrics, ensure_ascii=False)
            self._db.set_lyrics(song_path, stored, row["offset"])
        return {"japanese": lyrics.get("japanese", False), "lines": lyrics["lines"]}

    def set_mode(self, song_path: str, mode: str) -> bool:
        state = self.state(song_path)
        if state is None or mode not in state["modes"]:
            return False
        self._db.set_lyrics_display(song_path, mode, state["offset"])
        self._notify()
        return True

    def nudge(self, song_path: str, seconds: float) -> bool:
        """Move the lyrics later (+) or earlier (-) against the video."""
        state = self.state(song_path)
        if state is None:
            return False
        offset = round(max(-_MAX_OFFSET_S, min(_MAX_OFFSET_S, state["offset"] + seconds)), 2)
        self._db.set_lyrics_display(song_path, state["mode"], offset)
        self._notify()
        return True

    def swap_parts(self, song_path: str) -> bool:
        """Have the two mics of a duet take each other's part."""
        state = self.state(song_path)
        if state is None or not state["duet"]:
            return False
        self._swapped = None if state["duet"]["swapped"] else song_path
        self._notify()
        return True

    def retry(self, song_path: str) -> None:
        """Look again for a song where nothing was found."""
        row = self._db.get_lyrics(song_path)
        if row is not None and row["status"] == "missing":
            self._db.forget_lyrics(song_path)
            self.request(song_path)
