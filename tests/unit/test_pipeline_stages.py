"""Tests for the karaoke pipeline's stages, with the model workers faked."""

import json
import wave
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

from ganja.lib import chart, pitch
from ganja.lib.karaoke_database import KaraokeDatabase
from ganja.lib.karaoke_file import loose_stems
from ganja.lib.lyrics import build_lyrics
from ganja.lib.youtube_dl import CaptionsUnavailable
from ganja.pipeline.config import LEAD_MODEL, PipelineConfig
from ganja.pipeline.context import (
    Background,
    CancelToken,
    Phase,
    PipelineCancelled,
    StageContext,
)
from ganja.pipeline.stages import audio, lyric_align, results
from ganja.pipeline.stages.audio import SeparateStage
from ganja.pipeline.stages.lyric_align import (
    LyricAlignStage,
    regroup_words,
)
from ganja.pipeline.stages.lyric_source import (
    CAPTIONS_FILE,
    NO_CAPTIONS_FILE,
    LyricSourceStage,
    lrclib_lines,
    lrclib_singers,
    sheet_from_lines,
)
from ganja.pipeline.stages.results import (
    FitToSingingStage,
    LyricsMismatch,
    NoteChartStage,
    SaveLyricsStage,
    WrongLyrics,
    lyrics_json,
    show_untimed_lyrics,
    start_notes,
    sung_notes,
)
from ganja.pipeline.workers.calls import model_call
from ganja.pipeline.workers.protocol import WorkerCancelled, WorkerDied, WorkerError

SONG = "/songs/Fukai Mori - Do As Infinity---abcdefghijk.mp4"

LRCLIB = [(12.0, "Ikutsu kanashimi"), (16.0, "Kimi no kokoro"), (20.0, "")]


class _Worker:
    """A model worker that answers each op with what the test says."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []
        self.on_card = True
        self.stopped = 0

    def stop(self):
        self.stopped += 1
        self.on_card = True

    def leave_card(self):
        self.on_card = False

    def call(self, op, on_started=None, **params):
        self.calls.append((op, params))
        if on_started:
            on_started(1)
        answer = self.answers[op]
        return answer(**params) if callable(answer) else answer


class _Workers:
    def __init__(self, stem=None, whisper=None):
        self.stem = _Worker(
            {"notes": {"notes": [], "free": []}, "separate": _broken} | (stem or {})
        )
        self.whisper = _Worker(whisper or {})


@pytest.fixture(autouse=True)
def no_ffmpeg(monkeypatch):
    """The song is not decoded for its chart: there is none, nor ffmpeg on GitHub."""
    monkeypatch.setattr(results, "to_wav", lambda source, wav, *args: wav.touch())


@pytest.fixture
def db(tmp_path):
    db = KaraokeDatabase(str(tmp_path / "ganja.db"))
    db.insert_songs([{"file_path": SONG, "youtube_id": "abcdefghijk", "format": "mp4"}])
    return db


def _ctx(tmp_path, choice=None):
    (tmp_path / "files").mkdir(exist_ok=True)
    (tmp_path / "tmp").mkdir(exist_ok=True)
    return StageContext(
        song_path=Path(SONG),
        files_dir=tmp_path / "files",
        tmp_dir=tmp_path / "tmp",
        config=PipelineConfig(),
        cancel=CancelToken(),
        lyrics_choice=choice,
    )


def _store_lrclib(db, offset=2.0):
    """LRCLIB lyrics as the lyrics lookup stores them: in the original's time."""
    lyrics = build_lyrics([(t - offset, text) for t, text in LRCLIB])
    lyrics["source"] = {"lrclib_id": 1, "duration": 200}
    db.set_lyrics(SONG, json.dumps(lyrics), offset)


# --- Japanese word timing ---


def test_whisper_pieces_are_cut_again_at_word_boundaries():
    words = [
        {"word": "夜", "start": 1.0, "end": 1.2},
        {"word": "に駆", "start": 1.2, "end": 1.6},
        {"word": "ける", "start": 1.6, "end": 2.0},
    ]

    regrouped = regroup_words(words, ["夜", "に", "駆ける"])

    assert [w["word"] for w in regrouped] == ["夜", "に", "駆ける"]
    assert regrouped[0] == {"word": "夜", "start": 1.0, "end": 1.2}
    assert regrouped[1]["start"] == 1.2 and regrouped[1]["end"] == pytest.approx(1.4)
    assert regrouped[2]["start"] == pytest.approx(1.4) and regrouped[2]["end"] == 2.0


def test_a_word_whisper_missed_takes_its_neighbours_time():
    words = [{"word": "夜", "start": 1.0, "end": 1.2}, {"word": "ける", "start": 1.6, "end": 2.0}]

    regrouped = regroup_words(words, ["夜", "に", "ける"])

    assert regrouped[1] == {"word": "に", "start": 1.2, "end": 1.2}


# --- Lyric sheets ---


def test_a_japanese_sheet_is_aligned_word_by_word():
    sheet = sheet_from_lines(["夜に駆ける", "...", "沈むように"], "lrclib")

    assert sheet.lines == ["夜に駆ける", "沈むように"]
    assert sheet.japanese
    assert sheet.align_lines[0].split() == ["夜", "に", "駆ける"]


def test_lrclib_lines_are_read_in_video_time(db):
    _store_lrclib(db, offset=2.0)

    assert lrclib_lines(db.get_lyrics(SONG)) == [list(line) for line in LRCLIB]


def _source(db, captions=None, sung="en", auto=None, name_singers=None):
    fetched = []

    def fetch(url, language, dest):
        fetched.append((url, language))
        if captions is None:
            return None
        path = f"{dest}/captions.en.srt"
        with open(path, "w", encoding="utf-8") as f:
            f.write(captions)
        return path

    def language(ctx):
        fetched.append(("detected", sung))
        return sung

    def fetch_auto(url, dest):
        fetched.append((url, "auto"))
        if auto is None:
            return None
        path = f"{dest}/captions.srt"
        with open(path, "w", encoding="utf-8") as f:
            f.write(auto)
        return path

    stage = LyricSourceStage(
        db,
        genius=lambda: None,
        get_duration=lambda s: 200,
        language=language,
        fetch_captions=fetch,
        fetch_auto_captions=fetch_auto,
        name_singers=name_singers or (lambda song, lines: None),
    )
    return stage, fetched


