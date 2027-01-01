"""SRT timing prior: repair + coverage fill from uploader-synced captions.

For songs whose lyrics were sourced from the YouTube SRT, every lyric
line already carries an uploader-synced cue time on disk that the
matcher discards. The SRT clock has an unknown display lead, so raw cue
times cannot be trusted directly — the audio calibrates the clock:

1. Pass-1 joint DP (and the windowed re-align, when it ran) place lines
   from audio as today.
2. The per-song display lead is fit as the robust median of
   ``placed_start - cue_start`` over trusted anchor lines (the windowed
   re-align's anchor criteria, reused verbatim). Few anchors or a wide
   residual spread (variable lead, sloppy captions) bails out — the
   prior must never degrade a song it cannot calibrate.
3. Placed lines disagreeing with ``cue + offset`` by more than the snap
   threshold are mostly gross errors (wrong chorus instance, drifted
   interp) — they snap to ``cue + offset``, keeping their word spacing.
   A line heard clearly where it is stays: there it is the cue that is
   wrong. Only a repeated line, such as a chorus, goes to a cue where it
   is heard as well, since it may have been placed on the wrong repeat.
   A cue in a silence means the singing that follows it, if that comes
   before the cue ends; no line is moved to a cue where nothing is sung.
4. Unplaced lines (interp/absent) gain even-paced words across their
   offset-corrected cue span, so lines audio fundamentally cannot place
   (lead vocal over chant) finally render.
5. No line goes past two that stay where they are heard: lyrics of a longer
   recording have verses this one leaves out, and their cues point into
   whatever is sung there instead.

Cue+offset is gross-repair quality, not sub-second polish (two corpus
songs have ~0.5 s-sloppy captions): repairs snap, but well-corroborated
audio placements are never blended toward cues.
"""

import logging
from collections import Counter
from statistics import median

import srt

from ganja.lib.genius_lyrics import clean_srt_line, is_credit
from ganja.lib.joint_match import _tokenise_lines, _transcribe_match_and_count_in_window
from ganja.lib.token_align import _normalize_token
from ganja.lib.windowed_realign import ANCHOR_MIN_RATIO, analyze_pass1

logger = logging.getLogger(__name__)

# Fewer trusted anchors than this and the offset median is not robust;
# bail out and change nothing.
PRIOR_MIN_ANCHORS = 4

# Median absolute deviation of anchor residuals above this means the
# captions have a variable lead (or the anchors are unreliable); a
# single constant offset would mis-repair, so bail out. The corpus-wide
# anchor-residual MAD is well under this on every song with accurate
# captions.
PRIOR_MAX_MAD_S = 0.75

# A placed line disagreeing with cue+offset by more than this is
# treated as a gross error and snapped. The SRT-vs-LRCLIB ceiling puts
# the cue-side gross rate at 2.6%, so snapping a >2 s disagreement to
# cue+offset is overwhelmingly likely to improve it.
SNAP_DISAGREE_S = 2.0
# With captions that wander, the lines around one say how far off its cue is.
_NEIGHBOURS = 4
# A silence this long within a cue comes after its line, which is over by then.
_BREAK_S = 5.0
# A line that lasts this long, and twice as long as until the next cue, is not one line.
_OVERLONG_S = 10.0
# To find the offset by vote, a line of this many words is heard where this share of
# them are; the winning offset has this share of the lines, and this many times
# those of any other.
_VOTER_WORDS = 3
_VOTE_RATIO = 0.7
_VOTES_SHARE = 0.35
_VOTES_LEAD = 1.5
# Alignment and transcription time a word they agree on at most this far apart.
_SAME_WORD_S = 0.5


def cue_spans_from_srt(srt_text: str) -> tuple[list[str], list[tuple[float, float]]]:
    """Cleaned cue texts and their ``(start, end)`` spans in seconds.

    Applies the same per-cue cleanup as the lyric-align stage's SRT
    load (clean + drop empty, and the title card: credits, and the
    song's name in 『』 over them), so the returned texts are positionally
    identical to the lyric lines the matcher consumed — the spans are
    the timing that load step throws away.
    """
    texts: list[str] = []
    spans: list[tuple[float, float]] = []
    for sub in srt.parse(srt_text):
        if is_credit(sub.content):
            if texts and texts[-1].startswith("『"):
                texts.pop()
                spans.pop()
            continue
        cleaned = clean_srt_line(sub.content)
        if cleaned:
            texts.append(cleaned)
            spans.append((sub.start.total_seconds(), sub.end.total_seconds()))
    return texts, spans


