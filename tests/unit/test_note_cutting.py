"""Tests for cutting sung vocals into the notes of a chart."""

import numpy as np
import pytest

from ganja.lib import note_cutting
from ganja.lib.note_cutting import HOP_S, SAMPLERATE, SungCurve, cut_notes

SCALE = [60, 62, 64, 65, 67, 69, 71]


def _curve(*segments, vibrato=0.0, tuning=0.0):
    """A curve from (seconds, MIDI note or None) segments; None is silence.
    Attacks are placed where singing starts out of silence."""
    midi, sung, starts = [], [], []
    for seconds, note in segments:
        n = round(seconds / HOP_S)
        if note is not None and not (sung and sung[-1]):
            starts.append(len(midi))
        midi += (
            list(note + vibrato * np.sin(2 * np.pi * 5.5 * np.arange(n) * HOP_S))
            if (note is not None)
            else [np.nan] * n
        )
        sung += [note is not None] * n
    sung = np.array(sung)
    attack = np.full(len(sung), 0.01)
    attack[starts] = 1.0
    return SungCurve(
        midi=np.array(midi) + tuning,
        confidence=np.where(sung, 0.9, 0.0),
        level=np.where(sung, 0.0, -60.0),
        attack=attack,
        tuning=tuning,
    )


def _pitches(curve):
    return [round(n.pitch, 2) for n in cut_notes(curve)]


def test_held_notes_become_notes():
    notes = cut_notes(_curve((0.5, None), (0.5, 60), (0.5, 64), (0.3, None)))

    assert [n.pitch for n in notes] == [60, 64]
    assert notes[0].start == pytest.approx(0.5, abs=0.03)
    assert notes[1].start == pytest.approx(1.0, abs=0.05)
    assert notes[1].end == pytest.approx(1.5, abs=0.03)


def test_wide_vibrato_stays_one_note():
    assert _pitches(_curve((2.0, 67), (0.5, None), vibrato=1.0)) == [67]


def test_notes_keep_the_recordings_tuning():
    """A record half a semitone flat: rounded to A = 440 Hz, its notes would
    land a semitone apart at random."""
    assert _pitches(_curve((0.5, 60), (0.5, 64), tuning=-0.46)) == [59.54, 63.54]


def test_sliding_up_into_a_note_is_part_of_it():
    slide = [(0.01, 60 + 4 * i / 10) for i in range(10)]

    notes = cut_notes(_curve((0.3, None), *slide, (0.6, 64), (0.3, None)))

    assert [n.pitch for n in notes] == [64]
    assert notes[0].start == pytest.approx(0.3, abs=0.03)


def test_syllables_on_one_pitch_are_notes_of_their_own():
    notes = cut_notes(_curve((0.3, None), (0.6, 62), (0.05, None), (0.6, 62), (0.3, None)))

    assert [n.pitch for n in notes] == [62, 62]
    assert notes[1].start == pytest.approx(0.95, abs=0.04)


@pytest.mark.parametrize(
    "attack, dip, pitches", [(0.2, 10, [68, 68]), (0.05, 10, [68]), (0.2, 3, [68])]
)
def test_a_weak_attack_starts_a_syllable_where_the_voice_dips(attack, dip, pitches):
    curve = _curve((0.42, 68), (0.5, None))
    curve.midi += 0.2
    curve.level[17:20] -= dip
    curve.attack[22] = attack

    assert _pitches(curve) == pitches


@pytest.mark.parametrize("seconds, longest", [(1.6, 1.2), (0.8, 0.24)])
def test_only_a_long_note_pulses_with_vibrato(seconds, longest):
    curve = _curve((seconds, 68), (0.5, None))
    curve.midi += 0.2
    for start in range(18, round(seconds / HOP_S) - 10, 20):
        curve.level[start - 5 : start - 2] -= 10
        curve.attack[start] = 0.2

    assert max(n.length for n in cut_notes(curve)) == pytest.approx(longest, abs=0.05)


