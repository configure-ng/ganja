"""Singing scores in words, for the TV's score screen and the play history."""

import flask_babel

_ = flask_babel.gettext

_NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def describe_mics(mics: list[dict]) -> list[dict]:
    """Each mic's score with its qualities labelled, 0-100, and what was heard."""
    return [
        {
            # MSG: Label for one microphone's score on the score screen, e.g. "Mic 2".
            "name": _("Mic %(number)d", number=mic["number"]),
            "score": mic["score"],
            "qualities": _qualities(mic["details"]) if mic["details"] else [],
            "facts": _facts(mic["details"]) if mic["details"] else [],
        }
        for mic in mics
    ]


def describe_record(score: int, best: dict | None) -> str:
    """How a score stands against the best so far on its song; empty for a first."""
    if best is None:
        return ""
    if score > best["score"]:
        # MSG: Shown on the score screen when the score beats every earlier one on the song.
        return _("New high score for this song!")
    # MSG: Shown on the score screen: the song's highest score so far and who sang it.
    return _(
        "Best on this song: %(score)d (%(singer)s)", score=best["score"], singer=best["performer"]
    )


def _qualities(details: dict) -> list[dict]:
    labels = {
        # MSG: Part of a singing score: how well the notes were hit.
        "pitch": _("Pitch"),
        # MSG: Part of a singing score: how steadily notes are held.
        "stability": _("Stability"),
        # MSG: Part of a singing score: how well long notes are sustained.
        "long_notes": _("Long notes"),
        # MSG: Part of a singing score: the wavering of a held note's pitch.
        "vibrato": _("Vibrato"),
        # MSG: Part of a singing score: contrast between soft and loud singing.
        "expression": _("Expression"),
    }
    return [
        {"label": label, "value": details[key]}
        for key, label in labels.items()
        if details[key] is not None
    ]


def _facts(details: dict) -> list[str]:
    facts = [
        # MSG: How many times a singer used vibrato in a song.
        _("Vibrato: %(count)d", count=details["vibratos"]),
        # MSG: How many times a singer slid up into a note (a "scoop") in a song.
        _("Scoops: %(count)d", count=details["scoops"]),
    ]
    if details["low"] is not None:
        # MSG: The lowest and highest notes sung in a song, e.g. "Range: C3 - A4".
        facts.append(
            _(
                "Range: %(low)s - %(high)s",
                low=note_name(details["low"]),
                high=note_name(details["high"]),
            )
        )
    return facts


def note_name(midi: int) -> str:
    """A MIDI note in scientific pitch notation: 60 is C4."""
    return f"{_NOTE_NAMES[midi % 12]}{midi // 12 - 1}"
