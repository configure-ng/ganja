"""Singing scores in words, for the TV's score screen and the play history."""

import flask_babel

_ = flask_babel.gettext

_NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")

# Qualities (0-100) worth praise, those to work on, and where pitch comes first.
_GOOD, _FAIR, _POOR = 75, 70, 60
# Singing this far off the notes on the whole, in semitones, leans to one side.
_LEANS = 0.15
# Sections of the song are told apart when the best is this far over the worst.
_SECTIONS_DIFFER = 15


def describe_mics(mics: list[dict]) -> list[dict]:
    """Each mic's score with its qualities labelled, 0-100, and what was heard."""
    return [
        {
            # MSG: Label for one microphone's score on the score screen, e.g. "Mic 2".
            "name": mic.get("name") or _("Mic %(number)d", number=mic["number"]),
            # The part of a duet, for its colour; scores of before have none.
            "part": mic.get("part"),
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


def advise(details: dict, report: dict | None, sections: list, better_key: int | None) -> list[str]:
    """What went well and what to work on, for one mic.

    report is that mic's part of ScoreKeeper.report, sections the song's; better_key
    a key that would suit the singer better than the one sung in, if there is one.
    """
    praise = _praise()
    qualities = {key: details[key] for key in praise if details[key] is not None}
    best = max(qualities, key=qualities.get)
    worst = "pitch" if qualities["pitch"] < _POOR else min(qualities, key=qualities.get)
    advice = []
    if qualities[best] >= _GOOD:
        advice.append(praise[best])
    if qualities[worst] < _FAIR:
        advice.append(_tip(worst, report["lean"]) if report else _tip(worst))
    if report:
        advice += _advise_on_sections(sections, report["sections"])
    if better_key == 0:
        # MSG: Advice on the score screen, to someone who sang with the key changed.
        advice.append(_("Next time try the original key: it suits your range."))
    elif better_key is not None:
        advice.append(
            # MSG: Advice on the score screen; %(key)s is a number of semitones like +2 or -3.
            _("Next time try the key at %(key)s: it suits your range.", key=f"{better_key:+d}")
        )
    return advice


def _praise() -> dict[str, str]:
    return {
        # MSG: Praise on the score screen, for pitch.
        "pitch": _("You hit the notes well."),
        # MSG: Praise on the score screen, for holding notes without wavering.
        "stability": _("Your notes are steady."),
        # MSG: Praise on the score screen, for long notes.
        "long_notes": _("You hold long notes to the end."),
        # MSG: Praise on the score screen, for vibrato.
        "vibrato": _("Your vibrato is lovely."),
        # MSG: Praise on the score screen, for singing some parts softly and others loudly.
        "expression": _("You bring out the soft and the loud parts."),
    }


def _tip(quality: str, lean: float | None = None) -> str:
    if quality == "pitch" and lean is None:
        # MSG: Advice on the score screen, for missing notes in a song without note bars.
        return _("Listen for the tune, and match it.")
    if quality == "pitch" and lean >= _LEANS:
        # MSG: Advice on the score screen, for singing slightly too high.
        return _("You sing a little above the notes: aim lower.")
    if quality == "pitch" and lean <= -_LEANS:
        # MSG: Advice on the score screen, for singing slightly too low.
        return _("You sing a little below the notes: aim higher.")
    return {
        # MSG: Advice on the score screen, for missing notes. The guide melody plays the tune.
        "pitch": _("Follow the note bars, with the guide melody turned up."),
        # MSG: Advice on the score screen, for notes that waver.
        "stability": _("Keep each note still, on a steady breath."),
        # MSG: Advice on the score screen, for long notes let go too soon.
        "long_notes": _("Hold long notes until their bar ends."),
        # MSG: Advice on the score screen, for singing without vibrato.
        "vibrato": _("Let the end of a long note waver, for vibrato."),
        # MSG: Advice on the score screen, for singing everything equally loud.
        "expression": _("Sing the quiet parts softer and the big ones louder."),
    }[quality]


def _advise_on_sections(sections: list, values: list[int | None]) -> list[str]:
    sung = [(value, section) for value, section in zip(values, sections) if value is not None]
    if len(sung) < 3:
        return []
    worst, best = min(sung), max(sung)
    if best[0] - worst[0] < _SECTIONS_DIFFER:
        return []
    return [
        # MSG: On the score screen: the times in the song, e.g. 1:05 - 1:30, sung best.
        _("Best part: %(start)s - %(end)s", start=_clock(best[1][0]), end=_clock(best[1][1])),
        # MSG: On the score screen: the times in the song, e.g. 1:05 - 1:30, most in need of practice.
        _(
            "To practise: %(start)s - %(end)s",
            start=_clock(worst[1][0]),
            end=_clock(worst[1][1]),
        ),
    ]


def _clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def describe_song_range(low: int, high: int) -> str:
    # MSG: The lowest and highest notes of a song's melody, e.g. "The song: C3 - A4".
    return _("The song: %(low)s - %(high)s", low=note_name(low), high=note_name(high))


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
