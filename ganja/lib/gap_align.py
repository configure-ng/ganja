"""Lines the matcher could not place, or not believably, aligned again where they must be.

A line left out between two that were placed is sung between them, if it is
sung at all. Aligned with those two alone, over just the vocals they span,
Whisper has little room to go wrong. A line put where a cue says, its words
evenly spaced, gets the words' own times the same way.

This module is pure logic: which stretches to align, and what of the answer
to believe. The aligning is done by the lyric_align stage.
"""

from dataclasses import dataclass
from statistics import median

from ganja.lib import japanese
from ganja.lib.chart import Note
from ganja.lib.sung_timing import fit_to_singing, sung_stretches
from ganja.lib.token_align import _normalize_token

# How far from its cue a line may be sung: they are not timed to the word.
_CUE_SLACK_S = 2.5
# A placed neighbour aligned again this close to where it was is the same singing.
_SAME_PLACE_S = 1.5
# A line sung this much faster than the song's others was squeezed in where it is not sung.
_LEAST_PACE = 0.4
# One held this much longer than its cue leaves it was stretched over another's singing.
_MOST_HELD = 2.5
# The least share of a line that has to be on singing.
_LEAST_SUNG = 0.5
# One with less than this on singing was put in a rest, if singing with no line is near.
_SILENT = 0.15
_FREE_S = 1.0
# A line this much under others that belong together was not sung there.
_MOST_SHARED = 0.7
# The vocals around a stretch, so that its first and last words are whole.
_PAD_S = 0.3


@dataclass
class Gap:
    """Lines ``first`` to ``last``, neighbours included, sung from ``start`` to ``end``."""

    first: int
    last: int
    wanted: list[int]
    start: float
    end: float


def drop_squeezed(line_objects: list[dict]) -> list[dict]:
    """``line_objects`` without a time for the lines squeezed into next to none."""
    pace = _seconds_per_syllable(line_objects)
    return [
        _unplaced(obj) if obj.get("words") and _is_squeezed(obj, pace) else obj
        for obj in line_objects
    ]


def drop_overlaid(line_objects: list[dict]) -> list[dict]:
    """``line_objects`` without a time for the lines put on the singing of others.

    A recording that leaves out a verse still has words like its, a refrain's say, so
    a line of it is heard there. It has fewer of its own neighbours beside it than
    the lines whose place it is.
    """
    out = list(line_objects)
    while (line := _least_supported(out)) is not None:
        out[line] = _unplaced(out[line])
    return out


def drop_silent(line_objects: list[dict], notes: list[Note]) -> list[dict]:
    """``line_objects`` without a time for the lines put in a rest beside singing that
    no line has: a solo's length early, say. Where nothing is free, they may be spoken."""
    sung = sung_stretches(notes)
    placed = [i for i, obj in enumerate(line_objects) if obj.get("words")]
    out = list(line_objects)
    for before, i, after in zip([None, *placed], placed, [*placed[1:], None]):
        if _share_sung(line_objects[i], sung) >= _SILENT:
            continue
        start = 0.0 if before is None else line_objects[before]["end"]
        end = float("inf") if after is None else line_objects[after]["start"]
        own = line_objects[i]
        # What it lies on is the end of its neighbour's.
        free = [(max(a, own["end"], start), min(b, end)) for a, b in sung]
        free += [(max(a, start), min(b, own["start"])) for a, b in sung]
        if any(b - a >= _FREE_S for a, b in free):
            out[i] = _unplaced(own)
    return out


def _least_supported(line_objects: list[dict]) -> int | None:
    """The line of the shortest run placed that lies under lines of longer ones."""
    runs: list[list[int]] = []
    for i, obj in enumerate(line_objects):
        if not obj.get("words"):
            continue
        if runs and runs[-1][-1] == i - 1:
            runs[-1].append(i)
        else:
            runs.append([i])
    for run in sorted(runs, key=len):
        longer = [line_objects[k] for other in runs if len(other) > len(run) for k in other]
        spans = [(obj["start"], obj["end"]) for obj in longer]
        for i in run:
            if _share_sung(line_objects[i], spans) >= _MOST_SHARED:
                return i
    return None


def _unplaced(obj: dict) -> dict:
    return {**obj, "text": "", "words": [], "source": "interp"}