AGREEING_SRT = """1
00:00:12,000 --> 00:00:15,500
Ikutsu kanashimi

2
00:00:16,000 --> 00:00:19,000
Kimi no kokoro
"""


def test_lrclib_lyrics_are_lined_up_when_there_are_no_captions(db, tmp_path):
    _store_lrclib(db)
    stage, fetched = _source(db)
    ctx = _ctx(tmp_path)

    stage.run(ctx)

    sheet = ctx.artifacts["sheet"]
    assert sheet.origin == "lrclib" and sheet.lines == ["Ikutsu kanashimi", "Kimi no kokoro"]
    assert sheet.cues[0][0] == 12.0
    assert fetched == [("detected", "en"), ("https://www.youtube.com/watch?v=abcdefghijk", "en")]
    assert (ctx.files_dir / NO_CAPTIONS_FILE).is_file()


def test_captions_agreeing_with_lrclib_are_preferred_and_kept(db, tmp_path):
    _store_lrclib(db)
    stage, _ = _source(db, captions=AGREEING_SRT)
    ctx = _ctx(tmp_path)

    stage.run(ctx)

    assert ctx.artifacts["sheet"].origin == "captions"
    assert (ctx.files_dir / CAPTIONS_FILE).is_file()


def test_captions_are_fetched_once(db, tmp_path):
    stage, fetched = _source(db)
    stage.run(_ctx(tmp_path))
    stage.run(_ctx(tmp_path))

    assert [f for f in fetched if f[0] != "detected"] == [
        ("https://www.youtube.com/watch?v=abcdefghijk", "en")
    ]


def test_captions_are_fetched_in_the_language_sung(db, tmp_path):
    stage, fetched = _source(db, sung="es")
    ctx = _ctx(tmp_path)

    stage.run(ctx)

    assert fetched[-1][1] == "es"


def test_japanese_lyrics_fetch_japanese_captions_without_listening(db, tmp_path):
    db.set_lyrics(SONG, json.dumps(build_lyrics([(1.0, "夜に駆ける")])), 0.0)
    stage, fetched = _source(db)

    stage.run(_ctx(tmp_path))

    assert fetched == [("https://www.youtube.com/watch?v=abcdefghijk", "ja")]


def test_picked_captions_fall_back_to_the_automatic_ones(db, tmp_path):
    _store_lrclib(db)
    stage, _ = _source(db, auto="1\n00:00:01,000 --> 00:00:02,000\nHeard by YouTube\n")
    ctx = _ctx(tmp_path, {"source": "captions"})

    stage.run(ctx)

    assert ctx.artifacts["sheet"].lines == ["Heard by YouTube"]


def test_the_uploaders_captions_come_before_the_automatic_ones(db, tmp_path):
    stage, fetched = _source(db, captions=AGREEING_SRT, auto="unused")
    ctx = _ctx(tmp_path, {"source": "captions"})

    stage.run(ctx)

    assert ctx.artifacts["sheet"].lines == ["Ikutsu kanashimi", "Kimi no kokoro"]
    assert (fetched[-1][1]) == "en"


def test_automatic_captions_are_not_taken_unasked(db, tmp_path):
    stage, _ = _source(db, auto=AGREEING_SRT)
    ctx = _ctx(tmp_path)

    stage.run(ctx)

    assert ctx.artifacts["sheet"] is None


def test_lyrics_can_be_picked_to_be_heard_from_the_vocals(db, tmp_path):
    _store_lrclib(db)
    stage, fetched = _source(db, captions=AGREEING_SRT)
    ctx = _ctx(tmp_path, {"source": "transcribe"})

    stage.run(ctx)

    assert ctx.artifacts["sheet"] is None and fetched == []


def test_no_lyrics_anywhere_means_transcribing(db, tmp_path):
    stage, _ = _source(db)
    ctx = _ctx(tmp_path)

    stage.run(ctx)

    assert ctx.artifacts["sheet"] is None


# --- Saving ---

LINE_OBJECTS = [
    {
        "text": "Kimi no kokoro",
        "words": [
            {"word": "Kimi", "start": 16.0, "end": 16.4},
            {"word": "no", "start": 16.4, "end": 16.6},
        ],
        "start": 16.0,
        "end": 16.6,
    },
    {"text": "never placed", "words": [], "start": None, "end": None},
    {
        "text": "Ikutsu kanashimi",
        "words": [{"word": "Ikutsu", "start": 12.04, "end": 12.5}],
        "start": 12.04,
        "end": 12.5,
    },
]


def test_timed_lines_are_stored_in_order_with_their_words():
    stored = json.loads(lyrics_json(LINE_OBJECTS, "lrclib", "lrclib+joint", "en", [[12.0, "x"]]))

    assert [line["text"] for line in stored["lines"]] == ["Ikutsu kanashimi", "Kimi no kokoro"]
    assert stored["lines"][0] == {
        "t": 12.04,
        "text": "Ikutsu kanashimi",
        "end": 12.5,
        "words": [[12.04, 12.5, "Ikutsu"]],
    }
    assert stored["source"] == {"origin": "lrclib", "method": "lrclib+joint", "language": "en"}
    assert stored["lrclib"] == [[12.0, "x"]]


def test_nothing_timed_stores_nothing():
    assert lyrics_json([LINE_OBJECTS[1]], "lrclib", "lrclib+joint", "en", []) is None


