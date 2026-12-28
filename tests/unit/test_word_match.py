"""Tests for telling a song's own lyrics from another song's by the words heard."""

from ganja.lib.word_match import are_words_of, words_heard

HARBOUR = [
    "The harbour lamps are burning low tonight",
    "And every boat is rocking in its sleep",
    "I wrote your name in chalk along the pier",
    "The tide came up and took it to the deep",
]
KITCHEN = [
    "Coffee on the counter, bread upon the shelf",
    "You were singing to the radio, I was singing to myself",
    "Tonight the kitchen window is open to the rain",
    "And I would dance across the tiles with you again",
]
SNOW = ["雪が静かに降る夜は", "窓の明かりを数えてる", "遠い街まで届くように", "小さな声で歌うから"]


def test_the_right_lyrics_are_known_through_misheard_words():
    heard = (
        "the harbor lands are burning low tonight and every vote is rocking in a sheep"
        " i wrote your name and chocolate on the pier the tide came up and took it to the deep"
    )

    assert are_words_of(HARBOUR, heard) is True


def test_another_songs_lyrics_are_not_the_words_heard():
    assert are_words_of(KITCHEN, " ".join(HARBOUR)) is False


def test_repeats_and_missed_verses_do_not_count_against_lyrics():
    assert are_words_of(HARBOUR + KITCHEN * 3, " ".join(HARBOUR)) is True


def test_japanese_is_known_in_romaji_and_from_other_japanese():
    heard = "".join(SNOW)
    romaji = ["Yuki ga shizuka ni furu yoru wa", "Mado no akari wo kazoeteru"]

    assert are_words_of(romaji, heard) is True
    assert (
        are_words_of(["桜の花が咲く朝に", "君と歩いた坂道を", "今でも夢に見るけれど"], heard)
        is False
    )


def test_a_translation_is_not_what_is_sung():
    assert are_words_of(HARBOUR, "".join(SNOW)) is False


def test_too_few_words_heard_tell_nothing():
    assert are_words_of(KITCHEN, "thank you for watching") is None


def test_other_scripts_tell_nothing():
    """Romanized Korean, say, or Chinese in the other set of characters."""
    korean = "밤하늘에 별이 하나 둘 켜지면 나는 창가에 앉아 너의 노래를 부르네 바람이 불어와"

    assert are_words_of(KITCHEN, korean * 2) is None
    assert are_words_of(["海上的月亮照着我"], "山裡的風吹過我們的舊房子" * 10) is None


def test_words_heard_are_spaced_but_in_japanese():
    words = [{"word": "a"}, {"word": "b"}]

    assert (words_heard(words, "en"), words_heard(words, "ja")) == ("a b", "ab")
