"""Tests for ProcessingManager: making karaoke tracks a song at a time, in the background."""

import json
import logging
import time
from types import SimpleNamespace

import gevent
import pytest

from ganja.lib.events import EventSystem
from ganja.lib.karaoke_database import KaraokeDatabase
from ganja.lib.karaoke_file import KARAOKE_FILE, VOCALS_FILE
from ganja.lib.processing_manager import Part, ProcessingLog, ProcessingManager
from ganja.lib.processing_problem import Problem
from ganja.lib.song_server import ServerState, SongServer
from ganja.pipeline.context import PipelineCancelled
from ganja.pipeline.stages.results import LyricsMismatch, WrongLyrics
from ganja.pipeline.workers.protocol import WorkerDied

SONG = "/songs/Fukai Mori - Do As Infinity---abcdefghijk.mp4"
OTHER = "/songs/Yoru ni Kakeru - YOASOBI---bcdefghijkl.mp4"
KARAOKE = "/songs/Fukai Mori (Karaoke)---cdefghijklm.mp4"


# The notes sung, as the stem worker sends them: [start, length, pitch].
SUNG = [[1.0, 1.0, 60], [2.0, 8.0, 62]]


class _Stage:
    """A stage that records the songs it ran for and does what it is told."""

    def __init__(self, runs, name, effect=None):
        self.runs = runs
        self.name = name
        self.effect = effect

    def run(self, ctx):
        self.runs.append((self.name, str(ctx.song_path), ctx.lyrics_choice))
        if self.effect:
            self.effect(ctx)

    def keep(self, ctx):
        """Encode the stems, as the separate stage does in the background."""
        ctx.files_dir.mkdir(parents=True, exist_ok=True)
        (ctx.files_dir / VOCALS_FILE).write_text("vocals")
        (ctx.files_dir / KARAOKE_FILE).write_text("music")


class _Room:
    def __init__(
        self, tmp_path, has_vocals=True, fail=None, available=True, charts=True, words=True
    ):
        self.db = KaraokeDatabase(str(tmp_path / "ganja.db"))
        self.db.insert_songs(
            [{"file_path": p, "youtube_id": None, "format": "mp4"} for p in (SONG, OTHER, KARAOKE)]
        )
        self.events = EventSystem()
        self.processed = []
        self.replaced = []
        self.events.on("song_processed", self.processed.append)
        self.playing = None
        self.looking_up = False
        self.enabled = True
        self.charts = charts
        self.spawned = []
        self.files = tmp_path / "files"
        self.server_address = ""
        self.now = 0.0
        self.server = SongServer(
            address=lambda: self.server_address, key=lambda: "", clock=lambda: self.now
        )
        self.manager = ProcessingManager(
            db=self.db,
            events=self.events,
            workers=_Workers(),
            song_server=self.server,
            genius=lambda: None,
            get_now_playing=lambda: self.playing,
            get_duration=lambda path: 200,
            is_looking_up=lambda song: self.looking_up,
            replace_wrong_lyrics=self.replace_wrong,
            display_name=lambda path: path.rsplit("/", 1)[-1],
            notify=lambda: None,
            is_enabled=lambda song: self.enabled,
            make_charts=lambda: self.charts,
            available=lambda: available,
            files_dir=lambda song_id: str(self.files / str(song_id)),
            spawn=lambda f, *args: self.spawned.append((f, args)),
        )
        self.runs = []

        def separate(ctx):
            if fail == "separate":
                raise RuntimeError("out of memory")
            if fail == "cancel":
                raise PipelineCancelled()
            ctx.artifacts["has_vocals"] = has_vocals
            ctx.artifacts["vocals_wav"] = ctx.tmp_dir / "vocals.wav"

        def lyrics(ctx):
            if fail == "lyrics":
                raise ValueError("no words")
            if fail == "cancel_lyrics":
                raise PipelineCancelled()
            if words:
                _timed(self, str(ctx.song_path))

        self.manager._separate = _Stage(self.runs, "separate", separate)
        self.manager._lyric_stages = [_Stage(self.runs, "lyrics", lyrics)]

        def chart(ctx):
            if fail == "chart":
                raise RuntimeError("no pitch")
            self.db.set_chart(str(ctx.song_path), None, "missing")

        self.manager._chart = _Stage(self.runs, "chart", chart)

    def replace_wrong(self, song, heard):
        self.replaced.append((song, heard))
        self.db.set_lyrics(song, None)

    def work(self):
        """Run the background work spawned so far."""
        while self.spawned:
            f, args = self.spawned.pop(0)
            f(*args)