def test_saved_lyrics_play_in_video_time_and_show_by_default(db, tmp_path):
    _store_lrclib(db, offset=2.0)
    ctx = _ctx(tmp_path)
    ctx.artifacts.update(
        sheet=sheet_from_lines(["Kimi no kokoro"], "lrclib"),
        line_objects=LINE_OBJECTS,
        lyric_method="lrclib+joint",
        language="en",
        vocals_wav="vocals.wav",
    )

    SaveLyricsStage(db, _Workers()).run(ctx)

    row = db.get_lyrics(SONG)
    assert row["offset"] == 0.0 and row["mode"] == "on"
    # The LRCLIB lyrics survive, to be lined up again.
    assert lrclib_lines(row) == [list(line) for line in LRCLIB]
    assert ctx.artifacts["lyrics_saved"]


def _notes(vocals):
    return {"notes": [[0.0, 1.0, 60.0], [1.3, 0.5, 64.0]], "free": []}


def test_timed_lyrics_up_for_little_of_the_singing_are_not_kept(db, tmp_path):
    _store_lrclib(db)
    before = db.get_lyrics(SONG)
    ctx = _ctx(tmp_path)
    ctx.artifacts.update(
        sheet=None, line_objects=LINE_OBJECTS, lyric_method="transcribe", vocals_wav="v.wav"
    )
    sung_throughout = {"notes": [[10.0, 60.0, 60]], "free": []}

    with pytest.raises(LyricsMismatch):
        SaveLyricsStage(db, _Workers(stem={"notes": sung_throughout})).run(ctx)

    assert db.get_lyrics(SONG) == before


def test_the_chart_is_made_from_the_separated_vocals(db, tmp_path):
    workers = _Workers(stem={"notes": _notes})
    ctx = _ctx(tmp_path)
    ctx.artifacts["vocals_wav"] = ctx.tmp_dir / "vocals.wav"

    NoteChartStage(db, workers).run(ctx)

    assert workers.stem.calls[0][1]["vocals"] == str(ctx.tmp_dir / "vocals.wav")
    row = db.get_chart(SONG)
    assert row["status"] == "found"
    assert [n.pitch for n in chart.from_json(row["chart"])] == [60, 64]


def test_the_chart_is_shifted_by_an_offset_left_on_the_lyrics(db, tmp_path):
    _store_lrclib(db, offset=2.0)
    ctx = _ctx(tmp_path)
    ctx.artifacts["vocals_wav"] = ctx.tmp_dir / "vocals.wav"

    NoteChartStage(db, _Workers(stem={"notes": _notes})).run(ctx)

    notes = chart.from_json(db.get_chart(SONG)["chart"])
    assert notes[0].start == pytest.approx(-2.0)


def test_the_chart_leaves_out_free_sections_and_backing_vocals(db, tmp_path):
    sung = {
        "notes": [[0.0, 1.0, 60.0], [1.3, 0.5, 64.0], [3.0, 1.0, 62.0], [6.0, 1.0, 65.0]],
        "free": [[5.5, 20.0]],
    }
    words = [[0.0, 1.0, "Mama"], [1.2, 1.9, "ooh"], [3.0, 4.0, "mia"]]
    lyrics = {"lines": [{"t": 0.0, "text": "Mama (ooh) mia", "words": words}]}
    db.set_lyrics(SONG, json.dumps(lyrics), 0.0)
    ctx = _ctx(tmp_path)
    ctx.artifacts["vocals_wav"] = ctx.tmp_dir / "vocals.wav"

    NoteChartStage(db, _Workers(stem={"notes": sung})).run(ctx)

    stored = json.loads(db.get_chart(SONG)["chart"])
    assert [pitch for _, _, pitch in stored["notes"]] == [60.0, 62.0]
    assert stored["free"] == [[5.5, 20.0]]


def _chart_with_lead(db, tmp_path, separate):
    """The chart of a song whose choir holds a note under the lead."""
    sung = {
        "vocals.wav": {"notes": [[0.0, 1.0, 60.0], [1.0, 3.0, 55.0]], "free": []},
        "lead.wav": {"notes": [[0.0, 2.0, 60.0]], "free": []},
    }
    lyrics = {
        "lines": [{"t": 0.0, "text": "at all", "words": [[0.0, 1.0, "at"], [1.0, 4.0, "all"]]}]
    }
    db.set_lyrics(SONG, json.dumps(lyrics), 0.0)
    ctx = _ctx(tmp_path)
    ctx.artifacts["vocals_wav"] = ctx.tmp_dir / "vocals.wav"
    (ctx.tmp_dir / "song.wav").touch()
    workers = _Workers(stem={"notes": lambda vocals: sung[Path(vocals).name], "separate": separate})

    NoteChartStage(db, workers).run(ctx)

    return workers, [(n.start, n.pitch) for n in chart.from_json(db.get_chart(SONG)["chart"])]


def test_the_chart_is_the_leads_alone_where_a_choir_sings_along(db, tmp_path):
    workers, notes = _chart_with_lead(db, tmp_path, {"vocals": "lead.wav", "rest": "rest.wav"})

    assert notes == [(0.0, 60.0)]
    separated = dict(workers.stem.calls)["separate"]
    assert separated["model"] == LEAD_MODEL
    assert Path(separated["wav"]).name == "song.wav"


def test_a_lead_taken_for_backing_is_found_in_lyrics_someone_moved(db, tmp_path):
    def separate(**_):
        return {"vocals": "late.wav", "rest": "rest.wav"}

    # The words are at 0-4 s, moved to where they are sung: 10-14 s.
    lyrics = {"lines": [{"t": 0.0, "text": "at all", "words": [[0, 1, "at"], [1, 4, "all"]]}]}
    db.set_lyrics(SONG, json.dumps(lyrics), 10.0)
    sung = {
        "vocals.wav": {"notes": [[10.0, 1.0, 60.0], [11.0, 3.0, 55.0]], "free": []},
        "late.wav": {"notes": [[10.0, 1.0, 60.0]], "free": []},
    }
    ctx = _ctx(tmp_path)
    ctx.artifacts["vocals_wav"] = ctx.tmp_dir / "vocals.wav"
    (ctx.tmp_dir / "song.wav").touch()
    workers = _Workers(stem={"notes": lambda vocals: sung[Path(vocals).name], "separate": separate})

    NoteChartStage(db, workers).run(ctx)

    notes = chart.from_json(db.get_chart(SONG)["chart"])
    assert [(n.start, n.pitch) for n in notes] == [(0.0, 60.0), (1.0, 55.0)]


