"""Keeps each karaoke song in one file (karaoke_file.py), in step with the database.

Written in the background once a song is processed, and again when its lyrics
or notes change. Files that already hold a karaoke track are read as they are
found in the song folder, so nothing about them has to be made again.
"""

import json
import logging
import os
from collections.abc import Callable
from pathlib import Path

from gevent import spawn

from ganja.lib import karaoke_file
from ganja.lib.events import EventSystem
from ganja.lib.get_platform import get_song_files_directory
from ganja.lib.karaoke_database import KaraokeDatabase
from ganja.lib.karaoke_file import Contents
from ganja.lib.lyrics import build_lyrics, in_thread
from ganja.lib.processing_manager import INSTRUMENTAL, READY

# Written beside the song so it can take its place in one step; the library
# scan passes this ending by.
_PART = ".part"


class KaraokeFiles:
    def __init__(
        self,
        db: KaraokeDatabase,
        events: EventSystem,
        display_name: Callable[[str], str],
        get_now_playing: Callable[[], str | None],
        is_busy: Callable[[str], bool],
        files_dir: Callable[[int], str] = get_song_files_directory,
        spawn: Callable = spawn,
        run: Callable = in_thread,
    ) -> None:
        self._db = db
        self._display_name = display_name
        self._get_now_playing = get_now_playing
        # Whether a song is waiting for or in the pipeline, which asks again after.
        self._is_busy = is_busy
        self._files_dir = files_dir
        self._spawn = spawn
        self._run = run
        self._pending: list[str] = []
        self._saving: str | None = None
        # Songs whose file could not be written, tried again when next requested.
        self.failed: set[str] = set()
        self._working = False
        self._played: str | None = None
        events.on("song_processed", self.request)
        events.on("chart_made", self.request)
        events.on("song_path_changed", self._on_path_changed)
        events.on("playback_started", self._on_playback_started)
        events.on("song_ended", lambda *_: self._on_song_ended())

    def _on_path_changed(self, old_path: str, new_path: str) -> None:
        """Keep what is waiting to be saved with a renamed song."""
        self._pending = [new_path if song == old_path else song for song in self._pending]
        if self._saving == old_path:
            self._pending.append(new_path)  # What is being written is for the old name.
        if old_path in self.failed:
            self.failed.remove(old_path)
            self.failed.add(new_path)

    def _on_playback_started(self) -> None:
        self._played = self._get_now_playing()

    def _on_song_ended(self) -> None:
        """Lyrics are moved while a song plays: keep where they ended up."""
        if self._played:
            self.request(self._played)

    def request(self, song_path: str) -> None:
        """Bring a song's file up to date in the background."""
        if song_path in self._pending or not self._db.is_karaoke(song_path):
            return
        self._pending.append(song_path)
        if not self._working:
            self._working = True
            self._spawn(self._work)

    def is_unfinished(self, song_path: str) -> bool:
        """Whether a song's file has yet to be given what is being made for it."""
        return song_path in self._pending or song_path == self._saving or self._is_busy(song_path)

    def request_all(self) -> None:
        for song in sorted(self._db.get_karaoke_paths()):
            self.request(song)

    def _work(self) -> None:
        try:
            while self._pending:
                song = self._saving = self._pending.pop(0)
                self.failed.discard(song)
                try:
                    self._save(song)
                except Exception as e:  # it plays from its separate files as before
                    logging.error(f"Karaoke file: could not write {song}: {e}")
                    self.failed.add(song)
        finally:
            self._saving = None
            self._working = False

    def _save(self, song: str) -> None:
        song_id, _ = self._db.get_song_identity(song)
        status = self._db.get_processing_status(song)
        if (
            song_id is None
            or status not in (READY, INSTRUMENTAL)
            or self._is_busy(song)
            or not song.lower().endswith(".mp4")
        ):
            return
        contents = self._contents(song, status)
        loose = karaoke_file.loose_stems(Path(self._files_dir(song_id)))
        part = song + _PART
        try:
            if loose and not karaoke_file.stem_names(song):
                karaoke_file.pack(song, *loose, contents, part, self._run)
            elif self._run(karaoke_file.read, song) != contents:
                self._run(karaoke_file.retag, song, contents, part)
            if os.path.exists(part):
                if self._db.get_song_identity(song)[0] != song_id:
                    return  # Renamed or deleted meanwhile.
                os.replace(part, song)
                logging.info(f"Karaoke file: saved {self._display_name(song)}")
        finally:
            if os.path.exists(part):
                os.remove(part)
        if loose:
            for path in loose:
                os.remove(path)

    def _contents(self, song: str, status: str) -> Contents:
        lyrics, notes = self._db.get_lyrics(song), self._db.get_chart(song)
        return Contents(
            title=lyrics["title"] or self._display_name(song),
            artist=lyrics["artist"] or None,
            status=status,
            lyrics=json.loads(lyrics["lyrics"]) if lyrics["lyrics"] else None,
            lyrics_offset=lyrics["offset"],
            chart=json.loads(notes["chart"]) if notes["chart"] else None,
            original_url=notes["original_url"],
        )

    def adopt(self, song_paths: list[str]) -> int:
        """Take in what new files in the library hold; how many were karaoke files."""
        adopted = 0
        for song in song_paths:
            if not song.lower().endswith(".mp4"):
                continue
            contents = self._run(_read_any, song)
            if contents is not None:
                self._adopt(song, contents)
                adopted += 1
        if adopted:
            logging.info(f"Karaoke file: found {adopted} in the library")
        return adopted

    def _adopt(self, song: str, contents: Contents) -> None:
        self._db.set_karaoke(song)
        # One with no lyrics is not done: they are made here, from its vocals.
        done = contents.lyrics or contents.status != READY
        self._db.set_processing_status(song, contents.status if done else None)
        if contents.original_url:
            self._db.set_original(song, contents.original_url, contents.lyrics_offset)
        if contents.lyrics:
            stored = json.dumps(contents.lyrics, ensure_ascii=False)
            self._db.set_lyrics(song, stored, contents.lyrics_offset)
            self._db.set_lyrics_display(song, "on", contents.lyrics_offset)
        if contents.chart:
            self._db.set_chart(song, json.dumps(contents.chart), "found")


def _read_any(song: str) -> Contents | None:
    """What a karaoke file holds, whichever app made it; None if it is not one."""
    contents = karaoke_file.read(song)
    if contents is not None:
        return contents
    lines = karaoke_file.read_kara_lines(song)
    if lines is None or not karaoke_file.stem_names(song):
        return None
    lyrics = None
    if lines:
        lyrics = build_lyrics([(line["t"], line["text"]) for line in lines])
        for ours, theirs in zip(lyrics["lines"], lines):
            ours.update({key: theirs[key] for key in ("end", "words") if key in theirs})
    return Contents(title="", status=READY, lyrics=lyrics)
