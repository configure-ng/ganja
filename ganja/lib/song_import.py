"""Adding many songs at once from a list: reading the list, and finding each song.

A song on the list is matched to a YouTube video and, if it is to be made
karaoke, to its lyrics. Song lengths tell versions of a song apart: LRCLIB
knows how long each version it has lyrics for runs, so the video nearest the
usual length is most likely the plain studio recording, and the lyrics nearest
that video's length are the ones timed to it.
"""

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from statistics import median

from flask_babel import gettext as _
from marshmallow import Schema, ValidationError, fields, validate, validates_schema

from ganja.lib.genius import GeniusClient, GeniusHit
from ganja.lib.lrclib import search_lrclib
from ganja.lib.lyrics import NO_VOCALS_TITLE, duration_seconds, pick_entry
from ganja.lib.metadata_parser import normalize_for_comparison, regex_tidy
from ganja.lib.youtube_dl import (
    SearchResult,
    canonical_youtube_url,
    get_search_results,
    get_video,
)

MAX_SONGS = 500
_MAX_TEXT = 200

# How many videos are offered for a song.
_VIDEOS_OFFERED = 6
# Lyrics must name this share of the words asked for to be taken as the song's.
_MIN_COVERAGE = 0.6
# Lyrics found by the title alone must run within this of a video found.
_SAME_LENGTH_S = 3

# What a video that is not the plain recording says in its title.
_VARIANT = re.compile(
    r"\b(?:live|cover(?:ed)?|remix|acoustic|unplugged|reaction|tutorial|lesson|nightcore"
    r"|sped up|slowed|8d|mashup|tribute|performed by|concert|festival|rehearsal|medley"
    r"|the first take|traduc\w*|translat\w*)\b"
    r"|歌ってみた|弾いてみた|踊ってみた|うたスキ|カバー|ライブ",
    re.IGNORECASE,
)

# What counts against a video, in places down YouTube's results; a second off
# the song's usual length counts as one place.
_VARIANT_COST = 25
_WRONG_VOCALS_COST = 40
_MISSING_WORDS_COST = 40
_MAX_LENGTH_COST = 60


class SongListError(Exception):
    """The list could not be read; the message is for whoever wrote it."""


class SongSchema(Schema):
    """One song: as written in a list, and as sent back to be downloaded."""

    title = fields.String(load_default="", validate=validate.Length(max=_MAX_TEXT))
    artist = fields.String(load_default="", validate=validate.Length(max=_MAX_TEXT))
    url = fields.String(load_default=None, allow_none=True)
    karaoke = fields.Boolean(load_default=None, allow_none=True)
    # "auto" goes with an lrclib_id or genius_id matched here rather than picked by someone.
    lyrics = fields.String(
        load_default=None,
        allow_none=True,
        validate=validate.OneOf(["auto", "captions", "transcribe"]),
    )
    lrclib_id = fields.Integer(load_default=None, allow_none=True, validate=validate.Range(min=1))
    genius_id = fields.Integer(load_default=None, allow_none=True, validate=validate.Range(min=1))

    @validates_schema
    def check_song(self, data, **kwargs):
        if data["url"]:
            data["url"] = canonical_youtube_url(data["url"])
            if data["url"] is None:
                raise ValidationError(_("Invalid YouTube URL"), "url")
        elif not data["title"].strip():
            # MSG: Error in a list of songs to add: an entry names no song.
            raise ValidationError(_("needs a title or a url"), "title")


def parse_song_list(text: str) -> list[dict]:
    """The songs in a list: JSON, or plain text with a song on each line."""
    text = text.lstrip("﻿").strip()
    entries = _json_entries(text) if text[:1] in ("[", "{") else _line_entries(text)
    if not entries:
        # MSG: Error when a list of songs to add is empty.
        raise SongListError(_("There are no songs in the list."))
    if len(entries) > MAX_SONGS:
        # MSG: Error when a list of songs to add is too long.
        raise SongListError(_("The list is too long: %d songs at most.") % MAX_SONGS)
    return [_load_entry(number, entry) for number, entry in enumerate(entries, 1)]


def _json_entries(text: str) -> list:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        # MSG: Error when a list of songs to add is not valid JSON; %(problem)s is a technical message in English.
        raise SongListError(_("The JSON has a mistake: %(problem)s", problem=str(e))) from e
    entries = data.get("songs") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        # MSG: Error when a JSON file of songs to add has no list in it.
        raise SongListError(_('The JSON must be a list of songs, or have one called "songs".'))
    return entries


