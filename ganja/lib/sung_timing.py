"""Lyric word timings fitted to when the vocals are actually sung.

Whisper places words in the right order and ends them well, but a word after
a pause starts where the previous word ended, across the silence, so the
lyrics colour in while nothing is sung and run behind the note chart. The
chart's notes say when the voice sounds; each word is moved onto them.
"""

from collections.abc import Callable
from dataclasses import replace

from ganja.lib.chart import Note
from ganja.lib.duet import letter_count

# Notes closer than this belong to one sung stretch; a longer gap is a pause.
# A breath between a held word and the next line is about this long.
_PAUSE_S = 0.3
# This much singing with no word heard in it was missed: words are not held as long.
_UNHEARD_S = 10.0
# A word in a silence, this long before the next of its line, was not sung there.
_STRAY_S = 2.0
# The first word of a line, this long before the second, was timed in a pause.
_STRAY_START_S = 1.0
# One this long before was heard in an "ooh" of the break, unless it is a call that
# stands alone: "Tonight, ... love is rationed".
_EARLY_START_S = 3.0
_LONGEST_START_S = 1.0
_CALLS = {"oh", "ooh", "ah", "hey", "yeah", "whoa"}
# A pause this long is a break in the song, which few lines are sung across.
_BREAK_S = 5.0
# Words this long after the one before them, past the next line's start, were
# not sung there; each takes this long at least.
_STRAY_TAIL_S = 1.0
_LEAST_WORD_S = 0.15
# Where the matcher (joint_match.py) found a line's words in the vocals.
_HEARD = ("align", "transcribe")
# Such a word at the end of a line is short, and runs into the next line; past a
# break, it may be twice this.
_STRAY_END_S = 1.0
# Less singing than this left after a word is its own end, not the next word.
_LEFT_S = 0.3
# Words sung this long with no lead heard in them were taken for backing vocals.
_UNLED_S = 0.5
# A lead note reaching this little into a word or another note only borders on it.
_TOUCH_S = 0.1


def sung_stretches(notes: list[Note]) -> list[tuple[float, float]]:
    """When the voice sounds: the notes, joined across gaps too short to be a pause."""
    stretches: list[list[float]] = []
    for note in sorted(notes, key=lambda n: n.start):
        if stretches and note.start - stretches[-1][1] < _PAUSE_S:
            stretches[-1][1] = max(stretches[-1][1], note.end)
        else:
            stretches.append([note.start, note.end])
    return [(start, end) for start, end in stretches]


def unheard_singing(words: list[dict], notes: list[Note]) -> list[tuple[float, float]]:
    """The passages, start to end, that are sung but where no word was heard."""
    # Whisper writes punctuation alone for a passage it could make nothing of.
    heard = sorted(w["start"] for w in words if any(c.isalnum() for c in w["word"]))
    stretches = sung_stretches(notes)
    passages = []
    for after, before in zip([float("-inf"), *heard], [*heard, float("inf")]):
        sung = [(max(a, after), min(b, before)) for a, b in stretches if a < before and b > after]
        if sum(b - a for a, b in sung) >= _UNHEARD_S:
            passages.append((sung[0][0], sung[-1][1]))
    return passages


def share_with_lyrics(lines: list[dict], notes: list[Note]) -> float:
    """How much of the singing the lines of stored lyrics (lyrics.py) are up for,
    0 to 1. A line with no end of its own is up until the next."""
    sung = sung_stretches(notes)
    if not sung:
        return 1.0 if lines else 0.0
    ends = [line["t"] for line in lines[1:]] + [float("inf")]
    covered, shown_until = 0.0, 0.0
    for line, following in zip(lines, ends):
        if not line["text"]:
            continue
        start, end = max(line["t"], shown_until), line.get("end", following)
        covered += sum(max(0.0, min(end, b) - max(start, a)) for a, b in sung)
        shown_until = max(shown_until, end)
    return covered / sum(b - a for a, b in sung)


