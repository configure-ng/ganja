"""Tests for ScoreKeeper: real singing scores from mic audio against the song."""

import zipfile

import numpy as np
import pytest

from ganja.lib import pitch
from ganja.lib import score_keeper as sk
from ganja.lib.chart import Note
from ganja.lib.duet import BOTH, FIRST, SECOND, Cast
from ganja.lib.events import EventSystem
from ganja.lib.score_keeper import Melody, PlaybackState, ScoreKeeper

MIC_RATE = 16000
CHUNK = 800  # 50 ms, as the sound manager delivers it
# C, G, Am, F: two seconds each.
CHORDS = [[48, 60, 64, 67], [43, 59, 62, 67], [45, 60, 64, 69], [41, 60, 65, 69]]
SONG_S = 8.0
RNG = np.random.default_rng(3)


def _tone(midi: float, seconds: float, rate: int, harmonics: int = 6) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    phase = 2 * np.pi * 440 * 2 ** ((midi - 69) / 12) * t
    return sum(np.sin(k * phase) / k for k in range(1, harmonics + 1))


def _backing(semitones: int = 0) -> np.ndarray:
    rate = pitch.BACKING_SAMPLERATE
    x = np.concatenate([sum(_tone(m + semitones, 2.0, rate) for m in c) for c in CHORDS])
    return (x / np.abs(x).max()).astype(np.float32)


def _sing(notes_per_chord, semitones: int = 0, level: float = 0.3) -> np.ndarray:
    """Half-second notes with short breaths; notes_per_chord(chord) picks each note."""
    out = []
    for chord in CHORDS:
        for _ in range(4):
            note = _tone(notes_per_chord(chord) + semitones, 0.4, MIC_RATE, harmonics=8)
            out += [note / np.abs(note).max() * level, np.zeros(int(0.1 * MIC_RATE))]
    return np.concatenate(out) + RNG.normal(0, 0.002, int(SONG_S * MIC_RATE))


def in_tune(chord):
    return RNG.choice(chord[1:]) % 12 + 60


def off_key(chord):
    return RNG.uniform(55, 72)


def silence():
    return RNG.normal(0, 0.002, int(SONG_S * MIC_RATE))


class _Song:
    """A ScoreKeeper over a fake playback whose position the test drives."""

    def __init__(
        self, monkeypatch, semitones=0, enabled=True, backing=None, melody=None, cast=None
    ):
        monkeypatch.setattr(
            sk, "decode_audio", lambda path: _backing() if backing is None else backing
        )
        self.now = 100.0
        monkeypatch.setattr(sk.time, "monotonic", lambda: self.now)
        self.events = EventSystem()
        self.state = PlaybackState("PB1", "/songs/song.mp4", semitones, None, False)
        self.captures = []
        self.pitches = []
        self.matches = []
        self.heard = []
        self.keeper = ScoreKeeper(
            events=self.events,
            set_capture=self.captures.append,
            get_playback=lambda: self.state,
            is_enabled=lambda: enabled,
            spawn=lambda f, *args: f(*args),
            get_melody=lambda path: melody,
            on_pitch=self.pitches.append,
            on_match=self.matches.append,
            get_cast=lambda: cast,
            on_audio=lambda *heard: self.heard.append(heard),
        )

    def play(self, **mics: np.ndarray) -> dict | None:
        self.events.emit("playback_started")
        for start in range(0, int(SONG_S * MIC_RATE), CHUNK):
            self.now += CHUNK / MIC_RATE
            self.state.position = (start + CHUNK) / MIC_RATE
            for mic, signal in mics.items():
                chunk = np.clip(signal[start : start + CHUNK], -1, 1)
                self.keeper.feed(mic, (chunk * 32767).astype(np.int16).tobytes(), MIC_RATE)
        return self.keeper.result("PB1")


def test_singing_in_tune_beats_singing_off_key(monkeypatch):
    good = _Song(monkeypatch).play(mic=_sing(in_tune))
    bad = _Song(monkeypatch).play(mic=_sing(off_key))

    assert good["mics"][0]["score"] >= 85
    assert bad["mics"][0]["score"] <= 50