def test_a_tracking_error_is_not_a_note():
    assert _pitches(_curve((0.5, 60), (0.05, 72), (0.5, 60), (0.2, None))) == [60]


def _octave_up_for(seconds, likelihood_below):
    """A note at 69 the tracker hears at 81 for a while, this sure of 69 meanwhile."""
    curve = _curve((0.9, 69), (seconds, 81), (1.8, 69), (0.3, None))
    bins = np.arange(30.0, 90.0, 0.2)

    def heard(notes, likelihood):
        peaks = np.exp(-0.5 * ((bins[None] - np.nan_to_num(notes)[:, None]) / 0.3) ** 2)
        return likelihood[:, None] * peaks

    below = np.where(curve.midi == 81, likelihood_below, 0.0)
    likelihoods = np.maximum(
        heard(curve.midi, curve.confidence), heard(np.full(len(below), 69.0), below)
    )
    curve.other_octave = note_cutting.hear_other_octave(
        likelihoods, bins, curve.midi, curve.confidence
    )
    return curve


def test_a_held_note_heard_at_either_octave_stays_whole():
    """In "find" of The Phantom of the Opera the octave above sounded louder than the note."""
    assert _pitches(_octave_up_for(0.25, 0.7)) == [69]


@pytest.mark.parametrize(
    "frames, attack_after, pitches",
    [(20, 0.1, [69]), (20, 1.0, [69, 69]), (50, 0.1, [69, 81, 69])],
    ids=["a hop", "a hop before a new syllable", "a lasting leap"],
)
def test_a_hop_of_an_octave_and_back_is_not_a_note(frames, attack_after, pitches):
    """Two singing an octave apart: the tracker may hop to the other for a moment."""
    back = 90 + frames
    curve = _curve((0.9, 69), (frames * HOP_S, 81), (1.0, 69))
    curve.attack[back] = attack_after

    joined = note_cutting._join_held([(0, 90, 33), (90, back, 45), (back, back + 100, 33)], curve)

    assert [pitch + 36 for _, _, pitch in joined] == pitches


def test_a_quick_turn_within_a_held_note_is_kept():
    curve = _curve((0.8, 60), (0.25, 62), (0.8, 60), (0.3, None))
    curve.attack[[80, 105]] = 0.3

    assert _pitches(curve) == [60, 62, 60]


@pytest.mark.parametrize(
    "attack, dip, pitches",
    [(0.05, 0, [60]), (0.05, 12, [60, 60]), (1.0, 0, [60, 60])],
    ids=["held on", "a pause", "a new syllable"],
)
def test_notes_on_one_pitch_are_one_unless_sung_anew(attack, dip, pitches):
    curve = _curve((1.6, 60))
    curve.attack[80] = attack
    curve.level[77:80] -= dip

    joined = note_cutting._join_held([(0, 79, 24), (80, 160, 24)], curve)

    assert [60] * len(joined) == pitches


def test_reverb_after_a_note_is_not_sung():
    curve = _curve((0.6, 60), (0.8, 60), (0.2, None))
    curve.level[60:] -= 20

    (note,) = cut_notes(curve)

    assert note.end == pytest.approx(0.6, abs=0.03)


def test_unsure_or_silent_vocals_have_no_notes():
    curve = _curve((1.0, 60))
    curve.confidence[:] = 0.2

    assert cut_notes(curve) == []


@pytest.mark.parametrize("likelihood", [0.0, 0.05])
def test_breath_and_noise_are_no_harmony(likelihood):
    bins = np.arange(30.0, 90.0, 0.2)
    likelihoods = np.full((100, len(bins)), likelihood)

    voices = note_cutting.hear_voices(
        _tone(262, 1.0), likelihoods, bins, np.full(100, likelihood), 0.0
    )

    assert not voices.any()


