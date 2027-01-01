"""Tests for the SRT timing prior (lib/srt_prior.py)."""

import time

import pytest

from ganja.lib.srt_prior import apply_srt_prior, cue_spans_from_srt, fill_by_neighbours

KNOBS = dict(margin_s=0.3, max_edit_ratio=0.75)

# Four sheet-unique 4-token lines: each qualifies as a trusted anchor
# when placed and echoed by transcribe (the windowed re-align criteria).
ANCHOR_TEXTS = [
    "alpha bravo charlie delta",
    "echo foxtrot golf hotel",
    "india juliet kilo lima",
    "mike november oscar papa",
]


def _word(text: str, start: float, end: float) -> dict:
    return {"word": text, "start": start, "end": end}


def _placed_obj(lid: int, text: str, t0: float, source: str = "align") -> dict:
    words = [_word(tok, t0 + 0.5 * i, t0 + 0.5 * i + 0.4) for i, tok in enumerate(text.split())]
    return {
        "line_id": lid,
        "text": text,
        "words": words,
        "start": words[0]["start"],
        "end": words[-1]["end"],
        "source": source,
    }


def _interp_obj(lid: int, t0: float, t1: float) -> dict:
    return {"line_id": lid, "text": "", "words": [], "start": t0, "end": t1, "source": "interp"}


def _anchor_song(lead_s: float = 1.5):
    """Four anchor lines placed at 10/20/30/40 s, transcribe echoing
    each, cues leading the audio by ``lead_s``."""
    objs = [_placed_obj(i, text, 10.0 * (i + 1)) for i, text in enumerate(ANCHOR_TEXTS)]
    transcribe = [w for o in objs for w in o["words"]]
    cues = {i: (10.0 * (i + 1) - lead_s, 10.0 * (i + 1) - lead_s + 2.0) for i in range(4)}
    return list(ANCHOR_TEXTS), objs, transcribe, cues


class TestOffsetFit:
    def test_consistent_anchors_fit_offset_and_change_nothing(self):
        lines, objs, transcribe, cues = _anchor_song(lead_s=1.5)
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["bailed"] is None
        assert stats["offset_s"] == 1.5
        assert stats["mad_s"] == 0.0
        assert stats["n_anchors_fit"] == 4
        assert stats["n_snapped"] == 0 and stats["n_filled"] == 0
        assert out == objs

    def test_bails_on_few_anchors(self):
        lines, objs, transcribe, cues = _anchor_song()
        del cues[3]  # only 3 anchors carry cues
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["bailed"] == "few_anchors"
        assert stats["n_anchors_fit"] == 3
        assert out is objs

    def test_bails_on_wide_residual_spread(self):
        lines, objs, transcribe, cues = _anchor_song()
        # Per-anchor leads 0 / 0.9 / 1.8 / 3.6 s: MAD 0.9 > 0.75.
        for i, lead in enumerate((0.0, 0.9, 1.8, 3.6)):
            t0 = 10.0 * (i + 1)
            cues[i] = (t0 - lead, t0 - lead + 2.0)
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["bailed"] == "wide_spread"
        assert out is objs


def test_with_cues_that_wander_a_missing_line_goes_by_those_beside_it():
    lines = ["one", "two", "three", "four", "five"]
    cues = {i: (10.0 * i - i, 10.0 * i - i + 2.0) for i in range(5)}  # a second more off each
    objs = [
        {"line_id": i, "words": [{"word": lines[i]}], "start": 10.0 * i, "end": 10.0 * i + 2}
        for i in range(5)
    ]
    objs[2] = {"line_id": 2, "text": "", "words": [], "start": 12, "end": 30, "source": "interp"}

    out = fill_by_neighbours(objs, lines, lines, cues, "lrclib")

    assert out[:2] == objs[:2] and out[3:] == objs[3:]
    assert (out[2]["text"], out[2]["start"], out[2]["source"]) == ("three", 20.0, "lrclib")


