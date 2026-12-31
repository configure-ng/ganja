"""Tests for lines to sing from made out of what Whisper heard."""

from ganja.lib.heard_lines import lines_heard


def _line(*timed: tuple[str, float, float], space: str = " ") -> dict:
    words = [{"word": w, "start": s, "end": e} for w, s, e in timed]
    text = space.join(w for w, _, _ in timed)
    return {"text": text, "words": words, "start": timed[0][1], "end": timed[-1][2]}


def test_what_whisper_writes_for_music_is_no_line():
    sung = _line(("Hello", 5.0, 6.0), ("world", 6.0, 7.0))
    outro = _line(("ご視聴ありがとうございました", 60.0, 62.0))

    assert lines_heard([sung, outro]) == [sung]


def test_a_long_line_is_cut_at_its_longest_pause():
    first = [("いいことあるだろう", 1.0, 3.0), ("生きていたから", 3.0, 4.0)]
    second = [("ラッキーだ", 5.0, 6.0), ("丸腰だから", 6.0, 7.0), ("最強だ", 7.0, 8.0)]

    cut = lines_heard([_line(*first, *second, space="")])

    assert [(line["text"], line["start"], line["end"]) for line in cut] == [
        ("いいことあるだろう生きていたから", 1.0, 4.0),
        ("ラッキーだ丸腰だから最強だ", 5.0, 8.0),
    ]