def test_a_note_heard_far_below_a_chord_is_nobodys():
    """Under Bohemian Rhapsody's "all", the tracker heard an octave below the choir."""
    bins = np.arange(30.0, 90.0, 0.2)
    peaks = [0.4 * np.exp(-0.5 * ((bins - note) / 0.3) ** 2) for note in (48, 60)]
    chord = _tone(261.6, 1.0) + _tone(392.0, 1.0)

    voices = note_cutting.hear_voices(
        chord, np.tile(sum(peaks), (100, 1)), bins, np.full(100, 0.4), 0.0
    )

    heard = voices[50] > 0.1
    assert heard[60 - 36] and not heard[48 - 36]


def test_one_sure_voice_is_no_harmony():
    bins = np.arange(30.0, 90.0, 0.2)
    likelihoods = np.tile(0.9 * np.exp(-0.5 * ((bins - 60) / 0.3) ** 2), (100, 1))

    voices = note_cutting.hear_voices(_tone(262, 1.0), likelihoods, bins, np.full(100, 0.9), 0.0)

    assert not voices.any()


def _choir(seconds, likelihood):
    """Voices the tracker hears no better than this, between clear lead singing."""
    curve = _curve((20.0, 60), (seconds, 60), (20.0, 60))
    choir = slice(2000, 2000 + round(seconds / HOP_S))
    curve.confidence[choir] = 0.2
    curve.voices = np.zeros((len(curve.midi), len(note_cutting._PITCHES)))
    curve.voices[choir, 60 - 36] = likelihood
    return curve


def test_a_choir_nobody_leads_is_a_free_section():
    ((start, end),) = note_cutting.free_sections(_choir(20.0, 0.2))

    assert start == pytest.approx(20, abs=2.5) and end == pytest.approx(40, abs=2.5)


@pytest.mark.parametrize("seconds, likelihood", [(20.0, 0.5), (3.0, 0.2)])
def test_a_harmony_moving_together_or_soon_over_is_charted(seconds, likelihood):
    assert note_cutting.free_sections(_choir(seconds, likelihood)) == []


def test_a_lone_singer_the_tracker_fails_on_is_no_free_section():
    curve = _choir(20.0, 0.2)
    curve.voices[:] = 0.0

    assert note_cutting.free_sections(curve) == []


def test_notes_never_overlap():
    rng = np.random.default_rng(3)
    song = [(rng.uniform(0.12, 0.6), int(rng.choice(SCALE))) for _ in range(60)]
    curve = _curve(*song)
    curve.attack = rng.uniform(0, 1, len(curve.midi))

    notes = cut_notes(curve)

    assert len(notes) > 20
    assert all(a.end <= b.start + 1e-9 and a.length > 0 for a, b in zip(notes, notes[1:]))


def _tone(frequency, seconds, vibrato=0.0):
    at = np.arange(int(seconds * SAMPLERATE)) / SAMPLERATE
    bend = 2 ** (vibrato * np.sin(2 * np.pi * 5.5 * at) / 12)
    phase = 2 * np.pi * np.cumsum(frequency * bend) / SAMPLERATE
    return sum(np.sin(k * phase) / k for k in range(1, 8)).astype(np.float32) * 0.2


def test_an_attack_is_heard_where_singing_starts_and_not_in_vibrato():
    vocals = np.concatenate([np.zeros(SAMPLERATE // 2, np.float32), _tone(220, 1.5, vibrato=1.0)])
    frames = 1 + len(vocals) // 160

    attack = note_cutting.measure_attack(vocals, frames)

    assert len(attack) == frames
    assert np.argmax(attack) == pytest.approx(50, abs=3)
    assert attack[70:190].max() < 0.25 * attack.max()


@pytest.mark.parametrize("samples", [0, 1, 159, 1000])
def test_very_short_vocals_are_measured(samples):
    vocals = np.zeros(samples, np.float32)
    frames = 1 + samples // 160

    assert len(note_cutting.measure_level(vocals, frames)) == frames
    assert len(note_cutting.measure_attack(vocals, frames)) == frames