def test_the_chart_is_everyones_when_the_lead_cannot_be_separated(db, tmp_path):
    def separate(**_):
        raise WorkerError("no")

    _, notes = _chart_with_lead(db, tmp_path, separate)

    assert notes == [(0.0, 60.0), (1.0, 55.0)]


def _sung_lines():
    # "b" is timed from where "a" ended, across the pause _notes leaves at 1.0-1.3 s.
    return [
        {
            "text": "a b",
            "start": 0.0,
            "end": 1.6,
            "words": [
                {"word": "a", "start": 0.0, "end": 0.5},
                {"word": "b", "start": 0.5, "end": 1.6},
            ],
        }
    ]


def test_the_lyrics_are_fitted_to_the_notes_the_chart_is_made_from(db, tmp_path):
    workers = _Workers(stem={"notes": _notes})
    ctx = _ctx(tmp_path)
    ctx.artifacts.update(vocals_wav=ctx.tmp_dir / "vocals.wav", line_objects=_sung_lines())

    FitToSingingStage(workers).run(ctx)
    NoteChartStage(db, workers).run(ctx)

    words = ctx.artifacts["line_objects"][0]["words"]
    assert [(w["start"], w["end"]) for w in words] == [
        (0.0, pytest.approx(1.0)),
        (pytest.approx(1.3), pytest.approx(1.8)),
    ]
    # The vocals are pitch-tracked once, for both.
    assert [op for op, _ in workers.stem.calls] == ["notes"]
    assert db.get_chart(SONG)["status"] == "found"


def test_a_line_timed_in_a_silence_goes_to_the_singing_beside_it(tmp_path, monkeypatch):
    sung = np.zeros(pitch.BACKING_SAMPLERATE * 20, np.float32)
    sung[: pitch.BACKING_SAMPLERATE * 2] = 0.5
    monkeypatch.setattr(results, "decode_audio", lambda path: sung)
    words = _words(("hello", 10.0, 10.5), ("world", 10.5, 11.0))
    line = {"line_id": 0, "text": "hello world", "start": 10.0, "end": 11.0, "words": words}
    ctx = _ctx(tmp_path)
    ctx.artifacts.update(vocals_wav=ctx.tmp_dir / "vocals.wav", line_objects=[line])

    FitToSingingStage(_Workers(stem={"notes": _notes})).run(ctx)

    assert ctx.artifacts["line_objects"][0]["start"] < 2.0


def test_the_lyrics_keep_their_timings_when_the_pitch_fails(tmp_path):
    def fail(vocals):
        raise WorkerError("no pitch")

    ctx = _ctx(tmp_path)
    ctx.artifacts.update(vocals_wav=ctx.tmp_dir / "vocals.wav", line_objects=_sung_lines())

    FitToSingingStage(_Workers(stem={"notes": fail})).run(ctx)

    assert ctx.artifacts["line_objects"] == _sung_lines()


def test_a_cancelled_worker_job_cancels_the_run():
    class Cancelling:
        def call(self, op, on_started=None, **params):
            raise WorkerCancelled()

    with pytest.raises(PipelineCancelled):
        model_call(CancelToken(), Phase.CHART, Cancelling(), "notes")


def test_captions_that_could_not_be_fetched_are_asked_for_again(db, tmp_path):
    stage, _ = _source(db)

    def refused(*args):
        raise CaptionsUnavailable("HTTP 429")

    stage._fetch_captions = stage._fetch_auto_captions = refused
    ctx = _ctx(tmp_path, {"source": "captions"})
    stage.run(ctx)

    assert ctx.artifacts["sheet"] is None
    assert not (ctx.files_dir / NO_CAPTIONS_FILE).exists()


def test_captions_with_no_words_give_way_to_lrclib(db, tmp_path):
    _store_lrclib(db)
    stage, _ = _source(db, captions="1\n00:00:01,000 --> 00:00:02,000\n123\n")
    ctx = _ctx(tmp_path)

    stage.run(ctx)

    assert ctx.artifacts["sheet"].origin == "lrclib"


# --- The timing stage ---


def _words(*timed):
    return [{"word": w, "start": s, "end": e} for w, s, e in timed]


def _silent_wav(path, seconds=1.0):
    with wave.Wave_write(str(path)) as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "NONE"))
        wav.writeframes(b"\0\0" * int(8000 * seconds))
    return path


def _align(tmp_path, workers, sheet, seconds=1.0, choice=None, **config):
    ctx = _ctx(tmp_path, choice)
    ctx.artifacts.update(sheet=sheet, vocals_wav=_silent_wav(tmp_path / "vocals.wav", seconds))
    LyricAlignStage(workers, PipelineConfig(**config), run=lambda f: f()).run(ctx)
    return ctx


HELLO = _words(("hello", 1.0, 1.5), ("world", 1.5, 2.0))


def test_lyrics_are_timed_from_the_vocals(tmp_path):
    workers = _Workers(whisper={"language": "en", "align": HELLO, "transcribe": HELLO})

    ctx = _align(tmp_path, workers, sheet_from_lines(["Hello world"], "lrclib"))

    (line,) = ctx.artifacts["line_objects"]
    assert (line["text"], line["start"], line["end"]) == ("Hello world", 1.0, 2.0)
    assert ctx.artifacts["lyric_method"] == "lrclib+joint"


def test_a_line_timed_after_the_video_ends_is_left_out(tmp_path):
    texts = ["Hello world", "One two", "Three four", "Good night"]
    sung = _words(("hello", 1.0, 1.5), ("world", 1.5, 2.0), ("one", 2.0, 2.5), ("two", 2.5, 3.0))
    sung += _words(("three", 3.0, 3.5), ("four", 3.5, 4.0), ("good", 6.0, 6.5), ("night", 6.5, 7.0))
    workers = _Workers(whisper={"language": "en", "align": sung, "transcribe": sung})

    ctx = _align(tmp_path, workers, sheet_from_lines(texts, "lrclib"), seconds=5.0)

    shown = [obj["text"] for obj in ctx.artifacts["line_objects"] if obj["words"]]
    assert shown == texts[:3]


