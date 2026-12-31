"""Which language lyrics in Latin letters are in, by their commonest words.

Whisper tells the language from the voice, but takes opera and heavy accents
for English; the lyrics, when there are any, settle it.
"""

import re

# Words frequent in one of these languages and rare or missing in the others.
_COMMON_WORDS = {
    "en": "the and you is it of that my your with this what be not are when all just know i'm",
    "it": "che non il di sono per con mi ti gli della io perché più questo sei anche mio cuore",
    "es": "que el los las por con una yo tú está pero cuando mi muy corazón quiero eres más como",
    "fr": "je les des est et une dans pas que qui pour sur c'est mon moi toi vous nous avec",
    "de": "ich und der die das nicht ist du ein mit wir auf für den dich mich wenn sie zu",
    "pt": "que não um uma eu você com meu minha para são mais quando coração os seu sem está",
}
_WORDS = {language: set(words.split()) for language, words in _COMMON_WORDS.items()}
# Fewer common words than this do not tell.
_LEAST_WORDS = 8
# How many times as many of them the language must have as any other.
_CLEAR_LEAD = 1.5


def language_of(lines: list[str]) -> str | None:
    """The language of the lyrics; None if it is another one or not clear."""
    words = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", " ".join(lines).lower().replace("’", "'"))
    counts = {language: sum(w in common for w in words) for language, common in _WORDS.items()}
    first, second = sorted(counts.values(), reverse=True)[:2]
    if first < _LEAST_WORDS or first < _CLEAR_LEAD * second:
        return None
    return max(counts, key=lambda language: counts[language])