def apply_srt_prior(
    line_objects: list[dict],
    transcribe_words: list[dict],
    lines: list[str],
    align_lines: list[str],
    cue_spans_by_line: dict[int, tuple[float, float]],
    *,
    margin_s: float,
    max_edit_ratio: float,
    source: str = "srt",
    sung: list[tuple[float, float]] | None = None,
) -> tuple[list[dict], dict]:
    """Repair and coverage-fill ``line_objects`` from SRT cue times.

    ``line_objects`` must be the matcher's final 1:1 output (every line
    present, each carrying a ``source``). ``cue_spans_by_line`` maps
    line ids to offset-uncorrected cue ``(start, end)`` spans; lines
    without a cue are never touched.

    ``source`` is the provenance tag stamped on repaired/filled lines
    (``"srt"`` for the SRT prior, ``"lrclib"`` for the LRCLIB path) so
    downstream consumers can attribute each cue to its origin.

    ``sung`` is when the voice sounds (``sung_timing.sung_stretches``), or
    None if that is not known.

    Returns ``(line_objects, prior_stats)``. On bail-out the input list
    is returned unchanged and ``prior_stats["bailed"]`` names the
    reason; otherwise repaired/filled lines are replaced by copies
    tagged with ``source``.
    """
    sources = ["absent"] * len(lines)
    for obj in line_objects:
        sources[obj["line_id"]] = obj.get("source") or "absent"
    anchors, _suspects = analyze_pass1(
        align_lines,
        line_objects,
        {"selected_source": sources},
        transcribe_words,
        margin_s=margin_s,
        max_edit_ratio=max_edit_ratio,
    )

    residuals = [
        a["start"] - cue_spans_by_line[a["lid"]][0]
        for a in anchors
        if a["lid"] in cue_spans_by_line
    ]
    line_tokens = [[norm for norm, _raw in toks] for toks in _tokenise_lines(align_lines)]
    heard_tokens = [_normalize_token(w["word"]) for w in transcribe_words]
    heard_starts = [w["start"] for w in transcribe_words]
    cue_starts = {lid: start for lid, (start, _) in cue_spans_by_line.items()}
    voted: list[float] = []
    if not _agree(residuals):
        # Every line of some songs is sung again and again, and none is an anchor.
        voted = _residuals_by_vote(line_tokens, heard_tokens, heard_starts, cue_starts)
        residuals = voted or residuals
    stats: dict = {"n_anchors_fit": len(residuals), "bailed": None}
    if len(residuals) < PRIOR_MIN_ANCHORS:
        stats["bailed"] = "few_anchors"
        logger.info(
            "SRT prior bailed: %d anchor(s) with cues < %d", len(residuals), PRIOR_MIN_ANCHORS
        )
        return line_objects, stats

    offset = median(residuals)
    mad = median(abs(r - offset) for r in residuals)
    stats["offset_s"] = round(offset, 3)
    stats["mad_s"] = round(mad, 3)
    if mad > PRIOR_MAX_MAD_S:
        stats["bailed"] = "wide_spread"
        logger.info("SRT prior bailed: anchor residual MAD %.2fs > %.2fs", mad, PRIOR_MAX_MAD_S)
        return line_objects, stats

    if voted:
        line_objects = _without_strays(line_objects, cue_starts, offset)
    line_objects = _without_overlong(line_objects, cue_spans_by_line, offset)

    def heard_ratio(lid: int, start: float, end: float) -> float:
        """The share of a line's words transcribed between start and end."""
        matched, _, _ = _transcribe_match_and_count_in_window(
            line_tokens[lid], heard_tokens, heard_starts, start, end, margin_s, max_edit_ratio
        )
        return matched / len(line_tokens[lid])

    def words_heard_at(obj: dict, delta: float) -> int:
        """How many of a line's words, moved by delta, were transcribed right there."""
        heard = list(zip(heard_tokens, heard_starts))
        return sum(
            any(
                token == _normalize_token(w["word"])
                and abs(start - w["start"] - delta) <= _SAME_WORD_S
                for token, start in heard
            )
            for w in obj["words"]
        )

    anchor_ids = {a["lid"] for a in anchors}

    def heard_in_place(obj: dict, delta: float) -> bool:
        if obj["line_id"] in anchor_ids:  # heard clearly, and sung only once
            return True
        here = heard_ratio(obj["line_id"], obj["start"], obj["end"])
        there = heard_ratio(obj["line_id"], obj["start"] + delta, obj["end"] + delta)
        if here < ANCHOR_MIN_RATIO:
            return False
        if abs(delta) < obj["end"] - obj["start"]:
            # Both are the same singing: a line whose first word alone starts too
            # early, in the pause before it, must not take the others along.
            return words_heard_at(obj, 0.0) > words_heard_at(obj, delta)
        return here > there

    def cue_target(lid: int) -> tuple[float, bool]:
        """Where a line's cue says it is, and whether anything is sung there."""
        start, end = cue_spans_by_line[lid]
        # A negative caption lead can push early cues below t=0; clamp —
        # negative word times floor-divide into garbage ASS timestamps.
        target = max(0.0, start + offset)
        singing = _singing_at(target, end + offset, sung)
        return (target, False) if singing is None else (singing, True)

    # Lines heard where they are although their cues are elsewhere.
    kept = []
    for obj in line_objects:
        if (
            obj.get("words")
            and obj.get("start") is not None
            and obj["line_id"] in cue_spans_by_line
        ):
            delta = cue_target(obj["line_id"])[0] - obj["start"]
            if abs(delta) > SNAP_DISAGREE_S and heard_in_place(obj, delta):
                kept.append((obj["line_id"], obj["start"]))

    def passes_kept(lid: int, target: float) -> bool:
        end = cue_spans_by_line[lid][1] + offset
        passed = sum(
            end > start if lid < other else target < start for other, start in kept if other != lid
        )
        return passed >= 2  # one alone may be another repeat of its words

    snapped: list[int] = []
    filled: list[int] = []
    out: list[dict] = []
    for obj in line_objects:
        lid = obj["line_id"]
        cue = cue_spans_by_line.get(lid)
        if cue is None:
            out.append(obj)
            continue
        target, is_sung = cue_target(lid)
        if passes_kept(lid, target):
            out.append(obj)
        elif obj.get("words") and obj.get("start") is not None:
            delta = target - obj["start"]
            if is_sung and abs(delta) > SNAP_DISAGREE_S and not heard_in_place(obj, delta):
                out.append(_shift_line(obj, delta, source))
                snapped.append(lid)
            else:
                out.append(obj)
        else:
            later = [start for other, start in kept if other > lid and start > target]
            end = min([cue[1] + offset, *later])
            if is_sung:
                end = _until_break(target, end, sung)
            fill = _fill_line(lid, lines[lid], align_lines[lid], target, end, source)
            if fill is not None:
                out.append(fill)
                filled.append(lid)
            else:
                out.append(obj)

    stats["n_snapped"] = len(snapped)
    stats["n_filled"] = len(filled)
    stats["snapped_line_ids"] = snapped
    stats["filled_line_ids"] = filled
    logger.info(
        "SRT prior applied: offset=%+.2fs (MAD %.2fs over %d anchors), %d snapped, %d filled",
        offset,
        mad,
        len(residuals),
        len(snapped),
        len(filled),
    )
    return out, stats