class TestSnapRepair:
    def test_gross_disagreement_snaps_to_cue_plus_offset(self):
        lines, objs, transcribe, cues = _anchor_song(lead_s=1.5)
        # Uncorroborated placed line 28.5 s from where its cue says it
        # belongs (wrong chorus instance).
        lines.append("quebec romeo sierra tango")
        objs.append(_placed_obj(4, lines[4], 70.0))
        cues[4] = (40.0, 42.0)
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["snapped_line_ids"] == [4]
        snapped = out[4]
        assert snapped["start"] == 41.5
        assert snapped["source"] == "srt"
        # Word spacing is preserved — the line shifts, it isn't rebuilt.
        deltas = [w["start"] - snapped["start"] for w in snapped["words"]]
        assert deltas == [0.0, 0.5, 1.0, 1.5]
        # The original object is untouched (copies only).
        assert objs[4]["start"] == 70.0

    def test_small_disagreement_keeps_audio_placement(self):
        lines, objs, transcribe, cues = _anchor_song(lead_s=1.5)
        lines.append("quebec romeo sierra tango")
        objs.append(_placed_obj(4, lines[4], 50.0))
        cues[4] = (47.0, 49.0)  # target 48.5, off by 1.5 s < threshold
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["n_snapped"] == 0
        assert out[4] is objs[4]

    @pytest.mark.parametrize("source", ["lrclib", "captions"])
    def test_first_line_sung_after_a_wrong_cue_stays(self, source):
        """Country Roads: its first line, heard at 6.5 s, was moved to a cue
        4 s early, into the silence before the singing."""
        lines, objs, transcribe, cues = _anchor_song(lead_s=0.3)
        lines.append("Almost heaven, West Virginia")
        objs.append(_placed_obj(4, lines[4], 6.5))
        transcribe = objs[4]["words"] + transcribe
        cues[4] = (2.9, 9.9)
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, source=source, **KNOBS)
        assert stats["bailed"] is None
        assert stats["n_snapped"] == 0
        assert out[4] is objs[4]

    def test_line_whose_cue_is_a_little_late_stays(self):
        """A long line's words are heard within its cue's window as well."""
        lines, objs, transcribe, cues = _anchor_song(lead_s=0.0)
        lines.append("Dark and dusty, painted on the sky")
        objs.append(_placed_obj(4, lines[4], 65.2))
        words = lines[4].split()
        transcribe += [_word(w, 67.4 + 0.2 * i, 67.5 + 0.2 * i) for i, w in enumerate(words)]
        objs[4]["end"] = 72.6
        cues[4] = (67.6, 73.0)
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["n_snapped"] == 0
        assert out[4] is objs[4]

    def test_repeated_line_heard_only_where_it_is_stays(self):
        lines, objs, transcribe, cues = _anchor_song(lead_s=1.5)
        for lid, start in ((4, 50.0), (5, 70.0)):
            lines.append("country roads take me home")
            objs.append(_placed_obj(lid, lines[lid], start))
            transcribe += objs[lid]["words"]
            cues[lid] = (start - 1.5, start + 0.5)
        cues[5] = (65.0, 67.0)  # target 66.5, where nothing is sung
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["n_snapped"] == 0
        assert out[5] is objs[5]

    def test_first_word_starting_in_the_pause_before_its_line_leaves_the_others(self):
        """Dust in the Wind: "Dust" aligned from the end of the line before, and
        the whole line moved for it, its other words into silence."""
        lines, objs, transcribe, cues = _anchor_song(lead_s=0.0)
        for lid, start in ((4, 50.0), (5, 72.0)):
            lines.append("dust in the wind")
            objs.append(_placed_obj(lid, lines[lid], start))
            transcribe += objs[lid]["words"]
            cues[lid] = (start, start + 5.0)
        early = objs[5]["words"][0]
        objs[5]["words"] = [early | {"start": 69.4}, *objs[5]["words"][1:]]
        objs[5]["start"] = 69.4
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["n_snapped"] == 0
        assert out[5] is objs[5]

    def test_chorus_heard_in_both_places_goes_where_its_cue_says(self):
        lines, objs, transcribe, cues = _anchor_song(lead_s=1.5)
        chorus = "country roads take me home"
        lines += [chorus, chorus]
        objs += [_placed_obj(4, chorus, 50.0), _placed_obj(5, chorus, 90.0)]
        for start in (50.0, 70.0, 90.0):
            transcribe += _placed_obj(4, chorus, start)["words"]
        cues[4], cues[5] = (48.5, 50.5), (68.5, 70.5)
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["snapped_line_ids"] == [5]
        assert out[5]["start"] == 70.0

    def test_unheard_line_is_not_moved_into_silence(self):
        """Country Roads again, its first line garbled by a busy graphics card:
        nothing but the silence says that the cue is wrong."""
        lines, objs, transcribe, cues = _anchor_song(lead_s=0.0)
        lines.append("Almost heaven, West Virginia")
        objs.append(_placed_obj(4, lines[4], 7.4))
        cues[4] = (2.6, 6.0)
        sung = [(6.8, 9.0), (10.0, 45.0)]
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, sung=sung, **KNOBS)
        assert stats["bailed"] is None
        assert out[4] is objs[4]

    def test_line_whose_cue_starts_in_silence_goes_to_the_singing_after_it(self):
        lines, objs, transcribe, cues = _anchor_song(lead_s=0.0)
        lines.append("quebec romeo sierra tango")
        objs.append(_placed_obj(4, lines[4], 70.0))
        cues[4] = (50.0, 56.0)
        sung = [(10.0, 45.0), (52.5, 75.0)]
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, sung=sung, **KNOBS)
        assert stats["snapped_line_ids"] == [4]
        assert out[4]["start"] == 52.5

    def test_line_without_cue_is_never_touched(self):
        lines, objs, transcribe, cues = _anchor_song(lead_s=1.5)
        lines.append("quebec romeo sierra tango")
        objs.append(_placed_obj(4, lines[4], 70.0))  # no cue entry
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["n_snapped"] == 0 and stats["n_filled"] == 0
        assert out[4] is objs[4]