def _timed(room, song=SONG, start=1.0, end=9.0):
    """Give a song lyrics timed by word, up from start to end."""
    line = {"t": start, "text": "la", "end": end, "words": [[start, end, "la"]]}
    room.db.set_lyrics(song, json.dumps({"lines": [line]}))
    room.db.set_lyrics_display(song, "on", 0.0)


class _Workers:
    whisper = None

    def __init__(self):
        self.stem = self
        self.warmed = 0

    def warm(self):
        self.warmed += 1

    def call(self, op, on_started=None, **params):
        return {"notes": SUNG, "free": []}

    def stop(self):
        pass


@pytest.fixture
def room(tmp_path):
    return _Room(tmp_path)


def test_a_song_with_vocals_becomes_a_karaoke_track(room):
    assert room.manager.request(SONG)
    assert room.manager.status(SONG) == "queued"
    room.work()

    assert [r[0] for r in room.runs] == ["separate", "lyrics", "chart"]
    assert room.manager.status(SONG) == "ready"
    stems = room.manager.karaoke_track(SONG)
    assert stems.music[0][0].endswith(KARAOKE_FILE) and stems.vocals[0].endswith(VOCALS_FILE)
    assert room.processed == [SONG]
    assert room.manager.progress()["recent"][0]["status"] == "ready"


def test_lyrics_wait_for_their_lookup_but_separating_does_not(room):
    room.looking_up = True
    room.manager.request(SONG)
    f, args = room.spawned.pop(0)
    work = gevent.spawn(f, *args)
    gevent.sleep(0.05)

    assert [r[0] for r in room.runs] == ["separate"]
    assert room.manager.karaoke_track(SONG) is not None  # playable already

    room.looking_up = False
    work.join(timeout=5)
    assert [r[0] for r in room.runs] == ["separate", "lyrics", "chart"]


def test_a_song_being_looked_up_can_be_cancelled(room):
    room.looking_up = True
    room.manager.request(SONG)
    f, args = room.spawned.pop(0)
    work = gevent.spawn(f, *args)
    gevent.sleep(0.05)

    room.manager.cancel(SONG)
    work.join(timeout=5)

    assert work.ready() and [r[0] for r in room.runs] == ["separate"]


def test_recent_songs_say_when_they_were_done(room):
    before = time.time()
    room.manager.request(SONG)
    room.work()

    assert before <= room.manager.progress()["recent"][0]["finished"] <= time.time()


def test_a_song_being_processed_shows_how_far_it_is(room):
    during = []
    room.manager._lyric_stages[0].effect = lambda ctx: during.append(
        room.manager.progress()["active"]
    )
    room.manager.request(SONG)
    room.work()

    assert 0 <= during[0]["percent"] < 100 and during[0]["seconds_left"] > 0


def test_only_songs_processed_whole_teach_how_long_it_takes(tmp_path):
    room = _Room(tmp_path, fail="cancel_lyrics")
    room.manager.request(SONG)
    room.work()
    assert room.db.get_metadata("processing_step_rates") is None

    room.manager._lyric_stages[0].effect = lambda ctx: _timed(room)
    room.manager.reprocess(SONG)
    room.work()
    assert room.db.get_metadata("processing_step_rates")


def test_a_song_is_processed_once(room):
    room.manager.request(SONG)
    room.work()
    assert room.manager.request(SONG)  # still ours: its chart is made here
    room.work()

    assert len([r for r in room.runs if r[0] == "separate"]) == 1


def test_a_song_without_vocals_is_handed_back(tmp_path):
    room = _Room(tmp_path, has_vocals=False)

    room.manager.request(SONG)
    room.work()

    assert room.manager.status(SONG) == "instrumental"
    assert [r[0] for r in room.runs] == ["separate"]
    assert room.manager.karaoke_track(SONG) is None
    # The note charts take it from here, from its original recording.
    assert not room.manager.owns(SONG) and room.processed == [SONG]


