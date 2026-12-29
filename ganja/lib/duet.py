"""Who sings what in a duet, for a colour each on the TV, going by the lyrics.

Some LRCLIB lyrics name the singer where they change, as in "(Danny) I got
chills (Both) they're multiplying", or in capitals on a line of its own; Genius does
over each section, as in "[Verse 1: Sandy]". The names are taken out of the words and kept beside them.
A song whose lyrics name nobody is left as it is: telling the voices apart by
their sound took solo songs for duets.

The names are kept too, as [first's, second's], for the TV to say whose colour
is whose. A line's parts are [letters of the line before it, singer] rows, each lasting
to the next: by letters, as spaces and punctuation are tidied along the way.
"""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

import numpy as np

from ganja.lib.chart import Note

# The lower voice, the higher voice, and the two together.
FIRST, SECOND, BOTH = 1, 2, 3

Parts = list[list[int]]

_BRACKETED = re.compile(
    r"[(（\[【<＜]\s*([^()（）\[\]【】<>＜＞]{1,24}?)\s*[)）\]】>＞]\s*[:：]?\s*"
)
_WITH_COLON = re.compile(r"([^\s:：()（）]{1,24})\s*[:：]\s*")
# Names that say two sing together...
_BOTH = {"2人", "２人", "二人", "ふたり", "男女", "両方", "合唱", "both", "duet"}
# ...and those that do only in lyrics that name singers for certain.
_MAYBE_BOTH = {"全員", "全", "合", "all", "together"}
_BY_VOICE = {"男", "女", "男性", "女性", "男声", "女声", "♂", "♀", "m", "f", "male", "female"}
_JOINED = re.compile(r"\s*(?:[&＆+＋/／,、・()*]|\band\b|\bwith\b)\s*", re.I)
# A name is one when it starts this many lines, and lyrics name their singers
# when this share of the lines starts with one.
_MIN_NAMED = 2
_MIN_NAMED_SHARE = 0.25
# On lines of their own: a longer one is sung, and these are neither of the two.
_LONGEST_HEADING = 24
_BACKING = {"background", "backing", "backing vocals", "chorus", "ensemble"}


# The two people a song is queued for, as in "Ana & Ben" (as lyrics-display.js reads it).
_PEOPLE = re.compile(r"\s*[&＆+/,、]\s*|\s+and\s+", re.I)


@dataclass
class Cast:
    """Who takes which part of the duet playing: the mics as their tags on the TV say."""

    # The singers' names in the lyrics, first and second; empty if not known.
    names: list[str] = field(default_factory=list)
    # Who the song is queued for.
    user: str = ""
    # Mic 1 takes the second part, and mic 2 the first.
    swapped: bool = False

    def part(self, mic: int) -> int | None:
        """The part of the mic with this number; None for one beyond the two."""
        if mic not in (FIRST, SECOND):
            return None
        return FIRST + SECOND - mic if self.swapped else mic

    def name(self, mic: int) -> str | None:
        """Who sings into it, or else whose part they sing; None if neither is known."""
        part = self.part(mic)
        if part is None:
            return None
        people = [name for name in _PEOPLE.split(self.user.strip()) if name]
        if len(people) == 2:
            return people[mic - 1]
        return self.names[part - 1] if self.names else None


def letter_count(text: str) -> int:
    return sum(c.isalnum() for c in text)


def read_names(lines: list[str], credits: str) -> tuple[list[str], list[Parts], list[str]] | None:
    """Lyric lines without the singers' names in them, each line's parts, and the
    two names; None if they do not name the two singers of a duet.

    Backing vocals are in parentheses too, so names must be ones the song is
    credited to, or go with one that can only mean a singer ("both", "2人").
    """
    written = [name for line in lines if (name := _name_at_start(line))]
    starts = Counter(name.casefold() for name in written)
    names = {name for name, count in starts.items() if count >= _MIN_NAMED}
    if sum(starts[name] for name in names) < _MIN_NAMED_SHARE * sum(map(bool, lines)):
        return _read_headings(lines, credits)
    singers = _number_known(names, credits)
    if singers is None:
        return None

    texts, parts, singing = [], [], None
    for line in lines:
        text, line_parts = "", [[0, singing]] if singing else []
        at = 0
        while at < len(line):
            mark = _BRACKETED.match(line, at) or (_WITH_COLON.match(line) if at == 0 else None)
            singer = singers.get(mark[1].casefold()) if mark else None
            if singer is None:
                text += line[at]
                at += 1
                continue
            singing, at = singer, mark.end()
            before = letter_count(text)
            line_parts = [p for p in line_parts if p[0] < before] + [[before, singing]]
        texts.append(text.strip())
        parts.append(line_parts)
    return texts, parts, _as_written(singers, written)