class TestCoverageFill:
    def test_unplaced_line_gains_even_paced_words(self):
        lines, objs, transcribe, cues = _anchor_song(lead_s=1.5)
        lines.append("quebec romeo sierra tango")
        objs.append(_interp_obj(4, 41.9, 50.0))
        cues[4] = (50.0, 52.0)
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["filled_line_ids"] == [4]
        fill = out[4]
        assert fill["source"] == "srt"
        assert fill["text"] == "quebec romeo sierra tango"
        assert fill["start"] == 51.5 and fill["end"] == 53.5
        assert [w["word"] for w in fill["words"]] == ["quebec", "romeo", "sierra", "tango"]
        assert fill["words"][1]["start"] == 52.0  # even pace over the cue span
        assert fill["words"][3]["end"] == 53.5

    @pytest.mark.parametrize("heard_early, filled", [(1, [4]), (2, [])])
    def test_verse_left_out_is_not_shown_over_what_is_sung_instead(self, heard_early, filled):
        """The Phantom of the Opera: its cues have a verse this recording has not,
        which was shown over the lines sung there. One line alone may be misplaced."""
        lines, objs, transcribe, cues = _anchor_song(lead_s=0.0)
        lines += ["quebec romeo sierra tango", "uniform victor whiskey", "xray yankee zulu"]
        objs.append(_interp_obj(4, 42.0, 50.0))
        cues |= {4: (60.0, 65.0), 5: (90.0, 95.0), 6: (96.0, 99.0)}
        for lid, start in ((5, 50.0), (6, 56.0)):
            early = lid - 5 < heard_early
            objs.append(_placed_obj(lid, lines[lid], start if early else cues[lid][0]))
            transcribe += objs[lid]["words"]
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["n_snapped"] == 0
        assert stats["filled_line_ids"] == filled
        assert [o["start"] for o in out[5:]] == [o["start"] for o in objs[5:]]

    def test_a_filled_line_ends_where_the_next_begins(self):
        lines, objs, transcribe, cues = _anchor_song(lead_s=0.0)
        lines += ["quebec romeo sierra tango", "uniform victor whiskey"]
        objs += [_interp_obj(4, 42.0, 50.0), _placed_obj(5, lines[5], 53.0)]
        transcribe += objs[5]["words"]
        cues |= {4: (50.0, 55.0), 5: (56.0, 58.0)}
        out, _ = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert (out[4]["start"], out[4]["end"]) == (50.0, 53.0)

    def test_negative_lead_fill_clamps_to_zero(self):
        # Captions lag the audio by 3 s (offset -3); an early cue would
        # land before t=0 without the clamp.
        lines, objs, transcribe, cues = _anchor_song(lead_s=-3.0)
        lines.append("quebec romeo sierra tango")
        objs.append(_interp_obj(4, 0.0, 5.0))
        cues[4] = (1.0, 2.5)
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["filled_line_ids"] == [4]
        assert out[4]["start"] == 0.0
        assert all(w["start"] >= 0.0 for w in out[4]["words"])

    def test_tokenless_line_stays_unfilled(self):
        lines, objs, transcribe, cues = _anchor_song(lead_s=1.5)
        lines.append("")
        objs.append(_interp_obj(4, 41.9, 50.0))
        cues[4] = (50.0, 52.0)
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["n_filled"] == 0
        assert out[4] is objs[4]