def _agree(residuals: list[float]) -> bool:
    if len(residuals) < PRIOR_MIN_ANCHORS:
        return False
    middle = median(residuals)
    return median(abs(r - middle) for r in residuals) <= PRIOR_MAX_MAD_S


def _without_strays(
    line_objects: list[dict], cue_starts: dict[int, float], offset: float
) -> list[dict]:
    """``line_objects`` with no time for the lines far from their cues, if most are:
    the matcher then took one chorus for another, and the rest went along."""
    placed = [o for o in line_objects if o.get("words") and o["line_id"] in cue_starts]
    strays = {
        o["line_id"]
        for o in placed
        if abs(o["start"] - cue_starts[o["line_id"]] - offset) > SNAP_DISAGREE_S
    }
    if len(strays) <= len(placed) / 2:
        return line_objects
    return [{**o, "words": []} if o["line_id"] in strays else o for o in line_objects]


def _without_overlong(
    line_objects: list[dict], cues: dict[int, tuple[float, float]], offset: float
) -> list[dict]:
    """``line_objects`` with no time for the lines away from their cues that last over
    others': their words were heard, but some of them in the lines around."""

    def overlong(obj: dict) -> bool:
        if not obj.get("words") or obj["line_id"] not in cues:
            return False
        start, end = cues[obj["line_id"]]
        away = abs(obj["start"] - start - offset) > SNAP_DISAGREE_S
        return away and obj["end"] - obj["start"] > max(2 * (end - start), _OVERLONG_S)

    return [{**o, "words": []} if overlong(o) else o for o in line_objects]