def test_with_no_lyrics_what_is_sung_is_written_down(tmp_path):
    lines = [{"text": "hello world", "start": 1.0, "end": 2.0, "words": HELLO}]
    workers = _Workers(whisper={"language": "en", "transcribe_lines": lines})

    ctx = _align(tmp_path, workers, None)

    assert ctx.artifacts["line_objects"] == lines
    assert ctx.artifacts["lyric_method"] == "transcribe"


def test_japanese_lyrics_are_timed_without_asking_the_language(tmp_path):
    sung = _words(("夜に", 1.0, 1.5), ("駆ける", 1.5, 2.0))
    workers = _Workers(whisper={"align": sung, "transcribe": sung})

    ctx = _align(tmp_path, workers, sheet_from_lines(["夜に駆ける"], "lrclib"))

    assert [op for op, _ in workers.whisper.calls] == ["align", "transcribe"]
    assert ctx.artifacts["line_objects"][0]["start"] == 1.0


def test_the_lyrics_tell_the_language_before_the_voice_does(tmp_path):
    italian = ["che non il sole", "con te che non sei", "per mari che non so", "io lo so"] * 3
    stage = LyricAlignStage(_Workers(whisper={"align": HELLO, "transcribe": HELLO}), None)
    stage._joint = lambda ctx, sheet, vocals, language: []
    ctx = _ctx(tmp_path)
    ctx.artifacts.update(sheet=sheet_from_lines(italian, "lrclib"), vocals_wav="v.wav")

    stage.run(ctx)

    assert ctx.artifacts["language"] == "it"


# Sung throughout the first 12 seconds and the last 2, as [start, length, pitch].
SUNG = {"notes": [[1.0, 12.0, 60.0], [30.0, 2.0, 60.0]], "free": []}
GARBLED = _words(('!"""""', 0.0, 29.9), ("again", 30.0, 31.0))
HEARD = _words(("hello", 1.0, 6.0), ("world", 6.0, 13.0), ("again", 30.0, 31.0))


# What of HEARD is in the passage GARBLED leaves out, by that passage's own clock.
PASSAGE = _words(("hello", 0.0, 5.0), ("world", 5.0, 12.0))


@pytest.fixture
def cuts(monkeypatch):
    """The stretches cut out of the vocals, as (start, end)."""
    made = []
    monkeypatch.setattr(
        lyric_align, "_cut", lambda ctx, phase, audio, piece, start, end: made.append((start, end))
    )
    return made


def _heard_as(tmp_path, *transcriptions):
    """The words the matcher was given, and how often the vocals were listened to."""
    answers = iter(transcriptions)
    workers = _Workers(
        stem={"notes": SUNG}, whisper={"transcribe": lambda audio, language: next(answers)}
    )
    ctx = _ctx(tmp_path)
    ctx.artifacts["vocals_wav"] = tmp_path / "vocals.wav"
    words = LyricAlignStage(workers, PipelineConfig())._transcribe(ctx, Path("v.wav"), "en")
    return words, len(workers.whisper.calls)


def test_a_passage_that_went_unheard_is_listened_to_on_its_own(tmp_path, cuts):
    assert _heard_as(tmp_path, GARBLED, PASSAGE) == (HEARD, 2)
    assert cuts == [(1.0, 13.0)]


def test_singing_without_words_is_not_listened_to_forever(tmp_path, cuts, caplog):
    assert _heard_as(tmp_path, GARBLED, _words(("...", 0.0, 12.0))) == (GARBLED, 2)
    assert "no words heard from 0:01 to 0:13" in caplog.text


def test_a_crash_while_listening_again_keeps_what_was_heard(tmp_path, cuts):
    def crash(audio, language):
        if len(workers.whisper.calls) == 1:
            return GARBLED
        raise WorkerDied("exited (code -6)")

    workers = _Workers(stem={"notes": SUNG}, whisper={"transcribe": crash})
    ctx = _ctx(tmp_path)
    ctx.artifacts["vocals_wav"] = tmp_path / "vocals.wav"

    words = LyricAlignStage(workers, PipelineConfig())._transcribe(ctx, Path("v.wav"), "en")

    assert words == GARBLED


def test_a_word_whisper_gives_no_time_does_not_shift_those_after_it(tmp_path):
    align = _words(("Hello", 1.0, 1.5), ("-", 1.5, 1.6), ("world", 2.0, 2.5))
    stage = LyricAlignStage(_Workers(whisper={"align": align}), PipelineConfig())

    words = stage._align(_ctx(tmp_path), Path("v.wav"), ["x"], ["Hello - big world"], "en")

    assert [(w["word"], w["start"]) for w in words] == [
        ("Hello", 1.0),
        ("big", 1.5),
        ("world", 2.0),
    ]


def test_a_job_whose_worker_crashed_is_tried_again():
    def crash_once():
        if len(worker.calls) == 1:
            raise WorkerDied("exited (code -6)")
        return HELLO

    worker = _Worker({"transcribe": crash_once})

    assert model_call(CancelToken(), Phase.TRANSCRIBE, worker, "transcribe") == HELLO
    assert worker.on_card


def test_a_job_the_graphics_card_keeps_crashing_is_left_to_the_processor():
    def crash_on_card():
        if worker.on_card:
            raise WorkerDied("exited (code -6)")
        return HELLO

    worker = _Worker({"transcribe": crash_on_card})

    assert model_call(CancelToken(), Phase.TRANSCRIBE, worker, "transcribe") == HELLO


def test_a_job_that_keeps_crashing_fails():
    def crash():
        raise WorkerDied("exited (code -6)")

    with pytest.raises(WorkerDied):
        model_call(CancelToken(), Phase.TRANSCRIBE, _Worker({"transcribe": crash}), "transcribe")