def test_a_karaoke_title_is_not_separated(room):
    room.manager.request(KARAOKE)
    room.work()

    assert room.runs == [] and room.manager.status(KARAOKE) == "instrumental"


def test_lyrics_that_fail_leave_the_song_its_published_ones_and_a_chart(tmp_path):
    room = _Room(tmp_path, fail="lyrics")
    room.db.set_lyrics(SONG, '{"lines": [{"t": 1.0, "text": "la"}]}')  # as looked up

    room.manager.request(SONG)
    room.work()

    assert room.manager.status(SONG) == "ready" and room.db.get_lyrics(SONG)["mode"] == "on"
    assert [r[0] for r in room.runs] == ["separate", "lyrics", "chart"]
    assert room.manager.progress()["recent"][0]["lyrics"] == "failed"


def test_lyrics_that_do_not_match_are_no_error_in_the_log(caplog):
    def mismatch(ctx):
        raise LyricsMismatch("only 13 of 32 lines found in the vocals")

    ctx = SimpleNamespace(cancel=SimpleNamespace(check=lambda: None), artifacts={})
    stage = SimpleNamespace(run=mismatch)

    assert ProcessingManager._run_optional(ctx, [stage], "Lyrics") == "failed"
    assert [(r.levelname, r.exc_info) for r in caplog.records] == [("WARNING", None)]
    assert "only 13 of 32 lines" in caplog.text


def test_a_song_with_no_words_to_show_fails_and_says_why(tmp_path):
    """It must never count as done and then play with only its title on screen."""
    room = _Room(tmp_path, words=False)
    room.db.set_karaoke(SONG)
    told = []
    room.events.on("notification", lambda message, category: told.append((category, message)))

    room.manager.request(SONG)
    room.work()

    # What is heard is written down when the lyrics are no use, before giving up.
    assert [r[2] for r in room.runs if r[0] == "lyrics"] == [None, {"source": "transcribe"}]
    assert room.manager.status(SONG) == "failed" and room.manager.karaoke_track(SONG) is None
    why = Problem.NO_WORDS.explain()
    assert room.manager.explanation(SONG) == why
    recent = room.manager.progress()["recent"][0]
    assert (recent["status"], recent["error"]) == ("failed", why)
    assert [category for category, _ in told] == ["danger"] and why in told[0][1]


def _wrong_lyrics(ctx):
    ctx.artifacts.update(words_heard="what is sung", language="ja", sheet="wrong")
    ctx.artifacts["published"] = {"lyrics": "wrong"}
    raise WrongLyrics("not the words heard")


def test_another_songs_lyrics_give_way_to_others(room):
    seen = []

    def lyrics(ctx):
        seen.append(dict(ctx.artifacts))
        if len(seen) == 1:
            _wrong_lyrics(ctx)
        _timed(room)

    room.manager._lyric_stages[0].effect = lyrics
    room.manager.request(SONG)
    room.work()

    assert room.replaced == [(SONG, "what is sung")]
    assert len(seen) == 2 and not {"language", "published"} & set(seen[1])  # heard anew
    assert room.manager.status(SONG) == "ready" and room.manager.explanation(SONG) is None


def test_with_only_wrong_lyrics_what_is_heard_is_written_down(room):
    room.db.set_lyrics(SONG, json.dumps({"lines": [{"t": 1.0, "text": "wrong", "end": 9.0}]}))

    def lyrics(ctx):
        if ctx.lyrics_choice is None:
            _wrong_lyrics(ctx)
        _timed(room)

    room.manager._lyric_stages[0].effect = lyrics
    room.manager.request(SONG)
    room.work()

    assert [r[2] for r in room.runs if r[0] == "lyrics"] == [None, None, {"source": "transcribe"}]
    assert room.manager.status(SONG) == "ready"


def test_a_song_with_only_wrong_lyrics_fails_and_says_so(room):
    room.manager._lyric_stages[0].effect = _wrong_lyrics
    room.manager.request(SONG)
    room.work()

    assert room.manager.status(SONG) == "failed"
    assert room.manager.explanation(SONG) == Problem.WRONG_LYRICS.explain()
    assert not room.db.get_lyrics(SONG)["lyrics"]