def _residuals_by_vote(
    line_tokens: list[list[str]],
    heard_tokens: list[str],
    heard_starts: list[float],
    cue_starts: dict[int, float],
) -> list[float]:
    """How far off its cue each line was heard, at the one offset at which most lines
    are; empty unless that is most of the song and far more than at any other.

    A line sung again is heard at other offsets too, but not the whole song.
    """
    leads: list[tuple[float, int]] = []
    voters = [lid for lid in cue_starts if len(line_tokens[lid]) >= _VOTER_WORDS]
    for lid in voters:
        tokens = line_tokens[lid]
        for at in range(len(heard_tokens) - len(tokens) + 1):
            same = sum(a == b for a, b in zip(tokens, heard_tokens[at:]))
            if same >= _VOTE_RATIO * len(tokens):
                leads.append((heard_starts[at] - cue_starts[lid], lid))

    def votes(offset: float) -> dict[int, float]:
        near = [(abs(lead - offset), lid, lead) for lead, lid in leads]
        return {
            lid: lead for off, lid, lead in sorted(near, reverse=True) if off <= PRIOR_MAX_MAD_S
        }

    counted = _voters_near(leads)
    if not counted:
        return []
    best = max((lead for lead, _ in leads), key=lambda lead: counted[lead])
    others = [n for lead, n in counted.items() if abs(lead - best) > SNAP_DISAGREE_S]
    if counted[best] < max(_VOTES_SHARE * len(voters), PRIOR_MIN_ANCHORS):
        return []
    if counted[best] < _VOTES_LEAD * max(others, default=0):
        return []
    return list(votes(best).values())


def _voters_near(leads: list[tuple[float, int]]) -> dict[float, int]:
    """How many lines have a lead near each of the leads. They are gone through once, in
    order: a song of one line over and over has tens of thousands."""
    ordered = sorted(leads)
    near: Counter[int] = Counter()
    counted = {}
    first = after = 0
    for lead, _ in ordered:
        while after < len(ordered) and ordered[after][0] - lead <= PRIOR_MAX_MAD_S:
            near[ordered[after][1]] += 1
            after += 1
        while lead - ordered[first][0] > PRIOR_MAX_MAD_S:
            lid = ordered[first][1]
            near[lid] -= 1
            if not near[lid]:
                del near[lid]
            first += 1
        counted[lead] = len(near)
    return counted


def fill_by_neighbours(
    line_objects: list[dict],
    lines: list[str],
    align_lines: list[str],
    cues: dict[int, tuple[float, float]],
    source: str,
) -> list[dict]:
    """The lines still unplaced at their cues, by what the cues nearby are off by.

    For when the prior bailed: with no one offset for the song nothing is moved, but
    a line with no time at all is given one if that falls between those around it.
    """
    placed = [(o["line_id"], o["start"]) for o in line_objects if o.get("words")]
    leads = [(lid, start - cues[lid][0]) for lid, start in placed if lid in cues]
    out = []
    for obj in line_objects:
        lid = obj["line_id"]
        filled = None
        if not obj.get("words") and lid in cues and len(leads) >= _NEIGHBOURS:
            near = sorted(leads, key=lambda lead: abs(lead[0] - lid))[:_NEIGHBOURS]
            offset = median(lead for _, lead in near)
            t0, t1 = (max(0.0, t + offset) for t in cues[lid])
            after = max((start for other, start in placed if other < lid), default=0.0)
            before = min((start for other, start in placed if other > lid), default=float("inf"))
            if after < t0 < before:
                filled = _fill_line(lid, lines[lid], align_lines[lid], t0, min(t1, before), source)
        out.append(filled or obj)
    return out


def _singing_at(start: float, end: float, sung: list[tuple[float, float]] | None) -> float | None:
    """When the voice first sounds between start and end; None if it never does."""
    if sung is None:
        return start
    return next((max(a, start) for a, b in sung if b > start and a < end), None)


def _until_break(start: float, end: float, sung: list[tuple[float, float]] | None) -> float:
    """Where a line from start to end stops: at the first long rest, if it has one."""
    within = [(a, min(b, end)) for a, b in sung or [] if b > start and a < end]
    for (_, stopped), resumed in zip(within, [a for a, _ in within[1:]] + [end]):
        if resumed - stopped >= _BREAK_S:
            return stopped
    return end


def _shift_line(obj: dict, delta: float, source: str) -> dict:
    """Copy of ``obj`` with all word timings shifted by ``delta``."""
    shifted = dict(obj)
    shifted["words"] = [
        {**w, "start": w["start"] + delta, "end": w["end"] + delta} for w in obj["words"]
    ]
    shifted["start"] = obj["start"] + delta
    shifted["end"] = obj["end"] + delta
    shifted["source"] = source
    return shifted


def _fill_line(
    lid: int, text: str, align_line: str, t0: float, t1: float, source: str
) -> dict | None:
    """Line object with even-paced words across ``[t0, t1]``.

    None for display-only lines with no alignable tokens — there is
    nothing to sweep a karaoke cursor over.
    """
    toks = _tokenise_lines([align_line])[0]
    if not toks:
        return None
    if t1 <= t0:
        t1 = t0 + 0.5
    step = (t1 - t0) / len(toks)
    words = [
        {"word": raw, "start": t0 + i * step, "end": t0 + (i + 1) * step}
        for i, (_norm, raw) in enumerate(toks)
    ]
    return {
        "line_id": lid,
        "text": text,
        "words": words,
        "start": t0,
        "end": t1,
        "source": source,
    }