def test_a_job_that_failed_is_tried_once_more_by_a_new_worker():
    results = iter([WorkerError("the card gave up"), []])

    def fail_once():
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return result

    worker = _Worker({"notes": fail_once})

    assert model_call(CancelToken(), Phase.CHART, worker, "notes") == []
    assert worker.stopped == 1


def test_a_job_that_keeps_failing_fails():
    def fail():
        raise WorkerError("bad audio")

    worker = _Worker({"notes": fail})

    with pytest.raises(WorkerError):
        model_call(CancelToken(), Phase.CHART, worker, "notes")
    assert len(worker.calls) == 2


def _broken(**params):
    raise WorkerError("broken")


@pytest.mark.parametrize("broken", ["align", "transcribe"])
def test_lyrics_are_timed_by_one_pass_when_the_other_fails(tmp_path, broken):
    heard = _words(("hello", 0.1, 0.3), ("world", 0.4, 0.6))
    whisper = {"language": "en", "align": heard, "transcribe": heard} | {broken: _broken}
    sheet = sheet_from_lines(["hello world"], "lrclib")

    ctx = _align(tmp_path, _Workers(whisper=whisper), sheet, dereverb_yield_wpm=40)

    assert [w["start"] for w in ctx.artifacts["line_objects"][0]["words"]] == [0.1, 0.4]


def test_lyrics_no_pass_can_time_fail(tmp_path):
    whisper = {"language": "en", "align": _broken, "transcribe": _broken}

    with pytest.raises(WorkerError):
        _align(tmp_path, _Workers(whisper=whisper), sheet_from_lines(["hello"], "lrclib"))


def test_lyrics_mostly_not_found_in_the_vocals_fail(tmp_path):
    """Romaji, say, whose few placed lines would come up at the wrong times."""
    sheet = sheet_from_lines(["riyuu sae mo", "kooritsuita omoide", "ano kisetsu to"], "lrclib")
    sheet.cues = {0: (0.0, 0.3), 1: (0.3, 0.6), 2: (0.6, 0.9)}
    heard = _words(("理由", 0.1, 0.3), ("さえも", 0.4, 0.6))
    workers = _Workers(whisper={"language": "ja", "align": [], "transcribe": heard})

    with pytest.raises(LyricsMismatch):
        _align(tmp_path, workers, sheet)


HARBOUR = "the harbour lamps are burning low tonight and every boat is rocking in its sleep"
KITCHEN = "coffee on the counter bread upon the shelf and the radio is singing to itself"


def _another_songs(choice, tmp_path, origin="lrclib"):
    """Time another song's lyrics, which the aligner spreads over the singing."""
    text = f"{HARBOUR} i wrote your name in chalk along the pier"
    heard = _words(*((w, i * 0.5, i * 0.5 + 0.4) for i, w in enumerate(text.split())))
    placed = _words(*((w, i * 0.5, i * 0.5 + 0.4) for i, w in enumerate(KITCHEN.split())))
    workers = _Workers(whisper={"language": "en", "align": placed, "transcribe": heard})
    return _align(tmp_path, workers, sheet_from_lines([KITCHEN], origin), 12.0, choice)


@pytest.mark.parametrize(
    "choice, origin",
    [
        (None, "lrclib"),
        (None, "captions"),
        ({"lrclib_id": 7}, "lrclib"),
        ({"genius": 9, "auto": True}, "genius"),
        ({"genius": 9}, "lrclib"),  # Genius could not be reached
    ],
)
def test_another_songs_lyrics_fail_though_they_fit_the_singing(tmp_path, choice, origin):
    with pytest.raises(WrongLyrics):
        _another_songs(choice, tmp_path, origin)


@pytest.mark.parametrize(
    "choice, origin",
    [({"source": "lrclib"}, "lrclib"), ({"genius": 9}, "genius")],
)
def test_lyrics_someone_picked_are_taken_at_their_word(tmp_path, choice, origin):
    ctx = _another_songs(choice, tmp_path, origin)

    assert ctx.artifacts["line_objects"][0]["words"]


def test_captions_are_shown_line_by_line_when_timing_them_failed(db, tmp_path):
    ctx = _ctx(tmp_path)
    ctx.artifacts["sheet"] = sheet = sheet_from_lines(["hello", "world"], "captions")
    sheet.cues = {1: (4.0, 5.0), 0: (2.0, 3.0)}

    show_untimed_lyrics(db, ctx)

    row = db.get_lyrics(SONG)
    lines = json.loads(row["lyrics"])["lines"]
    assert [(line["t"], line["text"]) for line in lines] == [(2.0, "hello"), (4.0, "world")]
    assert row["mode"] == "on"


def test_lrclib_lyrics_are_shown_where_they_are_when_timing_them_failed(db, tmp_path):
    _store_lrclib(db)
    before = db.get_lyrics(SONG)

    show_untimed_lyrics(db, _ctx(tmp_path))

    assert db.get_lyrics(SONG) == before | {"mode": "on"}


def test_captions_that_cannot_be_read_give_way_to_lrclib(db, tmp_path):
    _store_lrclib(db)
    ctx = _ctx(tmp_path)
    (ctx.files_dir / "captions.srt").write_bytes(b"\xff\xfe\x00garbage")
    stage, _ = _source(db)

    stage.run(ctx)

    assert ctx.artifacts["sheet"].origin == "lrclib"


def test_vocals_washed_in_reverb_are_dereverbed_and_heard_again(tmp_path):
    dry = _silent_wav(tmp_path / "dry.wav")
    workers = _Workers(
        stem={"separate": {"vocals": str(dry)}},
        whisper={
            "language": "en",
            "align": HELLO,
            "transcribe": lambda audio, language: HELLO if audio == str(dry) else [],
        },
    )

    _align(tmp_path, workers, sheet_from_lines(["Hello world"], "lrclib"))

    assert [p["audio"] for op, p in workers.whisper.calls if op == "align"][-1] == str(dry)