def backing_vocals(lines: list[dict]) -> list[tuple[float, float]]:
    """When the backing alone sings, as (start, end): the words of stored lyrics
    (lyrics.py) in parentheses, but for where a word of the lead sounds as well."""
    lead, backing = _lead_and_backing(lines)
    for start, end in lead:
        backing = [
            piece
            for a, b in backing
            for piece in ((a, min(b, start)), (max(a, end), b))
            if piece[0] < piece[1]
        ]
    return backing


def lead_melody(lead: list[Note], everyone: list[Note], lines: list[dict]) -> list[Note]:
    """The notes of the lead's own vocals, with everyone's where the lyrics have
    words to sing but no lead is heard: a lead sung in several voices, all the
    same singer say, is easily taken for backing vocals."""

    def led(start: float, end: float) -> bool:
        return any(min(n.end, end) - max(n.start, start) > _TOUCH_S for n in lead)

    unled: list[list[float]] = []
    joined = False
    for start, end in sorted(_lead_and_backing(lines)[0]):
        if led(start, end):
            joined = False
        elif joined:
            unled[-1][1] = max(unled[-1][1], end)
        else:
            unled.append([start, end])
            joined = True
    unled = [[start, end] for start, end in unled if end - start >= _UNLED_S]

    def fills(note: Note) -> bool:
        middle = note.start + note.length / 2
        return any(start <= middle <= end for start, end in unled) and not led(note.start, note.end)

    notes = sorted([*lead, *filter(fills, everyone)], key=lambda n: n.start)
    cut = [
        replace(note, length=min(note.length, after.start - note.start))
        for note, after in zip(notes, notes[1:])
    ]
    # Two that begin all but together leave nothing of the first to sing.
    return [note for note in cut if note.length > _TOUCH_S / 2] + notes[-1:]


