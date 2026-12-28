"""Checks the lyrics and notes Ganja made for its songs against their singing.

    uv run --no-sync python scripts/check_song_timing.py [DATA_DIR]

For each karaoke song in a Ganja data folder (this user's own by default), it
measures how much of the time the words and the notes cover lies where the
separated vocals sound, and how much of the singing they cover. It names the
songs below the marks a well-timed song reaches, and then fails. Nothing is
changed: run it before and after changing how songs are made, on songs that
differ, and compare.
"""

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import numpy as np

from ganja.lib import chart
from ganja.lib.get_platform import get_data_directory
from ganja.lib.karaoke_file import find_stems
from ganja.lib.sung_timing import backing_vocals

_SAMPLERATE = 16000
_HOP_S = 0.02
# Singing is anything down to this far under the song's loud singing. A soft last
# line is 30 dB under it; what separation leaves in the pauses is far below.
_QUIETEST_DB = 40
# Shorter gaps than this, a breath or a consonant, count as sung through.
_BREATH_S = 0.3
# Words and notes this close together cover the singing between them.
_CLOSE_S = 1.0

# The least of each measure a well-timed song has, in percent.
_MARKS = {
    "words in singing": 95,
    "singing with words": 80,
    "notes in singing": 97,
    "singing with notes": 80,
}

Spans = list[tuple[float, float]]


def sung_frames(source: str, stream: str) -> np.ndarray:
    """Whether the vocals sound, every _HOP_S."""
    command = ["ffmpeg", "-nostdin", "-v", "error", "-i", source, "-map", f"0:{stream}"]
    command += ["-ac", "1", "-ar", str(_SAMPLERATE), "-f", "f32le", "-"]
    audio = np.frombuffer(
        subprocess.run(command, capture_output=True, check=True).stdout, np.float32
    )
    hop = int(_SAMPLERATE * _HOP_S)
    frames = audio[: len(audio) // hop * hop].reshape(-1, hop)
    level = 20 * np.log10(np.sqrt((frames**2).mean(axis=1)) + 1e-9)
    return join_gaps(level > np.percentile(level, 95) - _QUIETEST_DB, _BREATH_S)


def frames_of(spans: Spans, count: int) -> np.ndarray:
    covered = np.zeros(count, bool)
    for start, end in spans:
        covered[max(0, round(start / _HOP_S)) : max(0, round(end / _HOP_S))] = True
    return covered


def join_gaps(covered: np.ndarray, longest_s: float) -> np.ndarray:
    """Fill the gaps between covered frames that are no longer than this."""
    joined = covered.copy()
    at = np.flatnonzero(covered)
    for before, after in zip(at, at[1:]):
        if (after - before) * _HOP_S <= longest_s:
            joined[before:after] = True
    return joined


def percent(part: np.ndarray, whole: np.ndarray) -> float:
    return round(100 * float((part & whole).sum()) / max(1, int(whole.sum())), 1)


def measure(sung: np.ndarray, words: Spans, notes: Spans, unled: Spans) -> dict[str, float]:
    """The percentages of _MARKS. What no lead sings has no notes, nor needs any."""
    said, noted = frames_of(words, len(sung)), frames_of(notes, len(sung))
    led = sung & ~frames_of(unled, len(sung))
    return {
        "words in singing": percent(sung, said),
        "singing with words": percent(join_gaps(said, _CLOSE_S), sung),
        "notes in singing": percent(sung, noted),
        "singing with notes": percent(join_gaps(noted, _CLOSE_S), led),
    }


def lines_together(lines: list[dict]) -> int:
    """How many lines light up at the same moment as the one before."""
    return sum(b["t"] <= a["t"] for a, b in zip(lines, lines[1:]))


def check(song: sqlite3.Row, data_dir: Path) -> bool:
    """Print a song's measures; whether they reach the marks."""
    print(Path(song["file_path"]).name)
    stems = find_stems(song["file_path"], data_dir / "songs" / str(song["id"]))
    if stems is None or not song["lyrics"] or not song["chart"]:
        print("  has no vocals, lyrics or notes to check")
        return False
    lines = json.loads(song["lyrics"])["lines"]
    words = [(start, end) for line in lines for start, end, _ in line.get("words", [])]
    notes = [(note.start, note.end) for note in chart.from_json(song["chart"])]
    free = [(start, end) for start, end in json.loads(song["chart"]).get("free", [])]
    measures = measure(
        sung_frames(*stems.vocals), words, notes, [*free, *backing_vocals(lines)]
    )
    good = True
    for name, value in measures.items():
        low = value < _MARKS[name]
        good &= not low
        print(f"  {name}: {value}%{f' (under {_MARKS[name]}%)' if low else ''}")
    if together := lines_together(lines):
        good = False
        print(f"  {together} lines light up together with the one before")
    return good


def main() -> None:
    data_dir = Path(sys.argv[1] if len(sys.argv) > 1 else get_data_directory())
    db = sqlite3.connect(f"file:{data_dir / 'ganja.db'}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    songs = db.execute(
        "SELECT id, file_path, lyrics, chart FROM songs WHERE karaoke = 1 ORDER BY file_path"
    ).fetchall()
    checked = [check(song, data_dir) for song in songs]
    print(f"{sum(checked)} of {len(checked)} songs are well timed")
    sys.exit(not all(checked))


if __name__ == "__main__":
    main()
