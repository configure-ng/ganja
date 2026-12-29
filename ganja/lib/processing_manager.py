"""Makes karaoke tracks out of ordinary songs, in the background, one at a time.

A song's lead vocals are separated from its music: the music alone becomes
the track it plays with, and the vocals are what its lyrics are timed against
word by word and its note chart is made from (ganja/pipeline). A song
that turns out to have no lead vocals is already a karaoke track and is left
to the lyrics lookup and note charts made from its original recording.

Songs are processed once, the song playing first, then those queued to sing.
The vocals are separated while the lyrics lookup (one of the sources lined up)
is still going, and the notes heard while the lyrics are timed.
The models run in worker processes shared with the note charts, which exit
when left idle so their memory is handed back.
"""

import enum
import json
import logging
import os
import re
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from flask_babel import _
from gevent import getcurrent, sleep, spawn, spawn_later

from ganja.lib.events import EventSystem
from ganja.lib.genius import GeniusClient
from ganja.lib.get_platform import get_song_files_directory
from ganja.lib.karaoke_database import KaraokeDatabase
from ganja.lib.karaoke_file import Stems, find_stems
from ganja.lib.lyrics import NO_VOCALS_TITLE, in_thread, next_in_line
from ganja.lib.processing_estimate import ProcessingEstimate, Step, StepRates
from ganja.lib.processing_problem import Problem
from ganja.lib.song_server import SongServer
from ganja.pipeline.config import PipelineConfig
from ganja.pipeline.context import (
    Background,
    CancelToken,
    Phase,
    PipelineCancelled,
    StageContext,
)
from ganja.pipeline.stages.audio import SeparateStage
from ganja.pipeline.stages.lyric_align import LyricAlignStage, sung_language
from ganja.pipeline.stages.lyric_source import LyricSourceStage
from ganja.pipeline.stages.results import (
    FitToSingingStage,
    LyricsMismatch,
    NoteChartStage,
    SaveLyricsStage,
    WrongLyrics,
    can_sing_from,
    show_untimed_lyrics,
    start_notes,
)
from ganja.pipeline.workers.calls import Workers
from ganja.pipeline.workers.calls import available as addon_available
from ganja.pipeline.workers.protocol import WorkerDied, WorkerError

# tqdm's progress bars, as the workers' logs carry them: "Separating  42%|####".
_PROGRESS = re.compile(r"(\d{1,3})%\|")
_LOG_LINES = 300
_RECENT = 20
# The dashboard is told of changes at most this often (logs come by the line).
_NOTIFY_EVERY_S = 0.5
# How often to see whether a song's lyrics lookup is over.
_LOOKUP_POLL_S = 0.1

READY = "ready"
INSTRUMENTAL = "instrumental"
FAILED = "failed"
CANCELLED = "cancelled"
# Playable, its vocals separated, but its run is not over: one that Ganja was
# closed in the middle of is done again.
UNFINISHED = "unfinished"


class Part(enum.Enum):
    """A part of a karaoke song that can be missing, and be made on its own."""

    TRACK = "track"
    LYRICS = "lyrics"
    CHART = "chart"


class ProcessingLog:
    """The workers' and the pipeline's recent log lines, for the dashboard.

    A progress bar redraws itself on one line, so each update replaces the
    last line when that was the same bar.
    """

    def __init__(self, on_line: Callable[[], None] = lambda: None) -> None:
        self.lines: deque[str] = deque(maxlen=_LOG_LINES)
        self.percent: int | None = None
        self._on_line = on_line

    def add(self, line: str) -> None:
        progress = _PROGRESS.search(line)
        if progress and self.lines and _PROGRESS.search(self.lines[-1]):
            self.lines[-1] = line
        else:
            self.lines.append(line)
        if progress:
            self.percent = min(100, int(progress.group(1)))
        self._on_line()


class _LogHandler(logging.Handler):
    """Copies the pipeline's own log records to the dashboard's log: those
    made in the greenlet processing songs or the threads it runs work in,
    not the rest of the server's."""

    def __init__(
        self, log: ProcessingLog, greenlet: Callable[[], object], threads: set[int]
    ) -> None:
        super().__init__(logging.INFO)
        self._log = log
        self._greenlet = greenlet
        self._threads = threads

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread in self._threads or getcurrent() is self._greenlet():
            self._log.add(record.getMessage())


@dataclass
class _Active:
    song: str
    cancel: CancelToken
    estimate: ProcessingEstimate
    lyrics_choice: dict | None = None
    only: Part | None = None
    started: float = field(default_factory=time.time)


