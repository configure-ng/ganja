"""Whether lyrics are those of the song being sung, by the words Whisper hears.

Timing cannot tell: another song's lines can be spread over the singing just as
well. What is heard is full of mistakes, but still shares many runs of letters
with the right lyrics, and next to none with another song's.
"""

import unicodedata
from collections import Counter

from ganja.lib import japanese
from ganja.lib.lrclib import normalize_line

# Letters in a run compared: long enough that the words all songs use do not count.
_RUN = 8
# Fewer different runs heard than this say nothing: a few words, or a noise taken for some.
_LEAST_HEARD = 80
# Lyrics sharing less than this are another song's. Measured over two songs and 40
# others' lyrics: right ones share 0.15 in the worst reverb and 0.8 heard well,
# others' up to 0.02 when 80 runs or more were heard, once 0.07.
_LEAST_SHARED = 0.08


def words_heard(words: list[dict], language: str) -> str:
    """Whisper's words as text; Japanese unspaced, for its readings to be found."""
    return ("" if language == "ja" else " ").join(w["word"] for w in words)


def are_words_of(lyrics: list[str], heard: str) -> bool | None:
    """Whether lyrics are what was heard; None if that cannot be told: too
    little was, or the two are spelled in different scripts."""
    sung, written = _letters(heard), _letters("\n".join(lyrics))
    sung_runs, written_runs = _runs(sung), _runs(written)
    if len(sung_runs) < _LEAST_HEARD or not written_runs:
        return None
    script = _script(sung)
    # Chinese is written in two sets of characters, and Whisper picks either.
    if script != _script(written) or script == "CJK":
        return None
    # Of the shorter: lyrics may leave out repeats, and Whisper whole verses.
    shared = len(sung_runs & written_runs) / min(len(sung_runs), len(written_runs))
    return shared >= _LEAST_SHARED


def _letters(text: str) -> str:
    """Text as it sounds, near enough: letters alone, Japanese in romaji."""
    if japanese.is_japanese(text):
        text = japanese.to_romaji(text)
    return normalize_line(text).replace(" ", "")


def _runs(letters: str) -> set[str]:
    return {letters[i : i + _RUN] for i in range(len(letters) - _RUN + 1)}


def _script(letters: str) -> str:
    """The script most of the letters are in, as Unicode names it."""
    names = Counter(unicodedata.name(c, "?").split()[0] for c in letters)
    return names.most_common(1)[0][0]