def test_lyrics_up_for_little_of_the_singing_fail_the_song_and_are_hidden(tmp_path):
    room = _Room(tmp_path, words=False)
    _timed(room, start=1.0, end=2.0)  # of nine seconds sung

    room.manager.request(SONG)
    room.work()

    assert room.manager.explanation(SONG) == Problem.WRONG_LYRICS.explain()
    assert room.db.get_lyrics(SONG)["mode"] == "off"


def test_what_is_heard_replaces_lyrics_that_do_not_fit(tmp_path):
    room = _Room(tmp_path, words=False)
    room.manager._lyric_stages[0].effect = lambda ctx: _timed(
        room, end=9.0 if ctx.lyrics_choice else 2.0
    )

    room.manager.request(SONG)
    room.work()

    assert room.manager.status(SONG) == "ready" and room.manager.explanation(SONG) is None


def test_speech_recognition_that_keeps_crashing_is_named(tmp_path):
    room = _Room(tmp_path)

    def crash(ctx):
        raise WorkerDied("the graphics card")

    room.manager._lyric_stages[0].effect = crash
    room.manager.request(SONG)
    room.work()

    assert room.manager.explanation(SONG) == Problem.TIMING.explain()


def test_a_song_that_failed_for_its_lyrics_keeps_its_vocals_for_the_next_try(tmp_path):
    room = _Room(tmp_path, words=False)
    room.db.set_karaoke(SONG)
    room.manager.request(SONG)
    room.work()
    assert room.manager.incomplete() == {SONG: [Part.LYRICS]}
    assert room.manager._stems(SONG)

    room.manager._lyric_stages[0].effect = lambda ctx: _timed(room)
    room.manager.redo_missing(SONG)
    room.work()

    assert room.manager.status(SONG) == "ready" and room.manager.karaoke_track(SONG)
    assert room.manager.incomplete() == {} and room.manager.explanation(SONG) is None


def test_a_failed_separation_fails_the_song(tmp_path):
    room = _Room(tmp_path, fail="separate")

    room.manager.request(SONG)
    room.work()

    recent = room.manager.progress()["recent"][0]
    assert recent["status"] == "failed" and recent["error"] == Problem.TRACK.explain()
    assert not room.manager.owns(SONG)


def test_a_cancelled_run_is_recorded(tmp_path):
    room = _Room(tmp_path, fail="cancel")

    room.manager.request(SONG)
    room.work()

    assert room.manager.status(SONG) == "cancelled"


@pytest.mark.parametrize("had_lyrics, status", [(True, "ready"), (False, "cancelled")])
def test_a_run_cancelled_after_separating_is_ready_only_with_lyrics(tmp_path, had_lyrics, status):
    room = _Room(tmp_path, fail="cancel_lyrics")
    if had_lyrics:
        _timed(room)

    room.manager.request(SONG)
    room.work()

    assert room.manager.status(SONG) == status
    assert bool(room.manager.karaoke_track(SONG)) == had_lyrics
    assert [r[0] for r in room.runs] == ["separate", "lyrics"]


def test_a_waiting_song_can_be_taken_out(room):
    room.manager.request(SONG)

    assert room.manager.cancel(SONG)
    room.work()

    assert room.runs == [] and room.manager.status(SONG) == "cancelled"


def test_the_playing_song_goes_first(room):
    room.manager.request(SONG)
    room.manager.request(OTHER)
    room.playing = OTHER
    room.work()

    assert [r[1] for r in room.runs if r[0] == "separate"] == [OTHER, SONG]


def test_a_song_is_processed_again_with_the_lyrics_picked(room):
    room.manager.request(SONG)
    room.work()

    assert room.manager.reprocess(SONG, {"genius": 42})
    room.work()

    assert room.runs[-2] == ("lyrics", SONG, {"genius": 42})


def test_nothing_is_processed_without_the_add_on_or_when_turned_off(tmp_path):
    room = _Room(tmp_path, available=False)
    assert not room.manager.request(SONG)

    room = _Room(tmp_path)
    room.enabled = False
    assert not room.manager.request(SONG) and not room.manager.reprocess(SONG)
    assert room.spawned == []