def _line_entries(text: str) -> list[str]:
    lines = [line.strip() for line in text.splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


def _load_entry(number: int, entry: object) -> dict:
    if isinstance(entry, str):
        entry = {"url" if re.match(r"https?://", entry) else "title": entry}
    try:
        return SongSchema().load(entry)
    except ValidationError as e:
        problems = "; ".join(f"{name}: {' '.join(said)}" for name, said in e.messages.items())
        # MSG: Error about one song in a list of songs to add; %(number)d is its place in the list.
        raise SongListError(
            _("Song %(number)d: %(problems)s", number=number, problems=problems)
        ) from e


def lyrics_choice(song: dict) -> dict | None:
    """A song's lyrics as the processing pipeline takes them (see StageContext)."""
    if song["genius_id"]:
        choice = {"genius": song["genius_id"]}
        return choice | {"auto": True} if song["lyrics"] == "auto" else choice
    if song["lrclib_id"]:
        choice = {"lrclib_id": song["lrclib_id"]}
        # Lyrics matched here still give way to the video's own captions when the
        # two agree: those are timed to this very video.
        return choice if song["lyrics"] == "auto" else {"source": "lrclib", **choice}
    if song["lyrics"] in ("captions", "transcribe"):
        return {"source": song["lyrics"]}
    return None


@dataclass
class VideoMatch:
    """A video a song may be downloaded from, and the lyrics that fit it best."""

    url: str
    video_id: str
    title: str
    channel: str
    duration: str
    # The LRCLIB entry: its lrclib_id, title, artist and duration.
    lyrics: dict | None


@dataclass
class SongMatch:
    """What was found for a song: videos, best first, and Genius lyrics if LRCLIB has none."""

    query: str
    videos: list[VideoMatch]
    genius: dict | None


def match_song(
    song: dict,
    karaoke: bool,
    genius: GeniusClient,
    search_videos: Callable[[str], list[SearchResult]] = get_search_results,
    find_video: Callable[[str], SearchResult | None] = get_video,
    search_lyrics: Callable[[str], list[dict]] = search_lrclib,
) -> SongMatch:
    """Find a song from a list on YouTube, and its lyrics if it is to be made karaoke.

    A song kept as is comes from a karaoke video, which shows its own lyrics.
    """
    query = f"{song['artist']} {song['title']}".strip()
    if song["url"]:
        video = find_video(song["url"])
        videos = [video] if video else []
        if video and not query:
            query = regex_tidy(video.title)
    else:
        videos = search_videos(query if karaoke else f'{query} "karaoke"')

    entries = _entries_for(query, search_lyrics(query)) if karaoke and query else []
    if karaoke and song["artist"] and song["title"] and not entries:
        entries = _entries_by_title(song["title"], videos, search_lyrics)
    usual = _usual_length(query, entries)
    ranked = sorted(
        enumerate(videos), key=lambda ranked: ranked[0] + _cost(ranked[1], query, karaoke, usual)
    )
    return SongMatch(
        query=query,
        videos=[_video_match(v, query, entries) for _, v in ranked[:_VIDEOS_OFFERED]],
        genius=_genius_match(query, genius) if karaoke and query and not entries else None,
    )


def _coverage(query: str, text: str) -> float:
    """The share of the query's words found in a text."""
    words = [w for w in normalize_for_comparison(query).split() if w not in ("ft", "feat")]
    text = normalize_for_comparison(text)
    return sum(w in text for w in words) / len(words) if words else 0.0


def _entries_for(query: str, entries: list[dict]) -> list[dict]:
    return [
        e
        for e in entries
        if not NO_VOCALS_TITLE.search(e["trackName"])
        and _coverage(query, f"{e['artistName']} {e['trackName']}") >= _MIN_COVERAGE
    ]


def _entries_by_title(
    title: str, videos: list[SearchResult], search_lyrics: Callable[[str], list[dict]]
) -> list[dict]:
    """Entries with this very title that run as long as one of the videos: LRCLIB
    has some Japanese singers by their names in Latin letters alone."""
    lengths = [seconds for v in videos if (seconds := duration_seconds(v.duration))]
    wanted = normalize_for_comparison(title)
    return [
        e
        for e in search_lyrics(title)
        if normalize_for_comparison(e["trackName"]) == wanted
        and any(abs((e.get("duration") or 0) - length) <= _SAME_LENGTH_S for length in lengths)
    ]


def _variants(query: str, text: str) -> set[str]:
    """What a title says it is other than the plain recording, unless asked for."""
    return {v.lower() for v in _VARIANT.findall(text)} - {
        v.lower() for v in _VARIANT.findall(query)
    }


def _usual_length(query: str, entries: list[dict]) -> float | None:
    """How long the plain recording runs, going by the lyrics there are for it."""
    timed = [e for e in entries if e.get("duration")]
    plain = [e for e in timed if not _variants(query, e["trackName"])]
    return median(e["duration"] for e in plain or timed) if timed else None


def _cost(video: SearchResult, query: str, karaoke: bool, usual: float | None) -> float:
    """How unlikely a video is to be the recording wanted."""
    cost = _MISSING_WORDS_COST * (1 - _coverage(query, f"{video.title} {video.channel}"))
    # Karaoke is made from the singer's own recording; as is, from a karaoke video.
    if bool(NO_VOCALS_TITLE.search(video.title)) == karaoke:
        cost += _WRONG_VOCALS_COST
    if _variants(query, video.title):
        cost += _VARIANT_COST
    seconds = duration_seconds(video.duration)
    if usual is not None:
        gap = _MAX_LENGTH_COST if seconds is None else abs(seconds - usual)
        cost += min(gap, _MAX_LENGTH_COST)
    return cost


def _video_match(video: SearchResult, query: str, entries: list[dict]) -> VideoMatch:
    entry = pick_entry(entries, query, duration_seconds(video.duration))
    lyrics = None
    if entry is not None:
        lyrics = {
            "lrclib_id": entry["id"],
            "title": entry["trackName"],
            "artist": entry["artistName"],
            "duration": entry.get("duration"),
        }
    return VideoMatch(video.url, video.video_id, video.title, video.channel, video.duration, lyrics)


def _genius_match(query: str, genius: GeniusClient) -> dict | None:
    """The first Genius song that is surely the one asked for. Genius knows no
    lengths, so it is only turned to when LRCLIB does not have the song."""

    def is_the_song(hit: GeniusHit) -> bool:
        return _coverage(query, f"{hit.artist} {hit.title}") >= _MIN_COVERAGE

    return next((asdict(hit) for hit in genius.search(query) if is_the_song(hit)), None)
