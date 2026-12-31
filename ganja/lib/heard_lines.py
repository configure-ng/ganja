"""Lines to sing from out of what Whisper heard, for a song with no lyrics to be found."""

import re

from ganja.lib import japanese
from ganja.lib.gap_align import syllables

# What Whisper writes for music without words, from the subtitles it learnt by.
_NOT_SUNG = re.compile(
    r"ご[視清]聴|チャンネル登録|(?:次の|この)動画|字幕|구독|시청해|영상에서 만나|자막"
    r"|thank(?:s| you) for watching|subtitles? by|subscribe|amara\.org|^\W*(?:BGM|音楽)\W*$",
    re.IGNORECASE,
)
# More than this is too much to read as one line, and two of at least this are better.
_LONGEST_SYLLABLES = 22
_SHORTEST_SYLLABLES = 5


def lines_heard(lines: list[dict]) -> list[dict]:
    """The transcribed ``lines`` that were sung, long ones cut at their longest pause."""
    return [part for line in lines if not _NOT_SUNG.search(line["text"]) for part in _cut(line)]


def _cut(line: dict) -> list[dict]:
    words = line["words"]
    if syllables(line["text"]) <= _LONGEST_SYLLABLES:
        return [line]
    sung = [syllables(w["word"]) for w in words]
    places = [
        i
        for i in range(1, len(words))
        if min(sum(sung[:i]), sum(sung[i:])) >= _SHORTEST_SYLLABLES
    ]
    if not places:
        return [line]
    middle = sum(sung) / 2
    at = max(
        places,
        key=lambda i: (
            round(words[i]["start"] - words[i - 1]["end"], 1),
            -abs(sum(sung[:i]) - middle),
        ),
    )
    return _cut(_line_of(words[:at], line)) + _cut(_line_of(words[at:], line))


def _line_of(words: list[dict], line: dict) -> dict:
    space = "" if japanese.is_japanese(line["text"]) else " "
    return {
        "text": space.join(w["word"].strip() for w in words),
        "words": words,
        "start": words[0]["start"],
        "end": words[-1]["end"],
    }
