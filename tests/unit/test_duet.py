"""Tests for telling a duet's singers apart by the names in its lyrics."""

import pytest

from ganja.lib import duet
from ganja.lib.chart import Note
from ganja.lib.duet import BOTH, FIRST, SECOND

NAMED = ["(Danny) One two", "three", "", "(Sandy)Four (Both) five", "(Danny) Six (ooh)"]


def _line(text, words, parts):
    return {
        "text": text,
        "words": [{"word": w, "start": s, "end": e} for s, e, w in words],
        "parts": parts,
    }


def test_names_are_taken_out_and_last_until_the_next():
    texts, parts, singers = duet.read_names(
        [*NAMED, "(Sandy) Seven", "(Both) Eight", "(Both) Nine"], ""
    )

    assert texts == ["One two", "three", "", "Four five", "Six (ooh)", "Seven", "Eight", "Nine"]
    assert parts[:5] == [
        [[0, FIRST]],
        [[0, FIRST]],
        [[0, FIRST]],
        [[0, SECOND], [4, BOTH]],
        [[0, FIRST]],
    ]
    assert singers == ["Danny", "Sandy"]


@pytest.mark.parametrize(
    "lines",
    [
        ["(貝木) 夜明け前", "(ひたぎ) その背中", "(2人) もう一度"] * 2,
        ["男：夜明け前", "女：その背中", "男女：もう一度"] * 2,
        ["【男】夜明け前", "【女】その背中", "【合】もう一度"] * 2,
    ],
)
def test_the_ways_japanese_lyrics_name_singers(lines):
    texts, parts, _ = duet.read_names(lines, "")

    assert texts[:3] == ["夜明け前", "その背中", "もう一度"]
    assert {parts[0][0][1], parts[1][0][1]} == {FIRST, SECOND} and parts[2] == [[0, BOTH]]


def test_backing_vocals_are_not_names():
    lines = ["(Ooh) baby", "(Yeah) come on", "(All) night long"] * 3

    assert duet.read_names(lines, "Someone Some Song") is None
    assert duet.read_names(["(Galileo) Galileo", "(Let him go) no"] * 3, "Queen") is None


def test_names_the_song_is_credited_to_need_no_shared_lines():
    lines = ["(Elton) Don't go", "(Kiki) I couldn't"] * 3

    assert duet.read_names(lines, "Elton John & Kiki Dee") is not None
    assert duet.read_names(lines, "Someone Else") is None


def test_a_shout_found_inside_a_credit_is_no_name():
    assert duet.read_names(["(Oh) one", "(Ah) two"] * 3, "John & Noah") is None


def test_a_group_of_three_is_left_as_it_is():
    assert duet.read_names(["(A) one", "(B) two", "(C) three", "(Both) four"] * 2, "") is None


def test_names_in_capitals_on_lines_of_their_own():
    lines = ["Before", "ANA", "One, two", "HEY YOU", "BEN", "Three", "BACKGROUND", "Four"]
    lines += ["BOTH", "Five", "", "ANA:", "Six", "BEN", "Seven", "BOTH", "Eight"]

    texts, parts, names = duet.read_names(lines, "Somebody Else")

    assert names == ["ANA", "BEN"]
    assert {text: part[0][1] if part else None for text, part in zip(texts, parts) if text} == {
        "Before": None,
        "One, two": 1,
        "HEY YOU": 1,
        "Three": 2,
        "Four": None,
        "Five": 3,
        "Six": 1,
        "Seven": 2,
        "Eight": 3,
    }


def test_shouts_in_capitals_are_no_names():
    lines = ["Come on", "HEY", "HO", "Come on", "HEY", "HO"]

    assert duet.read_names(lines, "The Lumineers") is None


def test_genius_headings_name_the_singers():
    sections = [
        "Verse 1: Sandy",
        "Verse 2: Danny",
        "Chorus: Danny & Sandy",
        "Outro: Both",
        "Bridge",
    ]

    parts, singers = duet.read_sections(sections)

    assert {parts[0][0][1], parts[1][0][1]} == {FIRST, SECOND}
    assert parts[2:] == [[[0, BOTH]], [[0, BOTH]], []]
    assert singers == ["Danny", "Sandy"]


@pytest.mark.parametrize(
    "chorus",
    ["Danny, Sandy & Both", "Danny & (Sandy)", "Danny, *Sandy*", "All", "Danny with Sandy"],
)
def test_the_ways_genius_headings_name_both(chorus):
    named = duet.read_sections(["Verse 1: Sandy", "Verse 2: Danny", f"Chorus: {chorus}"])

    assert named is not None and named[0][2] == [[0, BOTH]] and set(named[1]) == {"Danny", "Sandy"}


@pytest.mark.parametrize("sections", [[None, "Chorus"], ["Verse: Sandy"], ["A: X", "B: Y", "C: Z"]])
def test_genius_headings_of_other_songs_name_no_duet(sections):
    assert duet.read_sections(sections) is None


def test_a_line_shared_out_is_told_by_its_letters():
    assert duet.singers_of_words("Four, five!", ["Four,", "five!"], [[0, 1], [4, 3]]) == [1, 3]
    # Words that do not spell the line cannot be placed in it.
    assert duet.singers_of_words("Four five", ["Four"], [[0, 1], [4, 3]]) == [None]
    assert duet.singers_of_words("Four five", ["Four"], [[0, 1]]) == [1]


def test_the_lower_voice_comes_first():
    notes = [Note(0.0, 1.0, 66), Note(1.0, 1.0, 54), Note(2.0, 1.0, 58)]
    lines = [
        _line("a b", [(0.0, 1.0, "a"), (1.0, 2.0, "b")], [[0, FIRST], [1, SECOND]]),
        _line("c", [(2.0, 3.0, "c")], [[0, BOTH]]),
    ]

    assert duet.lower_voice_first(lines, notes)
    assert [line["parts"] for line in lines] == [[[0, SECOND], [1, FIRST]], [[0, BOTH]]]

    assert not duet.lower_voice_first(lines, notes)
    assert lines[0]["parts"] == [[0, SECOND], [1, FIRST]]


def test_notes_get_the_singer_of_the_word_they_are_in():
    notes = [Note(0.0, 0.9, 60), Note(1.1, 0.5, 62), Note(5.0, 1.0, 64)]
    words = [[0.0, 1.0, "a"], [1.0, 2.0, "b"]]
    lines = [{"text": "a b", "words": words, "parts": [[0, FIRST], [1, SECOND]]}]

    duet.give_notes_singers(notes, lines)

    assert [n.singer for n in notes] == [FIRST, SECOND, None]


def test_mics_are_cast_as_the_tags_on_the_tv_say():
    cast = duet.Cast(names=["Danny", "Sandy"])
    assert [(cast.part(mic), cast.name(mic)) for mic in (1, 2, 3)] == [
        (1, "Danny"),
        (2, "Sandy"),
        (None, None),
    ]

    # The people singing keep their mics through a swap; the names in the lyrics do not.
    swapped = duet.Cast(names=["Danny", "Sandy"], swapped=True)
    assert [(swapped.part(mic), swapped.name(mic)) for mic in (1, 2)] == [
        (2, "Sandy"),
        (1, "Danny"),
    ]
    people = duet.Cast(names=["Danny", "Sandy"], user="Ana & Ben", swapped=True)
    assert [(people.part(mic), people.name(mic)) for mic in (1, 2)] == [(2, "Ana"), (1, "Ben")]
    assert duet.Cast(user="Ana").name(1) is None