def test_a_song_not_in_the_library_is_not_reprocessed(room):
    assert not room.manager.reprocess("/songs/gone.mp4")


def test_a_progress_bar_redraws_one_log_line():
    log = ProcessingLog()

    log.add("Loading model")
    log.add("Separating  10%|#         | 1/10")
    log.add("Separating  60%|######    | 6/10")
    log.add("Done")

    assert list(log.lines) == ["Loading model", "Separating  60%|######    | 6/10", "Done"]
    assert log.percent == 60


def test_logs_from_the_pipeline_reach_the_dashboard_and_others_do_not(room):
    def stage(ctx):
        logging.getLogger().warning("in the pipeline")
        room.manager._in_thread(lambda: logging.getLogger().warning("in its thread"))

    room.manager._lyric_stages = [_Stage(room.runs, "lyrics", stage)]
    room.spawned.clear()
    room.manager._spawn = lambda f, *args: gevent.spawn(f, *args)
    room.manager.request(SONG)
    gevent.sleep(0.1)
    logging.getLogger().warning("elsewhere in the server")

    assert "in the pipeline" in room.manager.log.lines
    assert "in its thread" in room.manager.log.lines
    assert "elsewhere in the server" not in room.manager.log.lines


def test_no_chart_is_made_with_charts_turned_off(tmp_path):
    room = _Room(tmp_path, charts=False)

    room.manager.request(SONG)
    room.work()

    assert [r[0] for r in room.runs] == ["separate", "lyrics"]


def test_a_processed_song_gets_its_chart_once_charts_are_turned_on(tmp_path):
    room = _Room(tmp_path, charts=False)
    room.manager.request(SONG)
    room.work()

    room.charts = True
    room.manager.request(SONG)
    room.work()

    assert [r[0] for r in room.runs] == ["separate", "lyrics", "separate", "chart"]
    assert room.manager.status(SONG) == "ready"


def test_a_failed_chart_is_recorded_and_tried_once_more_a_run(tmp_path):
    room = _Room(tmp_path, fail="chart")
    room.manager.request(SONG)
    room.work()
    assert room.db.get_chart(SONG)["status"] == "failed"

    for _ in range(2):
        room.manager.request(SONG)
        room.work()

    assert [r[0] for r in room.runs].count("chart") == 2


def test_a_failed_song_is_tried_once_more_a_run(tmp_path):
    room = _Room(tmp_path, fail="separate")
    room.manager.request(SONG)
    room.work()

    assert room.manager.request(SONG)
    room.work()
    assert not room.manager.request(SONG)  # failed again: the charts take it
    room.work()

    assert [r[0] for r in room.runs].count("separate") == 2


def test_only_a_missing_chart_is_made_again(tmp_path):
    room = _Room(tmp_path, fail="chart")
    room.db.set_karaoke(SONG)
    _timed(room)
    room.manager.request(SONG)
    room.work()
    assert room.manager.incomplete() == {SONG: [Part.CHART]}

    room.runs.clear()
    assert room.manager.redo_missing(SONG)
    assert room.manager.is_ready_to_sing(SONG) and not room.manager.incomplete()
    room.work()

    assert [r[0] for r in room.runs] == ["separate", "chart"]


def test_missing_lyrics_are_timed_again_while_the_song_can_be_sung(tmp_path):
    room = _Room(tmp_path, fail="lyrics")
    room.db.set_karaoke(SONG)
    room.db.set_lyrics(SONG, '{"lines": [{"t": 1.0, "text": "la"}]}')  # as looked up
    told = []
    room.events.on("notification", lambda message, category: told.append(category))
    room.manager.request(SONG)
    room.work()
    assert room.manager.incomplete() == {SONG: [Part.LYRICS]} and told == ["warning"]

    room.runs.clear()
    room.manager.redo_missing(SONG)
    assert room.manager.is_ready_to_sing(SONG) and room.manager.karaoke_track(SONG)
    room.work()

    assert [r[0] for r in room.runs] == ["separate", "lyrics", "chart"]


