"""Why a song could not be made karaoke, and what to do about it, in plain words."""

import enum

from flask_babel import _


class Problem(enum.Enum):
    """What stopped a song's processing, as the database stores it."""

    TRACK = "track"
    NO_WORDS = "no_words"
    WRONG_LYRICS = "wrong_lyrics"
    TIMING = "timing"
    # No failure: there was nothing to take out, which someone may not expect.
    NO_SINGER = "no_singer"

    def explain(self) -> str:
        """The problem in the language of whoever is told."""
        return {
            # MSG: Why a song could not be made karaoke, and what to do. "Log" is a heading on the same page.
            Problem.TRACK: _(
                "The singer could not be separated from the music. Try again; if it keeps"
                " failing, the log below says why."
            ),
            # MSG: Why a song could not be made karaoke, and what to do. The arrow is the icon of a button beside it.
            Problem.NO_WORDS: _(
                "No lyrics were found, and too few words could be made out in the singing. If the"
                " song has words, press the round arrow to pick where its lyrics come from. If it has none,"
                " there is nothing to fix: it plays with its own video and sound."
            ),
            # MSG: Why a song could not be made karaoke, and what to do. The arrow is the icon of a button beside it.
            Problem.WRONG_LYRICS: _(
                "The lyrics found do not match most of the singing, and listening to it did not"
                " give enough words either. Press the round arrow to pick where its lyrics come from."
            ),
            # MSG: Why a song could not be made karaoke, and what to do.
            Problem.TIMING: _(
                "Listening to the singing kept failing, so there are no lyrics to show. Close"
                " games and other programs that use the graphics card, then try again."
            ),
            # MSG: Shown for a song left as it is because no singer was heard in it.
            Problem.NO_SINGER: _(
                "No singer was heard, so it is taken for a karaoke track or an instrumental and"
                " plays with its own video and sound."
            ),
        }[self]