def test_a_long_solo_is_not_taken_for_reverb(tmp_path):
    """It held few words a minute, and de-reverbed its clear vocals were heard worse."""
    heard = [{"word": "la", "start": float(t), "end": t + 0.5} for t in range(20)]
    notes = {"notes": [[t, 0.9, 60] for t in range(20)], "free": []}
    workers = _Workers(
        stem={"notes": notes}, whisper={"language": "en", "align": heard, "transcribe": heard}
    )

    _align(tmp_path, workers, sheet_from_lines(["la " * 20], "lrclib"), seconds=180)

    assert "separate" not in [op for op, _ in workers.stem.calls]


def test_dereverbing_that_fails_keeps_the_first_pass(tmp_path):
    def broken(**params):
        raise RuntimeError("out of memory")

    workers = _Workers(
        stem={"separate": broken}, whisper={"language": "en", "align": HELLO, "transcribe": []}
    )

    ctx = _align(tmp_path, workers, sheet_from_lines(["Hello world"], "lrclib"))

    assert ctx.artifacts["line_objects"][0]["text"] == "Hello world"


@pytest.mark.parametrize("step", ["analyze_pass1", "apply_srt_prior"])
def test_a_refinement_that_fails_keeps_the_lyrics_timed(tmp_path, monkeypatch, step):
    def broken(*args, **kwargs):
        raise ValueError("bug")

    monkeypatch.setattr(lyric_align, step, broken)
    sheet = sheet_from_lines(["Hello world"], "lrclib")
    sheet.cues = {0: (1.0, 2.0)}
    workers = _Workers(whisper={"language": "en", "align": HELLO, "transcribe": HELLO})

    ctx = _align(tmp_path, workers, sheet)

    assert ctx.artifacts["line_objects"][0]["start"] == 1.0


def test_a_doubtful_stretch_is_realigned_in_the_songs_time(tmp_path, monkeypatch):
    monkeypatch.setattr(lyric_align, "run_ffmpeg", lambda *args: None)
    replayed = []
    monkeypatch.setattr(
        lyric_align, "replay_span", lambda span, words, *args, **kw: replayed.extend(words)
    )
    workers = _Workers(whisper={"align": HELLO})
    stage = LyricAlignStage(workers, PipelineConfig(), run=lambda f: f())
    sheet = sheet_from_lines(["Hello world"], "lrclib")
    span = {"lid_lo": 0, "lid_hi": 0, "t0": 30.0, "t1": 35.0}

    stage._realign_span(_ctx(tmp_path), sheet, tmp_path / "v.wav", "en", span, [])

    assert [w["start"] for w in replayed] == [31.0, 31.5]


# --- Separating ---


@pytest.fixture
def ffmpeg(monkeypatch):
    """ffmpeg faked: each run writes its output file."""
    ran = []

    def run(args, cancel, phase):
        cancel.check()
        ran.append(phase)
        Path(args[-1]).write_text("audio")

    monkeypatch.setattr(audio, "run_ffmpeg", run)
    return ran


def _stems(vocals_db):
    return {"separate": {"vocals": "/tmp/v.wav", "rest": "/tmp/r.wav", "vocals_db": vocals_db}}


def test_separated_stems_are_kept_and_used_next_time(tmp_path, ffmpeg):
    workers = _Workers(stem=_stems(-4.0))
    stage = audio.SeparateStage(workers.stem, PipelineConfig())

    for _ in range(2):
        ctx = _ctx(tmp_path)
        stage.run(ctx)
        assert ctx.artifacts["has_vocals"] and ctx.artifacts["vocals_wav"]
        stage.keep(ctx)

    assert loose_stems(ctx.files_dir)
    assert len(workers.stem.calls) == 1


def test_vocals_that_came_out_silent_are_separated_again(tmp_path, ffmpeg):
    results = iter([_stems(float("nan"))["separate"], _stems(-4.0)["separate"]])
    worker = _Worker({"separate": lambda **params: next(results)})
    ctx = _ctx(tmp_path)

    SeparateStage(worker, ctx.config).run(ctx)

    assert ctx.artifacts["has_vocals"] and len(worker.calls) == 2


def test_separating_that_keeps_failing_is_left_to_the_processor(tmp_path, ffmpeg):
    def fail_on_card(**params):
        if worker.on_card:
            raise WorkerError("the card gave up")
        return _stems(-4.0)["separate"]

    worker = _Worker({"separate": fail_on_card})
    ctx = _ctx(tmp_path)

    SeparateStage(worker, ctx.config).run(ctx)

    assert ctx.artifacts["has_vocals"]


def test_kept_vocals_that_cannot_be_read_are_separated_again(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path)
    for name in ("vocals.m4a", "karaoke.m4a"):
        (ctx.files_dir / name).write_bytes(b"broken")

    def run(args, cancel, phase):
        if str(ctx.files_dir) in args[1]:
            raise RuntimeError("invalid data")

    monkeypatch.setattr(audio, "run_ffmpeg", run)
    worker = _Worker(_stems(-4.0))

    SeparateStage(worker, ctx.config).run(ctx)

    assert ctx.artifacts["has_vocals"] and "rest_wav" in ctx.artifacts


def test_notes_tracked_in_the_background_are_used_for_lyrics_and_chart(tmp_path):
    workers = _Workers(stem={"notes": {"notes": [[1.0, 0.5, 60.0]], "free": []}})
    ctx = _ctx(tmp_path)
    ctx.artifacts["vocals_wav"] = Path("v.wav")
    start_notes(workers, ctx)

    for _ in range(2):
        assert [n.pitch for n in sung_notes(workers, ctx)] == [60.0]
    assert len(workers.stem.calls) == 1


def test_cancelling_stops_every_activity_open():
    cancel = CancelToken()
    shown, beside = MagicMock(), MagicMock()

    with pytest.raises(PipelineCancelled):
        with cancel.activity(Phase.LYRICS, shown), cancel.activity(None, beside):
            assert cancel.phase == Phase.LYRICS
            cancel.cancel()

    shown.cancel.assert_called_once()
    beside.cancel.assert_called_once()