def test_a_song_not_separated_is_missing_all_of_it(tmp_path):
    room = _Room(tmp_path, fail="separate")
    room.db.set_karaoke(SONG)
    room.manager.request(SONG)
    room.work()

    assert room.manager.incomplete() == {SONG: [Part.TRACK]}
    assert room.manager.redo_missing(SONG) and room.manager.status(SONG) == "queued"


def test_a_song_with_nothing_missing_is_not_made_again(room):
    room.db.set_karaoke(SONG)
    _timed(room)
    room.manager.request(SONG)
    room.work()

    assert room.manager.incomplete() == {} and not room.manager.redo_missing(SONG)


def test_a_chart_that_fails_leaves_the_one_the_song_had(tmp_path):
    room = _Room(tmp_path, fail="chart")
    room.db.set_chart(SONG, '{"notes": []}', "found")

    room.manager.request(SONG)
    room.work()

    assert room.db.get_chart(SONG)["status"] == "found"


def test_a_chart_that_cannot_be_remade_after_an_update_is_kept_and_marked(tmp_path):
    room = _Room(tmp_path, fail="chart")
    room.db.set_karaoke(SONG)
    _timed(room)
    room.db.set_processing_status(SONG, "ready")
    room.db.set_chart(SONG, '{"notes": []}', None)  # as the database update leaves it

    room.manager.request(SONG)
    room.work()

    row = room.db.get_chart(SONG)
    assert (row["chart"], row["status"]) == ('{"notes": []}', "failed")
    assert room.manager.incomplete() == {SONG: [Part.CHART]}


def test_a_run_cut_short_by_closing_ganja_is_done_again(room):
    room.db.set_karaoke(SONG)

    def close(ctx):
        gevent.sleep(0)  # the vocals are kept beside the lyrics' timing
        assert room.manager.karaoke_track(SONG)
        assert room.db.get_processing_status(SONG) == "unfinished"
        _timed(room)

    room.manager._lyric_stages[0].effect = close
    room.manager.request(SONG)
    room.work()
    room.db.set_processing_status(SONG, "unfinished")

    assert SONG in room.db.get_karaoke_paths_not_ready()
    room.runs.clear()
    room.manager.request(SONG)
    room.work()
    assert [r[0] for r in room.runs] == ["separate", "lyrics", "chart"]


def test_a_processed_song_cancelled_while_waiting_again_keeps_its_karaoke_track(room):
    room.manager.request(SONG)
    room.work()
    room.manager.reprocess(SONG)

    room.manager.cancel(SONG)

    assert room.manager.status(SONG) == "ready"
    assert room.manager.karaoke_track(SONG)


def test_a_song_with_its_lyrics_turned_off_keeps_its_karaoke_track_when_cancelled(room):
    room.manager.request(SONG)
    room.work()
    timed = json.loads(room.db.get_lyrics(SONG)["lyrics"]) | {"source": {"method": "transcribe"}}
    room.db.set_lyrics(SONG, json.dumps(timed))
    room.db.set_lyrics_display(SONG, "off", 0.0)
    room.manager.redo(SONG, Part.CHART)

    room.manager.cancel(SONG)

    assert room.manager.karaoke_track(SONG)


def test_picking_lyrics_takes_a_waiting_song_back_to_its_lookup(room):
    room.manager.request(SONG)
    room.manager.choose_lyrics(SONG, {"source": "captions"})

    assert room.manager.status(SONG) is None

    room.manager.request(SONG)
    room.work()
    assert room.runs[0] == ("separate", SONG, {"source": "captions"})


def test_picking_lyrics_for_a_song_waiting_for_its_chart_does_it_all_again(tmp_path):
    room = _Room(tmp_path, charts=False)
    room.manager.request(SONG)
    room.work()
    room.charts = True
    room.manager.request(SONG)  # waiting for its chart alone

    room.manager.choose_lyrics(SONG, {"source": "captions"})
    room.manager.request(SONG)
    room.runs.clear()
    room.work()

    assert [r[0] for r in room.runs] == ["separate", "lyrics", "chart"]


RENAMED = "/songs/New Name---abcdefghijk.mp4"


def _rename(room):
    room.db.update_path(SONG, RENAMED)
    room.events.emit("song_path_changed", SONG, RENAMED)


