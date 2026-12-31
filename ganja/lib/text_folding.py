"""Text folded to plain letters, so spellings of the same words compare equal."""

import unicodedata

# Cyrillic lookalikes of Latin letters. Lyric sites watermark fetched
# text with these ("wеre" with U+0435), which silently breaks token
# equality against whisper output.
_CONFUSABLES = str.maketrans("аеіоруѕсхј", "aeiopyscxj")


def fold_to_ascii(text: str) -> str:
    """Fold homoglyphs and diacritics to plain ASCII letters.

    Whisper writes accented words unaccented ("souffle" for "soufflé"),
    so both comparison sides are folded before matching. Expects
    lowercased input (the confusable table is lowercase-only).
    """
    text = unicodedata.normalize("NFKD", text.translate(_CONFUSABLES))
    return "".join(ch for ch in text if not unicodedata.combining(ch))