def test_a_line_before_a_break_is_not_spread_over_it():
    lines, objs, transcribe, cues = _anchor_song(lead_s=1.0)
    lines.append("na na na")
    cues[4] = (49.0, 69.0)
    sung = [(o["start"], o["end"]) for o in objs] + [(50.0, 53.0)]
    out, _ = apply_srt_prior(
        [*objs, _interp_obj(4, 45.0, 45.0)], transcribe, lines, lines, cues, sung=sung, **KNOBS
    )
    assert (out[4]["start"], out[4]["end"]) == (50.0, 53.0)


class TestOverlongLine:
    def test_a_line_heard_across_its_neighbours_goes_to_its_cue(self):
        lines, objs, transcribe, cues = _anchor_song()
        lid = len(lines)
        lines += ["take on me", "take me on"]
        start = objs[-1]["end"] + 10.0
        cues[lid], cues[lid + 1] = (start - 1.0, start + 3.0), (start + 3.0, start + 7.0)
        long = _placed_obj(lid, lines[lid], start - 5.0)
        long["words"][-1]["end"] = long["end"] = start + 9.0
        transcribe = transcribe + long["words"]
        missing = _interp_obj(lid + 1, start + 9.0, start + 9.0)
        out, stats = apply_srt_prior(
            [*objs, long, missing], transcribe, lines, lines, cues, **KNOBS
        )
        assert stats["filled_line_ids"] == [lid, lid + 1]
        assert out[lid]["end"] <= out[lid + 1]["start"]


class TestOffsetByVote:
    """A song of one chorus over and over has no line sung only once to go by."""

    CHORUS = ["alpha bravo charlie", "delta echo foxtrot", "golf hotel india"]
    STARTS = [40.0, 50.0, 60.0, 100.0, 110.0, 120.0, 200.0, 210.0, 220.0]

    def _song(self, placed_at: list[float]):
        lines = self.CHORUS * 3
        cues = {i: (start - 1.0, start + 4.0) for i, start in enumerate(self.STARTS)}
        sung = [_placed_obj(i, lines[i], start) for i, start in enumerate(self.STARTS)]
        transcribe = [w for o in sung for w in o["words"]]
        objs = [_placed_obj(i, lines[i], start) for i, start in enumerate(placed_at)]
        return lines, objs, transcribe, cues

    def test_a_song_taken_a_chorus_early_goes_to_its_cues(self):
        early = [0.0, 5.0, 10.0, *self.STARTS[:3], *self.STARTS[3:6]]
        lines, objs, transcribe, cues = self._song(early)
        out, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["offset_s"] == 1.0
        assert [o["start"] for o in out] == self.STARTS

    def test_a_song_of_one_line_over_and_over_does_not_hold_up_the_rest(self):
        starts = [3.0 * i for i in range(150)]
        sung = [_placed_obj(i, "around the world", start) for i, start in enumerate(starts)]
        words = [w for o in sung for w in o["words"]]
        lines = ["around the world"] * len(starts)
        cues = {i: (start, start + 3.0) for i, start in enumerate(starts)}
        began = time.monotonic()
        apply_srt_prior(sung, words, lines, lines, cues, **KNOBS)
        assert time.monotonic() - began < 10  # it took minutes

    def test_no_offset_is_taken_where_two_do_as_well(self):
        lines, objs, transcribe, cues = self._song(self.STARTS)
        cues = {i: (i % 3 * 10.0, i % 3 * 10.0 + 5.0) for i in cues}
        _, stats = apply_srt_prior(objs, transcribe, lines, lines, cues, **KNOBS)
        assert stats["bailed"] is not None


class TestCueSpansFromSrt:
    def test_cleanup_and_spans_stay_parallel(self):
        srt_text = (
            "1\n00:00:01,000 --> 00:00:02,000\n(gentle music)\n"
            "\n2\n00:00:02,500 --> 00:00:04,000\n<i>♪ Hello\nworld ♪</i>\n"
        )
        texts, spans = cue_spans_from_srt(srt_text)
        assert texts == ["Hello world"]
        assert spans == [(2.5, 4.0)]

    def test_the_title_card_is_not_lyrics(self):
        cards = [
            "Say it",
            "『Say it』 The Band",
            "Music, Lyrics : Someone",
            "Vocal：Another",
            "Hey",
        ]
        srt_text = "\n".join(
            f"{i}\n00:00:0{i},000 --> 00:00:0{i},500\n{card}\n" for i, card in enumerate(cards, 1)
        )

        assert cue_spans_from_srt(srt_text)[0] == ["Say it", "Hey"]