def test_a_song_renamed_while_waiting_is_still_processed(room):
    room.manager.reprocess(SONG, {"source": "captions"})
    _rename(room)
    room.work()

    assert room.runs[0] == ("separate", RENAMED, {"source": "captions"})
    assert room.manager.status(RENAMED) == "ready"


def test_the_lyrics_picked_for_a_waiting_song_outlast_a_restart(room, tmp_path):
    room.manager.reprocess(SONG, {"source": "captions"})

    restarted = _Room(tmp_path)
    restarted.manager.request(SONG)
    restarted.work()
    restarted.manager.reprocess(SONG)
    restarted.work()

    assert [choice for stage, _, choice in restarted.runs if stage == "lyrics"] == [
        {"source": "captions"},
        None,
    ]


def test_a_song_renamed_while_being_processed_starts_again(room):
    separate = room.manager._separate.effect

    def rename_then_separate(ctx):
        separate(ctx)
        if str(ctx.song_path) == SONG:
            _rename(room)
            ctx.cancel.check()

    room.manager._separate.effect = rename_then_separate
    room.manager.reprocess(SONG, {"source": "captions"})
    room.work()

    assert [(r[0], r[1]) for r in room.runs] == [
        ("separate", SONG),
        ("separate", RENAMED),
        ("lyrics", RENAMED),
        ("chart", RENAMED),
    ]
    assert room.runs[-1][2] == {"source": "captions"}
    assert room.manager.status(RENAMED) == "ready"


def test_a_song_is_ready_to_sing_once_processed(tmp_path):
    room = _Room(tmp_path)
    assert not room.manager.is_ready_to_sing(SONG)

    room.manager.request(SONG)
    assert not room.manager.is_ready_to_sing(SONG)

    during = []

    def lyrics(ctx):
        during.append(room.manager.is_ready_to_sing(SONG))
        _timed(room)

    room.manager._lyric_stages[0].effect = lyrics
    room.work()
    assert during == [False]
    assert room.manager.is_ready_to_sing(SONG)


def _server_away(room):
    """Set a song server that has not answered for a while."""
    room.server_address = "192.168.0.5"
    room.server._found(ServerState.AWAY)
    room.now += 60


def test_a_song_the_server_is_away_for_plays_as_it_is(tmp_path):
    room = _Room(tmp_path)
    room.manager.request(SONG)
    assert not room.manager.is_ready_to_sing(SONG)

    _server_away(room)

    assert room.manager.is_ready_to_sing(SONG) and room.manager.plays_as_is(SONG)
    assert room.manager.progress()["server"]["state"] == "away"
    room.server._found(ServerState.OK)
    assert not room.manager.is_ready_to_sing(SONG) and not room.manager.plays_as_is(SONG)


def test_a_karaoke_song_to_be_made_again_plays_as_before_while_the_server_is_away(tmp_path):
    room = _Room(tmp_path)
    room.manager.request(SONG)
    room.work()
    room.manager.reprocess(SONG)
    assert room.manager.karaoke_track(SONG) is None

    _server_away(room)

    assert room.manager.is_ready_to_sing(SONG) and not room.manager.plays_as_is(SONG)
    assert room.manager.karaoke_track(SONG)


def test_waiting_for_the_server_does_not_count_as_the_time_a_song_takes(tmp_path):
    room = _Room(tmp_path)
    learned = []
    room.manager._rates.learn = lambda took, seconds: learned.append(took)
    separate = room.manager._separate.effect

    def wait_first(ctx):
        room.server.waits += 1
        separate(ctx)

    room.manager._separate.effect = wait_first
    room.manager.request(SONG)
    room.work()
    assert room.manager.status(SONG) == "ready" and not learned

    room.manager._separate.effect = separate
    room.manager.request(OTHER)
    room.work()
    assert len(learned) == 1


def test_a_song_only_waiting_for_its_chart_is_ready_to_sing(tmp_path):
    room = _Room(tmp_path, charts=False)
    room.manager.request(SONG)
    room.work()

    room.charts = True
    room.manager.request(SONG)
    assert room.manager.is_ready_to_sing(SONG)

    during = []
    room.manager._chart.effect = lambda ctx: during.append(room.manager.is_ready_to_sing(SONG))
    room.work()
    assert during == [True]