def test_no_mic_means_no_score(monkeypatch):
    """Nothing to measure skips the score screen, rather than inventing a number."""
    assert _Song(monkeypatch).play() is None


def test_a_mic_on_but_unsung_scores_zero(monkeypatch):
    assert _Song(monkeypatch).play(mic=silence()) == {
        "mics": [{"number": 1, "score": 0, "details": None, "part": None, "name": None}],
        "combined": None,
    }


def test_duet_scores_each_mic_and_their_average(monkeypatch):
    result = _Song(monkeypatch).play(a=_sing(in_tune), b=_sing(off_key))

    first, second = result["mics"]
    assert (first["number"], second["number"]) == (1, 2)
    assert first["score"] > second["score"]
    assert result["combined"] == round((first["score"] + second["score"]) / 2)


def test_an_unused_mic_leaves_the_duet_but_keeps_numbering(monkeypatch):
    """Mic 2 stays Mic 2 when only it was sung into."""
    result = _Song(monkeypatch).play(a=silence(), b=_sing(in_tune))

    assert [mic["number"] for mic in result["mics"]] == [2]
    assert result["combined"] is None


def test_a_mic_that_only_caught_a_little_of_the_song_leaves_the_duet(monkeypatch):
    monkeypatch.setattr(sk, "_MIN_SUNG_S", 0.2)
    caught = silence()
    caught[: MIC_RATE // 2] += _tone(60, 0.5, MIC_RATE) * 0.1

    result = _Song(monkeypatch).play(a=_sing(in_tune), b=caught)

    assert [mic["number"] for mic in result["mics"]] == [1] and result["combined"] is None


def test_singing_follows_a_key_change(monkeypatch):
    """A transposed song is heard shifted; following it is in tune, ignoring it is not."""
    followed = _Song(monkeypatch, semitones=2).play(mic=_sing(in_tune, semitones=2))
    ignored = _Song(monkeypatch, semitones=2).play(mic=_sing(in_tune))

    assert followed["mics"][0]["score"] >= 85
    assert ignored["mics"][0]["score"] < followed["mics"][0]["score"] - 30


def test_audio_while_paused_is_not_scored(monkeypatch):
    song = _Song(monkeypatch)
    song.events.emit("playback_started")
    song.state.position, song.state.is_paused = 1.0, True

    song.keeper.feed("mic", (_sing(in_tune)[:CHUNK] * 32767).astype(np.int16).tobytes(), MIC_RATE)

    assert song.keeper.result("PB1") == {
        "mics": [{"number": 1, "score": 0, "details": None, "part": None, "name": None}],
        "combined": None,
    }


def test_result_is_only_for_the_song_that_played(monkeypatch):
    song = _Song(monkeypatch)
    song.play(mic=_sing(in_tune))

    assert song.keeper.result("PB0") is None
    assert song.keeper.result(None) is None


def test_mics_are_captured_only_while_a_song_plays(monkeypatch):
    song = _Song(monkeypatch)
    song.events.emit("playback_started")
    song.events.emit("song_ended", "complete")

    assert song.captures == [song.keeper.feed, None]


def test_disabled_scoring_listens_to_nothing(monkeypatch):
    decoded = []
    song = _Song(monkeypatch, enabled=False)
    monkeypatch.setattr(sk, "decode_audio", lambda path: decoded.append(path))

    song.events.emit("playback_started")

    assert song.captures == []
    assert decoded == []


def test_an_undecodable_song_has_no_score(monkeypatch):
    monkeypatch.setattr(sk, "decode_audio", lambda path: None)
    song = _Song(monkeypatch)
    monkeypatch.setattr(sk, "decode_audio", lambda path: None)

    assert song.play(mic=_sing(in_tune)) is None


class TestDecodeAudio:
    @pytest.fixture
    def ffmpeg(self, monkeypatch):
        calls = []

        def fake_run(cmd, input=None, **kwargs):
            calls.append((cmd, input))
            return type("Done", (), {"returncode": 0, "stdout": b"\x00\x40" * 4, "stderr": b""})

        monkeypatch.setattr(sk.subprocess, "run", fake_run)
        return calls

    def test_decodes_a_song_file_to_mono_floats(self, ffmpeg):
        samples = sk.decode_audio("/songs/song.mp4")

        cmd, stdin = ffmpeg[0]
        assert cmd[:2] == ["ffmpeg", "-nostdin"] and "/songs/song.mp4" in cmd and stdin is None
        assert cmd[cmd.index("-ar") + 1] == str(pitch.BACKING_SAMPLERATE)
        assert np.allclose(samples, 0.5)

    def test_streams_the_mp3_out_of_a_zipped_cdg(self, ffmpeg, tmp_path):
        archive = tmp_path / "Song.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("Song.cdg", b"graphics")
            z.writestr("Song.MP3", b"mp3 bytes")

        sk.decode_audio(str(archive))

        cmd, stdin = ffmpeg[0]
        assert "-nostdin" not in cmd and cmd[cmd.index("-i") + 1] == "pipe:0"
        assert stdin == b"mp3 bytes"


# The melody of the test song as a chart: each chord's notes in turn, half a
# second apart, as _sing() sings them.
MELODY_NOTES = [c[1 + i % 3] % 12 + 60 for c in CHORDS for i in range(4)]
CHART = Melody([Note(0.5 * i, 0.4, p) for i, p in enumerate(MELODY_NOTES)], offset=0.0)


def _melody_singer(shift=0.0):
    notes = iter(MELODY_NOTES)
    return lambda chord: next(notes) + shift


def test_with_a_chart_singing_the_melody_beats_singing_around_it(monkeypatch):
    melody = _Song(monkeypatch, melody=CHART).play(mic=_sing(_melody_singer()))
    chord_tones = _Song(monkeypatch, melody=CHART).play(mic=_sing(in_tune))
    off = _Song(monkeypatch, melody=CHART).play(mic=_sing(_melody_singer(1.0)))

    assert melody["mics"][0]["score"] >= 90
    # Harmony scoring rewards any chord tone; the chart wants the melody's.
    assert chord_tones["mics"][0]["score"] < melody["mics"][0]["score"] - 20
    assert off["mics"][0]["score"] < 50


def test_with_a_chart_the_melody_an_octave_down_is_right(monkeypatch):
    low = _Song(monkeypatch, melody=CHART).play(mic=_sing(_melody_singer(-12.0)))

    assert low["mics"][0]["score"] >= 90


def test_with_a_chart_the_key_change_moves_the_notes(monkeypatch):
    followed = _Song(monkeypatch, semitones=2, melody=CHART).play(
        mic=_sing(_melody_singer(), semitones=2)
    )

    assert followed["mics"][0]["score"] >= 90


def test_a_key_changed_as_the_song_plays_moves_the_notes_from_there(monkeypatch):
    song = _Song(monkeypatch, melody=CHART)
    sung = _sing(_melody_singer(), semitones=3)
    sung[: len(sung) // 2] = _sing(_melody_singer())[: len(sung) // 2]
    get_playback = song.keeper._get_playback

    def playback():
        state = get_playback()
        state.semitones = 3 if (state.position or 0) > SONG_S / 2 else 0
        return state

    song.keeper._get_playback = playback

    assert song.play(mic=sung)["mics"][0]["score"] >= 90


def test_with_a_chart_the_backing_is_not_analysed(monkeypatch):
    song = _Song(monkeypatch, melody=CHART)
    decoded = []
    monkeypatch.setattr(sk, "decode_audio", lambda path: decoded.append(path))

    song.events.emit("playback_started")

    assert decoded == []


def test_pitch_goes_to_the_tv_as_it_is_sung(monkeypatch):
    song = _Song(monkeypatch)
    song.play(a=silence(), b=_sing(_melody_singer()))

    by_mic = {}
    for message in song.pitches:
        by_mic.setdefault(message["mic"], []).extend(message["frames"])
    assert set(by_mic) == {1, 2}
    # The silent mic sends no notes; the singing one sends the melody.
    assert all(note is None for _, note in by_mic[1])
    sung = [note for t, note in by_mic[2] if note is not None and 0.1 < t % 0.5 < 0.35]
    assert len(sung) > 100
    first = [note for t, note in by_mic[2] if note is not None and 0.1 < t < 0.35]
    assert first and abs(np.median(first) - MELODY_NOTES[0]) < 0.3


def _live(song):
    frames = []
    for message in song.pitches:
        frames.extend(message["frames"])
    return frames


def test_a_soft_low_note_after_loud_singing_still_shows(monkeypatch):
    """A baritone dropping to a soft low note: a sixth of the loud level, at 98 Hz."""
    loud = _tone(67, 2.0, MIC_RATE, harmonics=8)
    soft = _tone(43, 2.0, MIC_RATE, harmonics=8)
    voice = np.concatenate(
        [
            np.zeros(MIC_RATE // 2),
            loud / np.abs(loud).max() * 0.4,
            soft / np.abs(soft).max() * 0.06,
            np.zeros(4 * MIC_RATE),
        ]
    )
    song = _Song(monkeypatch)
    song.play(a=voice + RNG.normal(0, 0.002, len(voice)))

    low = [note for t, note in _live(song) if 2.8 < t < 4.3]
    shown = [note for note in low if note is not None]
    assert len(shown) > 0.9 * len(low)
    assert abs(np.median(shown) - 43) < 0.3


def test_a_note_is_followed_through_a_rough_patch_but_silence_ends_it(monkeypatch):
    """A held note with a breathy dip in the middle, then a rest."""
    note = _tone(57, 2.0, MIC_RATE, harmonics=8)
    note = note / np.abs(note).max() * 0.3
    dip = slice(int(0.9 * MIC_RATE), int(1.1 * MIC_RATE))
    note[dip] = note[dip] * 0.35 + RNG.normal(0, 0.03, dip.stop - dip.start)
    voice = np.concatenate([note, np.zeros(6 * MIC_RATE)])
    song = _Song(monkeypatch)
    song.play(a=voice + RNG.normal(0, 0.002, len(voice)))

    frames = _live(song)
    held = [n for t, n in frames if 0.2 < t < 1.9]
    assert all(n is not None and abs(n - 57) < 0.5 for n in held)
    assert all(n is None for t, n in frames if 2.3 < t < 7.5)


def test_an_octave_slip_inside_a_note_is_put_back():
    """A frame whose overtone drowns the note is the note being sung, not a leap."""
    track = sk._MicTrack(MIC_RATE, {})
    sung = _tone(60, 0.05, MIC_RATE)
    overtone = _tone(72, 0.05, MIC_RATE, harmonics=1) + 0.25 * _tone(60, 0.05, MIC_RATE, 1)
    gate = 0.01

    assert sk._follow(track, sung, MIC_RATE, 1.0, 0.3, gate) == pytest.approx(60, abs=0.1)
    assert sk._follow(track, overtone, MIC_RATE, 1.02, 0.3, gate) == pytest.approx(60, abs=0.2)
    # After a rest, a new note an octave up is the singer's, not a slip.
    assert sk._follow(track, overtone, MIC_RATE, 2.0, 0.3, gate) == pytest.approx(72, abs=0.2)


def test_soft_singing_shows_but_the_speakers_do_not(monkeypatch):
    song = _Song(monkeypatch)
    soft = _sing(in_tune, level=0.02) - RNG.normal(0, 0.0015, int(SONG_S * MIC_RATE))
    room = np.resize(_tone(60, 1.0, MIC_RATE), int(SONG_S * MIC_RATE)) * 0.003

    song.play(sung=soft, table=room + RNG.normal(0, 0.0005, len(room)))

    frames = {1: [], 2: []}
    for message in song.pitches:
        frames[message["mic"]] += message["frames"]
    assert np.mean([note is not None for t, note in frames[1] if 0.1 < t % 0.5 < 0.35]) > 0.8
    # Once a moment of the room has been heard, it is known for what it is.
    assert all(note is None for t, note in frames[2] if t > 1)


def test_frames_are_timed_by_when_they_were_sung_however_late_they_come(monkeypatch):
    """Deliveries and position reports both come late, by more or by less."""
    song = _Song(monkeypatch)
    song.events.emit("playback_started")
    # One note begins at 5 s.
    voice = np.concatenate([np.zeros(5 * MIC_RATE), _tone(57, 3.0, MIC_RATE) * 0.1])
    voice += RNG.normal(0, 0.0005, len(voice))
    start = song.now
    for at in range(0, len(voice), CHUNK):
        sung = (at + CHUNK) / MIC_RATE
        song.now = start + sung + sk._CAPTURE_DELAY_S + RNG.uniform(0, 0.03)
        if int(sung) != int(song.state.position or -1):
            song.state.position = song.now - start - RNG.uniform(0, 0.02)
        song.keeper.feed(
            "mic", (voice[at : at + CHUNK] * 32767).astype(np.int16).tobytes(), MIC_RATE
        )

    frames = _live(song)[100:]
    gaps = np.diff([t for t, _ in frames])
    assert gaps.min() > 0.01 and gaps.max() < 0.03
    assert next(t for t, note in frames if note is not None) == pytest.approx(5.0, abs=0.03)


def test_the_song_clock_follows_a_seek_and_a_new_tempo():
    clock = sk._SongClock()
    clock.report(10.0, 1.0, now=50.0)
    clock.report(10.96, 1.0, now=51.0)  # 40 ms late: the earlier report is nearer
    assert clock.position(51.5) == pytest.approx(11.5)

    clock.report(30.0, 1.0, now=52.0)
    assert clock.position(52.5) == pytest.approx(30.5)

    clock.report(31.0, 0.8, now=53.0)
    assert clock.position(54.0) == pytest.approx(31.8)

    # A tempo heard of before the player's next report: the song has not gone back.
    clock.report(31.0, 1.0, now=54.0)
    assert clock.position(54.5) == pytest.approx(32.3)


def test_a_score_comes_with_how_it_was_reached(monkeypatch):
    result = _Song(monkeypatch, melody=CHART).play(mic=_sing(_melody_singer()))

    details = result["mics"][0]["details"]
    assert details["pitch"] >= 90
    assert {"stability", "vibrato", "expression", "low", "high"} <= details.keys()


def test_the_score_kept_is_the_one_shown(monkeypatch):
    song = _Song(monkeypatch, melody=CHART)
    shown = song.play(mic=_sing(_melody_singer()))
    song.keeper.feed("mic", (silence()[:CHUNK] * 32767).astype(np.int16).tobytes(), MIC_RATE)

    assert song.keeper.final_result() == shown


def test_without_a_score_screen_the_score_is_still_kept(monkeypatch):
    song = _Song(monkeypatch, melody=CHART)
    song.play(mic=_sing(_melody_singer()))
    song.keeper._shown = None

    assert song.keeper.final_result()["mics"][0]["score"] >= 90


def test_a_song_is_over_once_its_score_is_asked_for(monkeypatch):
    song = _Song(monkeypatch, melody=CHART)
    assert not song.keeper.is_song_over
    song.play(mic=_sing(_melody_singer()))
    assert song.keeper.is_song_over


def test_a_song_nobody_sang_has_no_score_to_keep(monkeypatch):
    song = _Song(monkeypatch, melody=CHART)
    assert song.keeper.final_result() is None

    song.play(mic=silence())
    assert song.keeper.final_result() is None


def test_a_song_restarted_in_place_is_scored_from_the_top(monkeypatch):
    """Singing it well once and then not at all is not a good performance."""
    song = _Song(monkeypatch, melody=CHART)
    song.play(mic=_sing(_melody_singer()))
    for start in range(0, int(SONG_S * MIC_RATE), CHUNK):
        song.state.position = (start + CHUNK) / MIC_RATE
        chunk = silence()[start : start + CHUNK]
        song.keeper.feed("mic", (chunk * 32767).astype(np.int16).tobytes(), MIC_RATE)

    assert song.keeper.result("PB1")["mics"][0]["score"] == 0
    # The TV no longer shows how it went the first time.
    assert song.matches[-1]["mics"] == []


def test_a_slowed_down_song_is_scored_by_its_own_time(monkeypatch):
    """At 80% tempo each note lasts longer to the ear, but not in the song."""
    song = _Song(monkeypatch, melody=CHART)
    song.state.tempo = 0.8
    notes = [
        part
        for p in MELODY_NOTES
        for part in (_tone(p, 0.4 / 0.8, MIC_RATE), np.zeros(int(0.1 / 0.8 * MIC_RATE)))
    ]
    voice = np.concatenate(notes) * 0.1
    song.events.emit("playback_started")
    for start in range(0, len(voice) - CHUNK, CHUNK):
        song.state.position = (start + CHUNK) / MIC_RATE * 0.8
        chunk = (voice[start : start + CHUNK] * 32767).astype(np.int16).tobytes()
        song.keeper.feed("mic", chunk, MIC_RATE)

    assert song.keeper.result("PB1")["mics"][0]["score"] >= 90


def test_singing_in_a_free_section_is_not_tracked_or_judged(monkeypatch):
    half = len(MELODY_NOTES) // 4  # in seconds: a note each half second
    lead = Melody([n for n in CHART.notes if n.start < half], 0.0, free=[[half, 1000.0]])
    song = _Song(monkeypatch, melody=lead)

    sung_wrong = iter(p + (6 if i * 0.5 >= half else 0) for i, p in enumerate(MELODY_NOTES))
    score = song.play(mic=_sing(lambda chord: next(sung_wrong)))

    assert score["mics"][0]["score"] >= 90
    frames = [frame for message in song.pitches for frame in message["frames"]]
    assert all(note is None for at, note in frames if at >= half)


def test_in_a_duet_a_mic_is_judged_by_the_part_it_sang(monkeypatch):
    chords = len(CHART.notes) // 4
    shared = [Note(n.start, n.length, n.pitch, 1 + i // 4 % 2) for i, n in enumerate(CHART.notes)]
    sung = _sing(_melody_singer())
    of_first = np.arange(len(sung)) * chords // len(sung) % 2 == 0

    both = _Song(monkeypatch, melody=Melody(shared, 0.0)).play(
        a=np.where(of_first, sung, 0), b=np.where(of_first, 0, sung)
    )
    alone = _Song(monkeypatch, melody=CHART).play(mic=np.where(of_first, sung, 0))

    assert min(mic["score"] for mic in both["mics"]) >= 85
    assert alone["mics"][0]["score"] < 75


def test_the_report_shows_how_each_note_was_sung(monkeypatch):
    song = _Song(monkeypatch, melody=CHART)
    signal = _sing(_melody_singer())
    signal[int(4 * MIC_RATE) :] = 0  # stops halfway
    song.play(mic=signal)

    report = song.keeper.report()

    assert report["sections"] == [[0.0, 7.9]]
    assert len(report["notes"]) == len(MELODY_NOTES)
    (mic,) = report["mics"]
    assert min(mic["hits"][:8]) > 60 and max(mic["hits"][8:]) == 0
    assert 40 < mic["sections"][0] < 60
    # The line lies on the notes sung, and ends where the singing does.
    sung = [(at, note) for at, note in mic["line"] if note is not None]
    assert max(at for at, _ in sung) < 4.2
    assert np.median([abs(note - MELODY_NOTES[int(at / 0.5)]) for at, note in sung]) < 0.3


def test_there_is_no_report_without_a_chart(monkeypatch):
    song = _Song(monkeypatch)
    song.play(mic=_sing(in_tune))

    assert song.keeper.report() is None


def test_the_tv_hears_how_the_section_goes_as_it_is_sung(monkeypatch):
    song = _Song(monkeypatch, melody=CHART)
    song.play(mic=_sing(_melody_singer()))

    assert len(song.matches) <= SONG_S
    last = song.matches[-1]
    assert last["count"] == 1
    # Not held against the notes still to come.
    assert last["mics"][0]["number"] == 1 and last["mics"][0]["sections"][0] >= 80


def test_the_audio_goes_on_with_the_moment_it_was_sung(monkeypatch):
    song = _Song(monkeypatch, semitones=2)
    song.play(mic=silence())

    mic, pcm, rate, moment = song.heard[40]
    assert (mic, len(pcm), rate) == ("mic", 2 * CHUNK, MIC_RATE)
    assert moment.position == pytest.approx(40 * CHUNK / MIC_RATE, abs=0.05)
    assert (moment.tempo, moment.key) == (1.0, 2)


def test_a_mic_that_only_overhears_is_not_singing(monkeypatch):
    song = _Song(monkeypatch, melody=CHART)
    song.play(a=_sing(_melody_singer()), b=silence())

    assert song.keeper.singing_mics() == ["a"]


def _duet(cast, first_sings=lambda i: i < 8, second_sings=lambda i: i >= 6):
    """The test song sung by two mics: notes 0-5 are the first singer's, 6 and 7 both's,
    and the rest the second's; each mic sings those its function says."""

    def play(monkeypatch):
        singers = [FIRST] * 6 + [BOTH] * 2 + [SECOND] * 8
        notes = [Note(n.start, n.length, n.pitch, s) for n, s in zip(CHART.notes, singers)]
        song = _Song(monkeypatch, melody=Melody(notes, 0.0), cast=cast)
        sung = _sing(_melody_singer())
        at = np.arange(len(sung)) // (MIC_RATE // 2)
        a, b = (np.where([f(i) for i in at], sung, 0) for f in (first_sings, second_sings))
        result = song.play(a=a, b=b)
        return song, result, song.keeper.report()

    return play


def test_each_singer_of_a_duet_is_shown_their_own_and_the_shared_notes(monkeypatch):
    song, result, report = _duet(Cast(names=["Danny", "Sandy"]))(monkeypatch)

    assert [(m["part"], m["name"]) for m in result["mics"]] == [(1, "Danny"), (2, "Sandy")]
    assert min(m["score"] for m in result["mics"]) >= 85
    first, second = (mic["hits"] for mic in report["mics"])
    assert None not in first[:8] and first[8:] == [None] * 8
    assert None not in second[6:] and second[:6] == [None] * 6
    assert [mic["part"] for mic in song.matches[-1]["mics"]] == [1, 2]


def test_swapped_mics_take_each_others_part(monkeypatch):
    cast = Cast(names=["Danny", "Sandy"], swapped=True)
    _song, result, report = _duet(cast, lambda i: i >= 6, lambda i: i < 8)(monkeypatch)

    assert [(m["part"], m["name"]) for m in result["mics"]] == [(2, "Sandy"), (1, "Danny")]
    assert report["mics"][0]["hits"][:6] == [None] * 6


def test_a_singer_off_their_notes_is_still_shown_their_own_part(monkeypatch):
    _song, _result, report = _duet(Cast(), second_sings=lambda i: False)(monkeypatch)
    assert len(report["mics"]) == 1  # one mic alone is not held to a part

    _song, result, report = _duet(Cast(), second_sings=lambda i: True)(monkeypatch)
    assert report["mics"][1]["hits"][:6] == [None] * 6
    assert result["mics"][1]["score"] >= 85


def test_a_singer_who_took_the_wrong_part_is_judged_by_it(monkeypatch):
    _song, result, report = _duet(Cast(), lambda i: i >= 6, lambda i: i < 8)(monkeypatch)

    assert min(m["score"] for m in result["mics"]) >= 85
    assert report["mics"][0]["hits"][:6] == [None] * 6