def test_background_work_raises_where_its_result_is_taken():
    job = Background(lambda: 1 / 0)
    job.wait()

    with pytest.raises(ZeroDivisionError):
        job.result()


def test_a_track_with_no_vocals_keeps_no_stems(tmp_path, ffmpeg):
    ctx = _ctx(tmp_path)
    audio.SeparateStage(_Workers(stem=_stems(-77.0)).stem, PipelineConfig()).run(ctx)

    assert ctx.artifacts["has_vocals"] is False
    assert loose_stems(ctx.files_dir) is None


def test_ffmpeg_failing_says_why(monkeypatch):
    process = MagicMock(returncode=1)
    process.communicate.return_value = (None, b"no such file")
    monkeypatch.setattr(audio.subprocess, "Popen", lambda *a, **k: process)

    with pytest.raises(RuntimeError, match="no such file"):
        audio.run_ffmpeg(["-i", "x"], CancelToken(), Phase.EXTRACT)


def test_cancelling_kills_ffmpeg(monkeypatch):
    cancel = CancelToken()
    process = MagicMock(returncode=-9)

    def communicate(timeout):
        cancel.cancel()
        return None, b""

    process.communicate.side_effect = communicate
    monkeypatch.setattr(audio.subprocess, "Popen", lambda *a, **k: process)

    with pytest.raises(PipelineCancelled):
        audio.run_ffmpeg(["-i", "x"], cancel, Phase.EXTRACT)
    process.kill.assert_called_once()


def test_a_duets_singers_reach_the_lyrics_and_the_chart(db, tmp_path):
    lyrics = build_lyrics([(0.0, "Hello"), (1.3, "world")])
    for line, singer in zip(lyrics["lines"], (1, 2)):
        line["parts"] = [[0, singer]]
    lyrics["singers"] = ["Sandy", "Danny"]
    db.set_lyrics(SONG, json.dumps(lyrics), 0.0)
    words = [
        {"word": "Hello", "start": 0.0, "end": 1.0},
        {"word": "world", "start": 1.3, "end": 1.8},
    ]
    workers = _Workers(
        stem={"notes": {"notes": [[0.0, 1.0, 64.0], [1.3, 0.5, 52.0]], "free": []}},
        whisper={"language": "en", "align": words, "transcribe": words},
    )
    source, _ = _source(db)
    ctx = _ctx(tmp_path, {"source": "lrclib"})
    source.run(ctx)

    ctx = _align(tmp_path, workers, ctx.artifacts["sheet"], seconds=2.0)
    for stage in (
        FitToSingingStage(workers),
        SaveLyricsStage(db, workers),
        NoteChartStage(db, workers),
    ):
        stage.run(ctx)

    # The lower voice is the first singer, whichever the lyrics named first.
    row = db.get_lyrics(SONG)
    assert [line["parts"] for line in json.loads(row["lyrics"])["lines"]] == [[[0, 2]], [[0, 1]]]
    assert [n.singer for n in chart.from_json(db.get_chart(SONG)["chart"])] == [2, 1]
    assert json.loads(row["lyrics"])["singers"] == ["Danny", "Sandy"]
    # The published lyrics keep their own numbering, for timing the song again.
    assert [line[2] for line in lrclib_lines(row)] == [[[0, 1]], [[0, 2]]]
    assert lrclib_singers(row) == ["Sandy", "Danny"]


@pytest.mark.parametrize("choice", [None, {"source": "lrclib"}])
def test_a_duet_made_before_its_singers_were_told_apart_gets_them_when_redone(db, tmp_path, choice):
    timed = [
        {"text": t, "start": s, "end": s + 1, "words": [{"word": t, "start": s, "end": s + 1}]}
        for s, t in LRCLIB
    ]
    rows = [list(row) for row in LRCLIB]
    db.set_lyrics(SONG, lyrics_json(timed, "lrclib", "lrclib+joint", "en", rows), 0.0)
    named = build_lyrics([(t - 2.0, text) for t, text in LRCLIB])
    for line in named["lines"]:
        line["parts"] = [[0, 3]]
    named["singers"] = ["Danny", "Sandy"]
    row = {"lyrics": json.dumps(named), "offset": 2.0}
    asked = []
    source, _ = _source(db, name_singers=lambda song, lines: asked.append(song) or row)
    ctx = _ctx(tmp_path, choice)

    source.run(ctx)

    sheet = ctx.artifacts["sheet"]
    assert asked == [SONG] and sheet.singers == ["Danny", "Sandy"]
    assert sheet.parts and lrclib_singers(ctx.artifacts["published"]) == ["Danny", "Sandy"]
    # Cancelled now, the song keeps what it had.
    assert not lrclib_singers(db.get_lyrics(SONG))


def test_lyrics_just_looked_up_are_not_looked_up_again(db, tmp_path):
    _store_lrclib(db)
    source, _ = _source(db, name_singers=lambda song, lines: pytest.fail("looked up again"))

    source.run(_ctx(tmp_path, {"source": "lrclib"}))


@pytest.mark.parametrize(
    "text, before, after",
    [("夜に", "romaji", "romaji"), ("夜に", "off", "on"), ("Hello", "romaji", "on")],
)
def test_lyrics_made_again_stay_as_the_room_reads_them(db, tmp_path, text, before, after):
    db.set_lyrics_display(SONG, before, 0.0)
    ctx = _ctx(tmp_path)
    ctx.artifacts["line_objects"] = [
        {"text": text, "start": 0.0, "end": 1.0, "words": [{"word": text, "start": 0, "end": 1}]}
    ]
    ctx.artifacts["lyric_method"] = "transcribe"
    ctx.artifacts["vocals_wav"] = tmp_path / "vocals.wav"
    workers = _Workers(stem={"notes": {"notes": [[0.0, 1.0, 64.0]], "free": []}})

    SaveLyricsStage(db, workers).run(ctx)

    assert db.get_lyrics(SONG)["mode"] == after