def _read_headings(
    lines: list[str], credits: str
) -> tuple[list[str], list[Parts], list[str]] | None:
    """As read_names, for names in capitals on lines of their own: "PHANTOM"."""
    headings = [
        line.strip(" :") if line.isupper() and len(line) <= _LONGEST_HEADING else ""
        for line in lines
    ]
    counts = Counter(heading.casefold() for heading in headings if heading)
    names = {name for name, count in counts.items() if count >= _MIN_NAMED} - _BACKING
    singers = _number_known(names, credits)
    if singers is None:
        return None
    texts, parts, singing = [], [], None
    for line, heading in zip(lines, headings):
        if heading.casefold() in singers.keys() | _BACKING:
            singing = singers.get(heading.casefold())
            line = ""
        texts.append(line)
        parts.append([[0, singing]] if singing and line else [])
    return texts, parts, _as_written(singers, headings)


def _name_at_start(line: str) -> str | None:
    mark = _BRACKETED.match(line) or _WITH_COLON.match(line)
    return mark[1] if mark and mark.end() < len(line) else None


def _is_credited(name: str, credits: str) -> bool:
    """Whether credits have the name, not just its letters: "Oh" is not in "John"."""
    return re.search(rf"(?<![a-z]){re.escape(name)}(?![a-z])", credits) is not None


def _number(names: Iterable[str]) -> dict[str, int] | None:
    """Which singer each name means, in order; None unless there are two."""
    alone = [n for n in sorted(names) if n not in _BOTH | _MAYBE_BOTH and len(_split(n)) == 1]
    if len(alone) != 2:
        return None
    return {name: BOTH for name in names} | {alone[0]: FIRST, alone[1]: SECOND}


def _number_known(names: set[str], credits: str) -> dict[str, int] | None:
    """As _number, but None too if the names may be no singers'."""
    singers = _number(names)
    if singers is None or names & _BOTH:
        return singers
    alone = [name for name, singer in singers.items() if singer != BOTH]
    known = all(name in _BY_VOICE or _is_credited(name, credits.casefold()) for name in alone)
    return singers if known else None


def _as_written(singers: dict[str, int], written: list[str]) -> list[str]:
    """The first and second singer's names, with the capitals they were given."""
    return [next(n for n in written if singers.get(n.casefold()) == who) for who in (FIRST, SECOND)]


def _split(name: str) -> list[str]:
    return [part for part in _JOINED.split(name) if part]


def read_sections(sections: list[str | None]) -> tuple[list[Parts], list[str]] | None:
    """Each line's parts from the Genius heading it is under ("Verse 1: Sandy"),
    and the two names; None if the headings do not name the two singers of a duet."""
    written = [section.partition(":")[2].strip() if section else "" for section in sections]
    # "Danny, Sandy & Both" are the two of them.
    singing = [set(_split(name.casefold())) - _BOTH - _MAYBE_BOTH for name in written]
    singers = _number(set().union(*singing))
    if singers is None or not any(len(who) == 1 for who in singing):
        return None
    parts = [
        ([[0, singers[min(who)] if len(who) == 1 else BOTH]] if name else [])
        for name, who in zip(written, singing)
    ]
    return parts, _as_written(singers, [part for name in written for part in _split(name)])


def singers_of_words(text: str, words: list[str], parts: Parts) -> list[int | None]:
    """Who sings each of a line's timed words."""
    if sum(map(letter_count, words)) != letter_count(text):
        # The timed words do not spell the line: only one singer's line is sure.
        return [parts[0][1] if len(parts) == 1 else None] * len(words)
    singers, at = [], 0
    for word in words:
        singers.append(next((who for start, who in reversed(parts) if start <= at), None))
        at += letter_count(word)
    return singers


def _sung(note: Note, start: float, end: float) -> float:
    return min(note.end, end) - max(note.start, start)


def lower_voice_first(line_objects: list[dict], notes: list[Note]) -> bool:
    """Number the singers by their voices, in place: the lower one FIRST. Whether
    that swapped them, as their names then swap too."""
    sung: dict[int | None, list[float]] = {FIRST: [], SECOND: []}
    for line in line_objects:
        words = line.get("words") or []
        singers = singers_of_words(
            line["text"], [w["word"] for w in words], line.get("parts") or []
        )
        for word, singer in zip(words, singers):
            if singer in sung:
                sung[singer] += [
                    n.pitch for n in notes if _sung(n, word["start"], word["end"]) > n.length / 2
                ]
    if not all(sung.values()) or np.median(sung[FIRST]) <= np.median(sung[SECOND]):
        return False
    for line in line_objects:
        swapped = {FIRST: SECOND, SECOND: FIRST}
        line["parts"] = [[at, swapped.get(who, who)] for at, who in line.get("parts") or []]
    return True


def give_notes_singers(notes: list[Note], lines: list[dict]) -> None:
    """Mark each note with who sings it, in place, from stored lyrics (lyrics.py)."""
    timed = []
    for line in lines:
        words = line.get("words") or []
        singers = singers_of_words(line["text"], [w[2] for w in words], line.get("parts") or [])
        timed += [(start, end, who) for (start, end, _), who in zip(words, singers) if who]
    for note in notes:
        start, end, who = max(timed, key=lambda t: _sung(note, *t[:2]), default=(0.0, 0.0, None))
        note.singer = who if _sung(note, start, end) > 0 else None