class ProcessingManager:
    def __init__(
        self,
        db: KaraokeDatabase,
        events: EventSystem,
        workers: Workers,
        song_server: SongServer,
        genius: Callable[[], GeniusClient],
        get_now_playing: Callable[[], str | None],
        get_duration: Callable[[str], float | None],
        display_name: Callable[[str], str],
        notify: Callable[[], None],
        is_enabled: Callable[[str], bool] = lambda song: True,
        make_charts: Callable[[], bool] = lambda: True,
        available: Callable[[], bool] = addon_available,
        queue_position: Callable[[str], int | None] = lambda song: None,
        is_looking_up: Callable[[str], bool] = lambda song: False,
        replace_wrong_lyrics: Callable[[str, str], None] = lambda song, heard: None,
        name_singers: Callable[[str, list[str]], dict | None] = lambda song, lines: None,
        files_dir: Callable[[int], str] = get_song_files_directory,
        config: PipelineConfig | None = None,
        spawn: Callable = spawn,
    ) -> None:
        self._db = db
        self._events = events
        self._workers = workers
        self._song_server = song_server
        # The workers' output is added to it by whoever started them.
        self.log = ProcessingLog(on_line=self._on_log_line)
        self._get_now_playing = get_now_playing
        self._get_duration = get_duration
        self._display_name = display_name
        self._notify = notify
        self._is_enabled = is_enabled
        self._make_charts = make_charts
        self._available = available
        self._queue_position = queue_position
        # Whether a song's lyrics lookup has yet to end.
        self._is_looking_up = is_looking_up
        # Drops lyrics that are not the words heard, for others if there are any.
        self._replace_wrong_lyrics = replace_wrong_lyrics
        self._files_dir = files_dir
        self._spawn = spawn
        self._config = config or PipelineConfig()
        self._separate = SeparateStage(workers.stem, self._config)
        self._lyric_stages = [
            LyricSourceStage(
                db,
                genius,
                get_duration,
                language=lambda ctx: sung_language(workers, ctx),
                name_singers=name_singers,
            ),
            LyricAlignStage(workers, self._config, run=self._in_thread),
            FitToSingingStage(workers),
            SaveLyricsStage(db, workers),
        ]
        self._chart = NoteChartStage(db, workers)
        self._rates = StepRates(db)
        self._pending: list[str] = []
        self._choices: dict[str, dict] = {}
        # Songs processed already that only need this part made.
        self._only: dict[str, Part] = {}
        # Failed songs and charts tried again this run, so each is tried once more.
        self._retried: set[str] = set()
        self._chart_retried: set[str] = set()
        self._active: _Active | None = None
        self._recent: deque[dict] = deque(maxlen=_RECENT)
        self._working = False
        self._greenlet = None
        self._threads: set[int] = set()
        self._notify_due = False
        events.on("song_path_changed", self._on_path_changed)
        logging.getLogger().addHandler(_LogHandler(self.log, lambda: self._greenlet, self._threads))

    def _on_path_changed(self, old_path: str, new_path: str) -> None:
        """Carry a renamed song's processing over to its new path; a run under
        way starts again, keeping the vocals if it had separated them."""
        active = self._active if self._is_active(old_path) else None
        choice = active.lyrics_choice if active else self._choices.pop(old_path, None)
        if choice is not None:
            self._choices[new_path] = choice
        only = active.only if active else self._only.pop(old_path, None)
        if only is not None:
            self._only[new_path] = only
        if old_path in self._pending:
            self._pending[self._pending.index(old_path)] = new_path
            self._changed()
        elif active:
            if active.only is None:
                self._db.set_processing_status(new_path, None)
            self._enqueue(new_path)
            active.cancel.cancel()

    @property
    def available(self) -> bool:
        """Whether songs can be made karaoke: by the add-on here or the song server."""
        return self._available()

    def owns(self, song_path: str) -> bool:
        """Whether this song is (or will be) made a karaoke track here, so its
        note chart comes from its own vocals rather than an original found
        elsewhere."""
        if not self._is_enabled(song_path) or not self.available:
            return False
        if song_path in self._pending or self._is_active(song_path):
            return True
        return self._db.get_processing_status(song_path) in (None, UNFINISHED, READY)

    def request(self, song_path: str) -> bool:
        """Process a song in the background unless it has been, or make the
        chart of one processed without (charts turned on since, or failed);
        whether it is this pipeline's (see owns). A song that failed is
        tried once more a run, as failed charts are."""
        status = self._db.get_processing_status(song_path)
        if status == FAILED and song_path not in self._retried and self.reprocess(song_path):
            self._retried.add(song_path)
            return True
        if not self.owns(song_path):
            return False
        if song_path in self._pending or self._is_active(song_path):
            return True
        if status in (None, UNFINISHED):
            self._enqueue(song_path)
        elif status == READY and self._needs_chart(song_path):
            self._only[song_path] = Part.CHART
            self._enqueue(song_path)
        return True

    def _needs_chart(self, song_path: str) -> bool:
        if not self._make_charts() or song_path in self._chart_retried:
            return False
        row = self._db.get_chart(song_path)
        if row is None or row["status"] not in (None, "failed"):
            return False
        if row["status"] == "failed":
            self._chart_retried.add(song_path)
        return True

    def reprocess(self, song_path: str, lyrics_choice: dict | None = None) -> bool:
        """Process a song again: new lyrics, say, or after it failed. The
        separated vocals are reused."""
        if not self._is_enabled(song_path) or not self.available or self._is_active(song_path):
            return False
        if self._db.get_song_identity(song_path)[0] is None:
            return False
        self._db.set_processing_status(song_path, None)
        self._only.pop(song_path, None)
        if lyrics_choice:
            self._choices[song_path] = lyrics_choice
        self._enqueue(song_path)
        return True

    def redo(self, song_path: str, part: Part) -> bool:
        """Make one part of a song again, the song playable meanwhile. New
        lyrics bring a new chart: they say which voices are left out of it."""
        if song_path in self._pending:
            return True
        if part is Part.TRACK or self._db.get_processing_status(song_path) != READY:
            return self.reprocess(song_path)
        if not self.owns(song_path) or self._is_active(song_path):
            return False
        self._only[song_path] = part
        self._enqueue(song_path)
        return True

    def redo_missing(self, song_path: str) -> bool:
        """Make what a song is missing again, and nothing else."""
        missing = self.incomplete().get(song_path, [])
        if not missing:
            return False
        return self.redo(song_path, missing[0])

    def incomplete(self) -> dict[str, list[Part]]:
        """The songs whose processing is over with parts missing, and which."""
        songs: dict[str, list[Part]] = {}
        for song, status, timed, chart in self._db.get_karaoke_states():
            if song in self._pending or self._is_active(song):
                continue
            # In the order that making the first makes those after it.
            missing = []
            if status == FAILED:
                missing.append(Part.LYRICS if self._stems(song) else Part.TRACK)
            if status == READY and not timed:
                missing.append(Part.LYRICS)
            if status == READY and chart == "failed" and self._make_charts():
                missing.append(Part.CHART)
            if missing:
                songs[song] = missing
        return songs

    def explanation(self, song_path: str) -> str | None:
        """Why a song could not be made karaoke and what to do; None if it was."""
        problem = self._db.get_processing_problem(song_path)
        return Problem(problem).explain() if problem else None

    def choose_lyrics(self, song_path: str, lyrics_choice: dict) -> None:
        """Pick where a song's lyrics come from, before it is requested."""
        # One already waiting waits again, for its lyrics to be looked up.
        if song_path in self._pending:
            self._pending.remove(song_path)
        self._only.pop(song_path, None)
        self._choices[song_path] = lyrics_choice
        # One downloaded again may have been processed with other lyrics.
        self._db.set_processing_status(song_path, None)

    def cancel(self, song_path: str) -> bool:
        """Stop processing a song, or take it out of the queue."""
        if song_path in self._pending:
            self._pending.remove(song_path)
            self._choices.pop(song_path, None)
            self._only.pop(song_path, None)
            self._db.set_processing_status(song_path, self._stopped_status(song_path))
            self._changed()
            return True
        if self._is_active(song_path):
            logging.info(f"Processing: cancelling {self._display_name(song_path)}")
            self._active.cancel.cancel()
            return True
        return False

    def _stopped_status(self, song_path: str) -> str:
        """The status of a song whose processing was cancelled: one made before
        still plays as a karaoke track, with the lyrics it had."""
        return READY if self._can_be_sung(song_path) else CANCELLED

    def _can_be_sung(self, song_path: str) -> bool:
        """Whether a song has its karaoke track and lyrics that fit. Ones not
        timed here are hidden if they do not; timed ones were hidden by someone."""
        row = self._db.get_lyrics(song_path)
        if not row or not row["lyrics"] or not self._stems(song_path):
            return False
        return row["mode"] != "off" or "method" in json.loads(row["lyrics"]).get("source", {})

    def karaoke_track(self, song_path: str) -> Stems | None:
        """The music and vocals a song plays with, if they were separated."""
        status = self._db.get_processing_status(song_path)
        # One to be made again goes on playing as it was while it cannot be.
        if status not in (READY, UNFINISHED) and not self.waits_for_server(song_path):
            return None
        return self._stems(song_path)

    def _stems(self, song_path: str) -> Stems | None:
        files = self._files_for(song_path)
        return find_stems(song_path, files) if files else None

    def status(self, song_path: str) -> str | None:
        """'processing', 'queued', or the song's stored status."""
        if self._is_active(song_path):
            return "processing"
        if song_path in self._pending:
            return "queued"
        return self._db.get_processing_status(song_path)

    def is_ready_to_sing(self, song_path: str) -> bool:
        """Whether a song's processing is over, or only a part of it is being
        made: it plays, and the part comes up once done. One the song server is
        away for is not worth waiting for: who knows when it is back."""
        if self.waits_for_server(song_path):
            return True
        if song_path in self._only or (self._is_active(song_path) and self._active.only):
            return True
        return self.status(song_path) not in (None, "queued", "processing")

    def waits_for_server(self, song_path: str) -> bool:
        """Whether a song cannot be made now, as the song server is away."""
        return self._song_server.is_away and self.status(song_path) in ("queued", "processing")

    def plays_as_is(self, song_path: str) -> bool:
        """Whether a song has to play with its own video and sound, as it is not
        made yet and cannot be now. Its music alone would leave the singer
        without words."""
        return self.waits_for_server(song_path) and not self._can_be_sung(song_path)

    def progress(self) -> dict:
        """What the processing page shows."""
        active = None
        if self._active is not None:
            phase = self._active.cancel.phase
            active = {
                "song": self._active.song,
                "title": self._display_name(self._active.song),
                "phase": phase.value if phase else None,
                "percent": self._active.estimate.percent(),
                "seconds": round(time.time() - self._active.started),
                "seconds_left": self._active.estimate.seconds_left(),
            }
        return {
            "available": self.available,
            "server": self._song_server.describe(),
            "active": active,
            "queued": [{"song": s, "title": self._display_name(s)} for s in self._pending],
            "recent": [
                r
                | {"error": r["problem"].explain() if r["problem"] else None}
                | {"problem": r["problem"] and r["problem"].value}
                for r in self._recent
            ],
            "log": list(self.log.lines),
        }

    # --- The work ---

    def _in_thread(self, f: Callable):
        """Run CPU-bound pipeline work off the server's loop, its logs still
        going to the dashboard."""

        def tracked():
            ident = threading.get_ident()
            self._threads.add(ident)
            try:
                return f()
            finally:
                self._threads.discard(ident)

        return in_thread(tracked)

    def _is_active(self, song_path: str) -> bool:
        return self._active is not None and self._active.song == song_path

    def _files_for(self, song_path: str) -> Path | None:
        song_id, _ = self._db.get_song_identity(song_path)
        return Path(self._files_dir(song_id)) if song_id is not None else None

    def _enqueue(self, song_path: str) -> None:
        if song_path in self._pending or self._is_active(song_path):
            return
        self._pending.append(song_path)
        self._changed()
        if not self._working:
            self._working = True
            self._spawn(self._work)

    def _work(self) -> None:
        self._greenlet = getcurrent()
        try:
            while self._pending:
                song = next_in_line(self._pending, self._get_now_playing(), self._queue_position)
                try:
                    self._process(song, self._choices.pop(song, None))
                except Exception:  # one bad song must not stop the rest
                    logging.exception(f"Processing: could not process {song}")
        finally:
            self._working = False
            self._greenlet = None

    def _process(self, song_path: str, lyrics_choice: dict | None) -> None:
        name = self._display_name(song_path)
        record = {"song": song_path, "title": name, "lyrics": None, "chart": None, "problem": None}
        only = self._only.pop(song_path, None)
        song_seconds = self._get_duration(song_path)
        steps = self._steps(song_path, only)
        estimate = ProcessingEstimate(self._rates.expected(steps, song_seconds))
        self._active = _Active(
            song_path, CancelToken(on_phase=self._on_phase), estimate, lyrics_choice, only
        )
        self.log.percent = None
        waits = self._song_server.waits
        self._changed()
        logging.info(f"Processing: {name}")
        try:
            record.update(self._run(song_path, lyrics_choice, only))
            if FAILED not in (record["status"], record["lyrics"], record["chart"]):
                estimate.finish()
                # How long the server was away says nothing of the next song.
                if self._song_server.waits == waits:
                    self._rates.learn(estimate.took, song_seconds)
        except PipelineCancelled:
            logging.info(f"Processing: cancelled {name}")
            record["status"] = self._stopped_status(song_path)
        except Exception:  # one bad song must not stop the rest
            logging.exception(f"Processing: failed for {name}")
            # One made before still plays as a karaoke track, with the lyrics it had.
            if self._can_be_sung(song_path):
                record["status"] = READY
            else:
                problem = Problem.TIMING if self._stems(song_path) else Problem.TRACK
                record.update(status=FAILED, problem=problem)
        finally:
            self._active = None
        problem = record["problem"]
        self._db.set_processing_status(song_path, record["status"], problem and problem.value)
        record["finished"] = time.time()
        self._recent.appendleft(record)
        logging.info(f"Processing: {name} {record['status']}")
        self._changed()
        if song_path == self._get_now_playing():
            self._notify()
        if record["status"] == FAILED:
            # MSG: Shown when a song could not be made karaoke: its title, then why.
            message = _("Could not make karaoke of %(title)s: %(reason)s")
            self._events.emit(
                "notification", message % {"title": name, "reason": problem.explain()}, "danger"
            )
        elif song_path in self.incomplete():
            self._events.emit(
                "notification",
                # MSG: Shown when a song was made karaoke, but its lyrics or notes, say, failed.
                _("Part of this song could not be made, see Processing: %s") % name,
                "warning",
            )
        # Its note chart, if it turned out not to be ours to make.
        self._events.emit("song_processed", song_path)

    def _steps(self, song_path: str, only: Part | None) -> list[Step]:
        """What a song's run is to go through: vocals kept before are not
        separated again."""
        steps = [Step.EXTRACT]
        if not self._stems(song_path):
            steps.append(Step.SEPARATE)
        if only is Part.CHART:
            return [*steps, Step.CHART_ONLY]
        return [*steps, Step.LYRICS, Step.CHART]

    def _on_phase(self, phase: Phase) -> None:
        self._active.estimate.enter(phase)
        self._changed()

    def _on_log_line(self) -> None:
        if self._active is not None and self.log.percent is not None:
            self._active.estimate.bar_moved(self.log.percent)
        self._changed()

    def _run(self, song_path: str, lyrics_choice: dict | None, only: Part | None) -> dict:
        if not only and not lyrics_choice and NO_VOCALS_TITLE.search(os.path.basename(song_path)):
            logging.info("Processing: the title says it is already a karaoke track")
            return {"status": INSTRUMENTAL}
        files = self._files_for(song_path)
        if files is None:
            raise RuntimeError("the song is not in the library")
        if only is not Part.CHART:
            self._workers.warm()
        with tempfile.TemporaryDirectory(prefix="ganja-pipeline-") as tmp:
            ctx = StageContext(
                song_path=Path(song_path),
                files_dir=files,
                tmp_dir=Path(tmp),
                config=self._config,
                cancel=self._active.cancel,
                lyrics_choice=lyrics_choice,
            )
            self._separate.run(ctx)
            if not ctx.artifacts["has_vocals"]:
                return {"status": INSTRUMENTAL, "problem": Problem.NO_SINGER}
            keeping = Background(lambda: self._keep_track(ctx, song_path, only))
            notes = start_notes(self._workers, ctx)
            try:
                lyrics = chart = problem = None
                if only is not Part.CHART:
                    lyrics = self._time_lyrics(ctx, song_path)
                    problem = self._lyrics_problem(ctx, song_path)
                if self._make_charts():
                    chart = self._make_chart(ctx, song_path)
                keeping.result()
            finally:
                # Both read files in the folder about to go.
                keeping.wait()
                notes.wait()
        return {
            "status": FAILED if problem else READY,
            "lyrics": lyrics,
            "chart": chart,
            "problem": problem,
        }

    def _keep_track(self, ctx: StageContext, song_path: str, only: Part | None) -> None:
        """Keep the separated audio: the song is playable as a karaoke track
        from here, whatever comes of its lyrics and chart."""
        self._separate.keep(ctx)
        if only is None:
            self._db.set_processing_status(song_path, UNFINISHED)
        if song_path == self._get_now_playing():
            self._notify()

    def _time_lyrics(self, ctx: StageContext, song_path: str) -> str | None:
        """How the lyrics were timed, 'failed', or None if there were none to
        time. Lyrics that cannot be sung from give way to what is heard."""
        with ctx.cancel.activity(Phase.LYRICS):
            while self._is_looking_up(song_path) and not ctx.cancel.cancelled:
                sleep(_LOOKUP_POLL_S)
        lyrics = self._run_optional(ctx, self._lyric_stages, "Lyrics")
        if isinstance(ctx.artifacts.get("failure"), WrongLyrics):
            lyrics = self._try_other_lyrics(ctx, song_path)
        if not ctx.artifacts.get("lyrics_saved"):
            show_untimed_lyrics(self._db, ctx)
        heard = ctx.artifacts.get("lyric_method") == "transcribe"
        if not heard and not can_sing_from(self._workers, ctx, self._db):
            logging.info("Lyrics: writing down what is heard instead")
            ctx.lyrics_choice = {"source": "transcribe"}
            ctx.artifacts.pop("failure", None)
            lyrics = self._run_optional(ctx, self._lyric_stages, "Lyrics")
        if lyrics is None and ctx.artifacts.get("lyrics_saved"):
            lyrics = ctx.artifacts["lyric_method"]
        if song_path == self._get_now_playing():
            self._notify()
        return lyrics

    def _try_other_lyrics(self, ctx: StageContext, song_path: str) -> str | None:
        """Time others in place of lyrics that turned out to be another song's:
        LRCLIB's with the words heard, else the captions. The wrong ones are
        gone, so failing those too, only what is heard is left."""
        with ctx.cancel.activity(Phase.LYRICS):
            self._replace_wrong_lyrics(song_path, ctx.artifacts["words_heard"])
        ctx.artifacts["had_wrong_lyrics"] = True
        ctx.lyrics_choice = None
        # The language too: the song was taken for Japanese if the wrong lyrics were.
        for stale in ("failure", "language", "sheet", "published"):
            ctx.artifacts.pop(stale, None)
        lyrics = self._run_optional(ctx, self._lyric_stages, "Lyrics")
        if isinstance(ctx.artifacts.get("failure"), WrongLyrics):
            self._db.set_lyrics(song_path, None)
            ctx.artifacts.pop("sheet", None)
        return lyrics

    def _lyrics_problem(self, ctx: StageContext, song_path: str) -> Problem | None:
        """Why the song cannot be sung from its lyrics; None if it can. It then
        plays with its own video, so lyrics that are wrong are not shown over it."""
        if can_sing_from(self._workers, ctx, self._db):
            return None
        row = self._db.get_lyrics(song_path)
        if row is None:  # deleted or renamed meanwhile
            raise PipelineCancelled()
        self._db.set_lyrics_display(song_path, "off", row["offset"])
        if isinstance(ctx.artifacts.get("failure"), (WorkerError, WorkerDied)):
            return Problem.TIMING
        had_lyrics = row["lyrics"] or ctx.artifacts.get("had_wrong_lyrics")
        return Problem.WRONG_LYRICS if had_lyrics else Problem.NO_WORDS

    def _make_chart(self, ctx: StageContext, song_path: str) -> str | None:
        """What became of the chart: 'found', 'missing' or 'failed'."""
        chart = self._run_optional(ctx, [self._chart], "Chart") or ctx.artifacts.get("chart")
        if chart == "failed":
            self._db.fail_chart(song_path)
        return chart

    @staticmethod
    def _run_optional(ctx: StageContext, stages: list, label: str) -> str | None:
        """Run stages whose failure does not end the run; 'failed' if they did,
        else None, and why as the ``failure``. A cancel still stops the song."""
        try:
            for stage in stages:
                ctx.cancel.check()
                stage.run(ctx)
        except PipelineCancelled:
            raise
        except LyricsMismatch as e:  # expected of some lyrics, and there are others to try
            logging.warning(f"{label}: {e}")
            ctx.artifacts["failure"] = e
            return "failed"
        except Exception as e:
            logging.exception(f"{label}: failed")
            ctx.artifacts["failure"] = e
            return "failed"
        return None

    def _changed(self) -> None:
        """Tell the processing page, at most every _NOTIFY_EVERY_S."""
        if self._notify_due:
            return
        self._notify_due = True

        def send() -> None:
            self._notify_due = False
            self._events.emit("processing_update")

        spawn_later(_NOTIFY_EVERY_S, send)