def _is_squeezed(obj: dict, pace: float) -> bool:
    return _length(obj) < _LEAST_PACE * pace * japanese.syllables(obj["text"])


def find_gaps(line_objects: list[dict], cue_source: str, duration: float) -> list[Gap]:
    """The stretches with lines not placed, or placed by a cue (``cue_source``) alone.

    ``line_objects`` has an entry for every line, in order.
    """
    wanted = [i for i, obj in enumerate(line_objects) if _is_unsure(obj, cue_source)]
    runs: list[list[int]] = []
    for i in wanted:
        if runs and runs[-1][-1] == i - 1:
            runs[-1].append(i)
        else:
            runs.append([i])
    gaps = []
    for run in runs:
        first, last = max(0, run[0] - 1), min(len(line_objects) - 1, run[-1] + 1)
        start = line_objects[first]["start"] - _PAD_S if first < run[0] else 0.0
        end = line_objects[last]["end"] + _PAD_S if last > run[-1] else duration
        # At either end of the song a cue is all that says where to look.
        if first == run[0] and line_objects[first].get("words"):
            start = line_objects[first]["start"] - _CUE_SLACK_S
        if last == run[-1] and line_objects[last].get("words"):
            end = line_objects[last]["end"] + _CUE_SLACK_S
        start, end = max(0.0, start), min(duration, end)
        if end - start >= 1.0:
            gaps.append(Gap(first, last, run, start, end))
    return gaps


def _is_unsure(obj: dict, cue_source: str) -> bool:
    return not obj.get("words") or obj.get("source") == cue_source


def close_gap(
    line_objects: list[dict],
    gap: Gap,
    words: list[dict],
    lines: list[str],
    align_lines: list[str],
    notes: list[Note],
) -> list[dict]:
    """``line_objects`` with the gap's lines where ``words``, one for each token of
    its lines in song time, put them, as far as that can be believed."""
    aligned = _by_line(gap, words, lines, align_lines)
    fit_to_singing(list(aligned.values()), notes)
    sung = sung_stretches(notes)
    pace = _seconds_per_syllable(line_objects)
    out = list(line_objects)
    for i in gap.wanted:
        new, old = aligned.get(i), line_objects[i]
        if new is None or _is_squeezed(new, pace):
            continue
        if _share_sung(new, sung) < _LEAST_SUNG:
            continue
        if old.get("words") and (
            abs(new["start"] - old["start"]) > _CUE_SLACK_S
            or _length(new) > _MOST_HELD * _length(old)
        ):
            continue
        out[i] = new
    # A neighbour that was held over the missing lines makes way for them.
    for i in {gap.first, gap.last} - set(gap.wanted):
        new, old = aligned.get(i), line_objects[i]
        if new is None or not any(out[k] is aligned.get(k) for k in gap.wanted):
            continue
        near = "start" if i == gap.first else "end"
        if abs(new[near] - old[near]) <= _SAME_PLACE_S and _length(new) < _length(old):
            out[i] = {**new, "source": old.get("source")}
    return out


def _by_line(
    gap: Gap, words: list[dict], lines: list[str], align_lines: list[str]
) -> dict[int, dict]:
    placed, at = {}, 0
    for i in range(gap.first, gap.last + 1):
        count = sum(1 for token in align_lines[i].split() if _normalize_token(token))
        mine = words[at : at + count]
        at += count
        timed = sum(1 for w in mine if w["end"] > w["start"])
        if mine and timed >= len(mine) / 2:
            placed[i] = {
                "line_id": i,
                "text": lines[i],
                "words": mine,
                "start": mine[0]["start"],
                "end": mine[-1]["end"],
                "source": "align",
            }
    return placed


def _length(obj: dict) -> float:
    return obj["end"] - obj["start"]


def _seconds_per_syllable(line_objects: list[dict]) -> float:
    paces = [
        _length(obj) / japanese.syllables(obj["text"])
        for obj in line_objects
        if obj.get("words") and japanese.syllables(obj["text"]) > 0
    ]
    return median(paces) if paces else 0.0


def _share_sung(obj: dict, sung: list[tuple[float, float]]) -> float:
    covered = sum(max(0.0, min(obj["end"], b) - max(obj["start"], a)) for a, b in sung)
    return covered / max(_length(obj), 1e-9)
