"""Tests for the analysis under a score: how a song was sung, beyond the notes hit."""

import json

import numpy as np

from pikaraoke.lib.chart import MelodyIndex, Note
from pikaraoke.lib.singing_analysis import Voice, analyse

HOP = 0.02
RNG = np.random.default_rng(5)
NOTES = [Note(1.5 * i, 1.2, pitch) for i, pitch in enumerate([60, 62, 64, 62, 67, 65, 64, 60])]


def _voice(shape=lambda t, note: 0.0, level=lambda t: 0.2, notes=tuple(NOTES)) -> Voice:
    """Sings the notes; shape(t, note) bends each away from its pitch over its time."""
    positions = np.arange(0, notes[-1].end + 0.5, HOP)
    sung = np.full(len(positions), np.nan)
    for note in notes:
        inside = (positions >= note.start) & (positions < note.end)
        sung[inside] = [note.pitch + shape(t - note.start, note) for t in positions[inside]]
    sung += RNG.normal(0, 0.02, len(sung))
    return Voice(positions, sung, np.array([level(t) for t in positions]), HOP)


def _vibrato(t, note):
    return 0.4 * np.sin(2 * np.pi * 5.8 * t) if t > 0.3 else 0.0


def test_plain_steady_singing():
    result = analyse(_voice(), MelodyIndex(NOTES))

    assert result["stability"] >= 95 and result["long_notes"] == 100
    assert result["vibrato"] == 0 and result["vibratos"] == 0 and result["scoops"] == 0
    assert result["expression"] == 0
    assert (result["low"], result["high"]) == (60, 67)
    json.dumps(result)  # saved with the play, so plain numbers only


def test_vibrato_is_counted_note_by_note_and_costs_no_stability():
    result = analyse(_voice(_vibrato), MelodyIndex(NOTES))

    assert result["vibratos"] == len(NOTES) and result["vibrato"] == 100
    assert result["stability"] >= 90


def test_a_melody_moving_by_step_is_neither_vibrato_nor_scoops():
    legato = [Note(0.3 * i, 0.3, 60 + i % 2) for i in range(20)]

    result = analyse(_voice(notes=legato), None)

    assert result["vibratos"] == 0 and result["scoops"] == 0


def test_scoops_up_into_notes_are_counted():
    result = analyse(_voice(lambda t, note: -2 * max(0.0, 1 - t / 0.16)), None)

    assert result["scoops"] == len(NOTES)


def test_a_wandering_voice_is_unstable():
    result = analyse(_voice(lambda t, note: 0.5 * np.sin(2 * np.pi * 0.9 * t)), None)

    assert result["stability"] < 60


def test_long_notes_let_go_early_are_not_sustained():
    held = analyse(_voice(), MelodyIndex(NOTES))
    dropped = analyse(_voice(lambda t, note: 0.0 if t < 0.4 else np.nan), MelodyIndex(NOTES))

    assert dropped["long_notes"] < 50 < held["long_notes"]


def test_long_notes_need_a_chart_with_some():
    short = [Note(0.5 * i, 0.4, 60) for i in range(8)]

    assert analyse(_voice(), None)["long_notes"] is None
    assert analyse(_voice(notes=short), MelodyIndex(short))["long_notes"] is None


def test_loud_and_soft_singing_is_expressive():
    result = analyse(_voice(level=lambda t: 0.3 if t % 6 < 3 else 0.06), None)

    assert result["expression"] == 100


def test_silence_has_nothing_to_analyse():
    voice = Voice(np.arange(10) * HOP, np.full(10, np.nan), np.zeros(10), HOP)

    result = analyse(voice, MelodyIndex(NOTES))

    assert result["low"] is None and result["stability"] == 0 and result["expression"] == 0
