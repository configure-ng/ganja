"""Tests for telling the language of lyrics from their words."""

from ganja.lib.text_language import language_of


def test_italian_with_an_english_refrain_is_italian():
    lines = [
        "Quando sono sola sogno all'orizzonte",
        "e mancan le parole",
        "sì lo so che non c'è luce in una stanza",
        "quando manca il sole, se non ci sei tu con me",
        "Time to say goodbye",
        "Paesi che non ho mai veduto e vissuto con te",
        "con te partirò su navi per mari che, io lo so",
    ]

    assert language_of(lines) == "it"


def test_english_is_english():
    lines = [
        "I'm standing on the bridge",
        "I'm waiting in the dark",
        "I thought that you'd be here",
    ]

    assert language_of(lines * 2) == "en"


def test_a_few_words_do_not_tell():
    assert language_of(["la la la", "oh the night"]) is None