def _lead_and_backing(
    lines: list[dict],
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """When each word of stored lyrics is sung, as (start, end): those of the
    lead, and those in parentheses."""
    lead: list[tuple[float, float]] = []
    backing: list[tuple[float, float]] = []
    for line in lines:
        words = line.get("words") or []
        in_parentheses = _letters_in_parentheses(line["text"])
        if sum(letter_count(word) for _, _, word in words) != len(in_parentheses):
            continue  # The timed words do not spell the line, so which is which is unknown.
        at = 0
        for start, end, word in words:
            count = letter_count(word)
            marked = in_parentheses[at : at + count]
            at += count
            (backing if marked and all(marked) else lead).append((start, end))
    return lead, backing


def _letters_in_parentheses(text: str) -> list[bool]:
    """For each letter of a line, whether it is in parentheses."""
    depth, marks = 0, []
    for c in text:
        if c in "(\uff08":
            depth += 1
        elif c in ")\uff09":
            depth = max(0, depth - 1)
        elif c.isalnum():
            marks.append(depth > 0)
    return marks


def _containing(stretches: list[tuple[float, float]], t: float) -> tuple[float, float] | None:
    return next(((a, b) for a, b in stretches if a <= t <= b), None)


def _fit_word(
    start: float, end: float, stretches: list[tuple[float, float]], ends_line: bool
) -> tuple[float, float]:
    if _containing(stretches, end) is None:
        # Ended in silence: it ended where the singing stopped.
        stopped = [b for _, b in stretches if b <= end]
        if stopped and stopped[-1] > start:
            resumes = any(end < a <= end + _PAUSE_S for a, _ in stretches)
            if resumes and end - stopped[-1] >= _STRAY_S:
                # Too short to have a note, it leads into the singing after the pause.
                return end - _PAUSE_S, end
            end = stopped[-1]
    # Singing resumes inside the word: what came before the pause was the word before.
    resumed = [a for a, _ in stretches if start < a < end]
    if resumed:
        began = _containing(stretches, start)
        if (
            ends_line
            and end - start >= _BREAK_S
            and end - resumed[-1] < _STRAY_END_S
            and began is not None
            and began[1] - start >= _STRAY_END_S
        ):
            # Far too long: it was sung at its start, and only held up to the next line.
            return start, began[1]
        start = resumed[-1]
    return start, end


def _rejoin_stray_words(words: list[dict], stretches: list[tuple[float, float]]) -> None:
    """Move words of a line left behind in a pause, an instrumental break say,
    to where the singing resumes with the rest of the line, in place."""
    for word, after in reversed(list(zip(words, words[1:]))):
        sung = any(a < word["end"] and b > word["start"] for a, b in stretches)
        if not sung and after["start"] - word["end"] >= _STRAY_S:
            resumes = next(
                ((a, b) for a, b in stretches if a >= word["end"]), (after["start"],) * 2
            )
            word["start"], word["end"] = (min(t, after["start"]) for t in resumes)


def _end_before_next(line_objects: list[dict]) -> None:
    """Quicken the lines placed by the lyrics' own times that run into the next line, in
    place: it was heard where it is, and they were only thought to last that long."""
    lines = [line for line in line_objects if line.get("words")]
    for line, following in zip(lines, lines[1:]):
        words, until = line["words"], following["words"][0]["start"]
        start, end = words[0]["start"], words[-1]["end"]
        if (
            line.get("source") in _HEARD
            or following.get("source") not in _HEARD
            or end - until < _STRAY_TAIL_S
            or until - start < _LEAST_WORD_S * len(words)
        ):
            continue
        pace = (until - start) / (end - start)
        for word in words:
            word["start"] = start + (word["start"] - start) * pace
            word["end"] = start + (word["end"] - start) * pace


def _rejoin_stray_ends(line_objects: list[dict], stretches: list[tuple[float, float]]) -> None:
    """Move the last word of a line, put past a pause at the next line's start,
    back to the singing that follows the rest of its line, in place."""
    lines = [line for line in line_objects if len(line.get("words") or []) > 1]
    followed = {id(a): b["start"] for a, b in zip(line_objects, line_objects[1:])}
    for line in lines:
        before, last = line["words"][-2:]
        longest = _STRAY_END_S * (2 if last["start"] - before["end"] >= _BREAK_S else 1)
        if (next_line := followed.get(id(line))) is not None:
            _cut_at_pause(line["words"], next_line, stretches)
        if (
            last["start"] - before["end"] < _STRAY_S
            or last["end"] - last["start"] > longest
            or not (
                _is_stray_end(before, last, followed.get(id(line)), stretches)
                or (len(line["words"]) == 2 and _sings_on(before, last, stretches))
            )
        ):
            continue
        free = [
            (max(a, before["end"]), b)
            for a, b in stretches
            if b >= before["end"] + _LEFT_S and b < last["start"]
        ]
        if free and free[0][0] - before["end"] < _STRAY_S:
            last["start"], last["end"] = free[0]
        elif not free and last["start"] - before["end"] >= _BREAK_S:
            # Sung in one breath with the word before it, which had it all.
            last["start"], last["end"] = (before["start"] + before["end"]) / 2, before["end"]
            before["end"] = last["start"]


def _rejoin_stray_endings(line_objects: list[dict], stretches: list[tuple[float, float]]) -> None:
    """Move the last few words of a line, put past a break just before the next line,
    back to what is left of the singing before the break, in place."""
    lines = [line["words"] for line in line_objects if line.get("words")]
    for words, following in zip(lines, lines[1:]):
        at = next(
            (
                i
                for i in range(len(words) - 2, len(words) // 2, -1)
                if words[i]["start"] - words[i - 1]["end"] >= _BREAK_S
            ),
            None,
        )
        if at is None:
            continue
        ending, since = words[at:], words[at - 1]["end"]
        if (
            ending[-1]["end"] - ending[0]["start"] > _STRAY_END_S
            or following[0]["start"] - ending[-1]["end"] >= _PAUSE_S
        ):
            continue
        left = next(((max(a, since), b) for a, b in stretches if b >= since + _LEFT_S), None)
        if left is None or left[0] - since >= _STRAY_S:
            continue
        each = (min(left[1], ending[0]["start"]) - left[0]) / len(ending)
        for i, word in enumerate(ending):
            word["start"], word["end"] = left[0] + i * each, left[0] + (i + 1) * each


def _cut_at_pause(
    words: list[dict], next_line: float, stretches: list[tuple[float, float]]
) -> None:
    """End a line whose last words are held across a pause to the next line where the
    singing stops, in place."""
    for i, word in enumerate(words):
        sung = [(a, b) for a, b in stretches if b > word["start"] and a < word["end"] + _TOUCH_S]
        if len(sung) < 2 or sung[-1][0] - sung[-2][1] < _STRAY_S:
            continue
        stopped, resumed = sung[-2][1], sung[-1][0]
        rest = words[i:]
        left = _STRAY_END_S if resumed - stopped >= _BREAK_S else _LEFT_S
        each = (stopped - word["start"]) / len(rest)
        if (
            each >= _LEFT_S
            and words[-1]["end"] - resumed < left
            and next_line - words[-1]["end"] < _STRAY_S
        ):
            for at, held in enumerate(rest):
                held["start"] = word["start"] + at * each
                held["end"] = held["start"] + each
            return


def _rejoin_stray_tails(line_objects: list[dict], stretches: list[tuple[float, float]]) -> None:
    """Move the words of a line put after the next line's start back before it, in place."""
    lines = [line for line in line_objects if line.get("words")]
    for line, following in zip(lines, lines[1:]):
        words, until = line["words"], following["words"][0]["start"]
        at = next(
            (
                i
                for i, (word, after) in enumerate(zip(words, words[1:]), start=1)
                if after["start"] >= max(until, word["end"] + _STRAY_TAIL_S)
            ),
            None,
        )
        if at is None:
            continue
        since = words[at - 1]["end"]
        sung = [(max(a, since), min(b, until)) for a, b in stretches if a < until and b > since]
        if not sung:
            continue
        each = (sung[-1][1] - sung[0][0]) / len(words[at:])
        if each >= _LEAST_WORD_S:
            for i, word in enumerate(words[at:]):
                word["start"] = sung[0][0] + i * each
                word["end"] = word["start"] + each


def _rejoin_stray_starts(line_objects: list[dict], stretches: list[tuple[float, float]]) -> None:
    """Move the first word of a line, begun as the line before ended and ended in
    the pause after it, on to where the singing resumes with the rest, in place."""
    lines = [line["words"] for line in line_objects if line.get("words")]
    for previous, words in zip(lines, lines[1:]):
        if len(words) < 2 or abs(words[0]["start"] - previous[-1]["end"]) > _TOUCH_S:
            continue
        word, after = words[:2]
        stopped = max((b for _, b in stretches if b <= word["end"]), default=None)
        resumed = next(((a, b) for a, b in stretches if a > word["end"]), None)
        if (
            _containing(stretches, word["end"]) is not None
            or stopped is None
            or word["end"] - stopped < _PAUSE_S
            or resumed is None
            or resumed[0] >= after["end"]
            or after["start"] - word["end"] < _STRAY_START_S
        ):
            continue
        if after["start"] - resumed[0] < _LEFT_S:
            # The second was put where the first is sung: they share it.
            after["start"] = (resumed[0] + after["end"]) / 2
        word["start"], word["end"] = resumed[0], min(resumed[1], after["start"])


def _rejoin_early_start(words: list[dict], stretches: list[tuple[float, float]]) -> None:
    """Move a line's first word, sung long before the rest, on to the rest, in place."""
    if len(words) < 2:
        return
    word, after = words[:2]
    text = word["word"].strip()
    if (
        after["start"] - word["end"] < _EARLY_START_S
        or not text[-1:].isalnum()
        or text.lower() in _CALLS
    ):
        return
    sung = _containing(stretches, after["start"])
    start = sung[0] if sung else after["start"]
    if after["start"] - start < _LEFT_S:
        after["start"] = (start + after["end"]) / 2
    word["start"], word["end"] = max(start, after["start"] - _LONGEST_START_S), after["start"]


def _is_stray_end(
    before: dict, last: dict, next_line: float | None, stretches: list[tuple[float, float]]
) -> bool:
    singing = next(((a, b) for a, b in stretches if a < last["end"] and b > last["start"]), None)
    if singing is None:
        return True
    if next_line is None:
        return False
    # The singing it is on starts with it and is the next line's.
    begins = singing[0] >= last["start"] - _LEFT_S
    apart = _PAUSE_S if last["start"] - before["end"] >= _BREAK_S else _TOUCH_S
    return next_line <= last["start"] or (
        begins and next_line - last["end"] < apart and singing[1] > next_line
    )


def _sings_on(word: dict, last: dict, stretches: list[tuple[float, float]]) -> bool:
    """Whether singing that starts with a word goes on after it, when the next word is
    past a break: a drawn out line, whose end was put on what is sung after the break."""
    singing = _containing(stretches, word["end"])
    return (
        singing is not None
        and last["start"] - word["end"] >= _BREAK_S
        and abs(singing[0] - word["start"]) < _STRAY_END_S
        and singing[1] - word["end"] >= _STRAY_END_S
    )


def move_silent_lines(
    line_objects: list[dict], notes: list[Note], sounds: Callable[[float, float], bool]
) -> None:
    """Move lines timed where nothing sounds onto the singing beside them that
    no other line has, in place.

    Whisper now and then hears a line but times it in the silence next to it.
    A line that sounds stays, notes or not: it can be spoken.
    """
    lines = [line for line in line_objects if line.get("words")]
    for i, line in enumerate(lines):
        words = line["words"]
        start, end = words[0]["start"], words[-1]["end"]
        if sounds(start, end):
            continue
        after = lines[i - 1]["words"][-1]["end"] if i else 0.0
        before = lines[i + 1]["words"][0]["start"] if i + 1 < len(lines) else float("inf")
        free = sung_stretches([n for n in notes if n.start >= after and n.end <= before])
        roomy = [(a, b) for a, b in free if b - a >= (end - start) / 2]
        if not roomy:
            continue
        sung, stopped = min(roomy, key=lambda s: max(s[0] - end, start - s[1]))
        squeeze = min(1.0, (stopped - sung) / max(end - start, 1e-9))
        for word in words:
            word["start"], word["end"] = (
                sung + (word[at] - start) * squeeze for at in ("start", "end")
            )
        line["start"], line["end"] = words[0]["start"], words[-1]["end"]


def fit_to_singing(line_objects: list[dict], notes: list[Note]) -> None:
    """Move each line's words onto the sung stretches, in place.

    A word starting in a pause starts where the singing resumes; one ending in
    a pause ends where it stopped; and a word stays lit until the next word
    starts or the singing stops, so a held note is coloured while it is held.
    """
    stretches = sung_stretches(notes)
    if not stretches:
        return
    _end_before_next(line_objects)
    _rejoin_stray_ends(line_objects, stretches)
    _rejoin_stray_endings(line_objects, stretches)
    _rejoin_stray_tails(line_objects, stretches)
    _rejoin_stray_starts(line_objects, stretches)
    for line in line_objects:
        _rejoin_stray_words(line.get("words") or [], stretches)
    words = [w for line in line_objects for w in line.get("words") or []]
    ends = {id(ws[-1]) for line in line_objects if len(ws := line.get("words") or []) > 1}
    for word in words:
        word["start"], word["end"] = _fit_word(
            word["start"], word["end"], stretches, id(word) in ends
        )
    for word, after, later in zip(words, words[1:], words[2:] + [None]):
        # Both moved onto the same singing, which was the first's.
        if after["start"] == word["start"] < word["end"]:
            after["start"] = word["end"]
            if later is not None and word["start"] < later["start"] < word["end"]:
                after["start"] = later["start"]
            after["end"] = max(after["start"], after["end"])
    for word, after in zip(words, words[1:] + [None]):
        held = _containing(stretches, word["end"])
        if held is not None:
            word["end"] = (
                held[1] if after is None else max(word["end"], min(held[1], after["start"]))
            )
    for line in line_objects:
        if line.get("words"):
            _rejoin_early_start(line["words"], stretches)
            line["start"] = line["words"][0]["start"]
            line["end"] = line["words"][-1]["end"]
