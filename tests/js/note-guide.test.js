// Tests for the note guide: the melody's notes on the TV and each mic's pitch.

import { createRequire } from "node:module";
import { beforeEach, describe, expect, it, vi } from "vitest";

const require = createRequire(import.meta.url);

const loadGuide = () => {
  globalThis.GanjaConfig = { notesUrl: "/api/notes" };
  const path = require.resolve("../../ganja/static/js/note-guide.js");
  delete require.cache[path];
  return require(path);
};

// [start, length, pitch]: three notes, then a gap, then one more.
const NOTES = [
  [10, 0.5, 60],
  [10.5, 0.5, 62],
  [11, 1, 64],
  [14, 1, 67],
];

describe("finding notes", () => {
  const { guideNoteAt } = loadGuide();

  it("finds the note sounding at a time", () => {
    expect(guideNoteAt(NOTES, 10.2)).toBe(0);
    expect(guideNoteAt(NOTES, 10.5)).toBe(1);
    expect(guideNoteAt(NOTES, 11.9)).toBe(2);
  });

  it("finds none in a gap, before the first or after the last", () => {
    expect(guideNoteAt(NOTES, 13)).toBe(-1);
    expect(guideNoteAt(NOTES, 2)).toBe(-1);
    expect(guideNoteAt(NOTES, 20)).toBe(-1);
    expect(guideNoteAt([], 10)).toBe(-1);
  });
});

describe("free sections", () => {
  const { guideFreeInView } = loadGuide();

  it("shows what is in view of each", () => {
    expect(guideFreeInView([[20, 30], [50, 60]], 15, 21)).toEqual([[20, 21]]);
    expect(guideFreeInView([[20, 30], [50, 60]], 22, 28)).toEqual([[22, 28]]);
    expect(guideFreeInView([[20, 30], [50, 60]], 31, 37)).toEqual([]);
  });
});

describe("placing a sung note", () => {
  const { guideFold, guideRange } = loadGuide();

  it("folds a note sung an octave off onto the target", () => {
    expect(guideFold(48.3, 60)).toBeCloseTo(60.3);
    expect(guideFold(73, 60)).toBe(61);
    expect(guideFold(55, 60)).toBe(55);
  });

  it("spans the song's range with a margin, or a voice's range without a chart", () => {
    const wide = [[1, 1, 48], [2, 1, 76]];
    expect(guideRange(wide)).toEqual({ low: 46, high: 78 });
    expect(guideRange([])).toEqual({ low: 52, high: 76 });
  });

  it("leaves a stray note out of the range rather than squash the rest", () => {
    const melody = Array.from({ length: 60 }, (_, i) => [i, 0.5, 60 + (i % 5)]);
    melody.push([61, 0.5, 90]);
    expect(guideRange(melody)).toEqual({ low: 49, high: 75 });
  });

  it("draws a step as high in a song of few pitches as in others", () => {
    const { low, high } = guideRange(NOTES);
    expect(high - low).toBe(26);
    expect((low + high) / 2).toBe(63.5);
  });
});

describe("the melody's bars", () => {
  const { guideBars } = loadGuide();

  it("end clear of the next, so syllables on one pitch show apart", () => {
    const [first, second, last] = guideBars([[10, 0.5, 60], [10.5, 0.5, 60], [12, 1, 60]]);
    expect(first).toEqual([10, expect.closeTo(10.43), 60]);
    expect(second).toEqual([10.5, 11, 60]);
    expect(last).toEqual([12, 13, 60]);
  });

  it("keep half their length however quick the notes are", () => {
    expect(guideBars([[10, 0.1, 60], [10.1, 0.1, 62]])[0][1]).toBeCloseTo(10.05);
  });
});

describe("drawing a mic's pitch", () => {
  const { guideLines, guideShift, guideNearestNote } = loadGuide();

  // Frames every 20 ms from `start`, at the pitches given.
  const sung = (start, pitches) => pitches.map((pitch, i) => [start + i * 0.02, pitch]);
  const flat = (start, count, pitch = 60) => sung(start, Array(count).fill(pitch));

  it("bridges a short silence but breaks the line at a breath", () => {
    const trail = [...flat(1, 6), [1.12, null], ...flat(1.2, 6), ...flat(2, 6)];
    const lines = guideLines(trail, 0, 3);
    expect(lines.map((line) => [line[0][0], line.at(-1)[0]])).toEqual([[1, 1.3], [2, 2.1]]);
  });

  it("leaves out a speck too short to be singing", () => {
    expect(guideLines([...flat(1, 2), ...flat(2, 6)], 0, 3)).toHaveLength(1);
  });

  it("smooths over a wrong frame or two", () => {
    const [line] = guideLines(sung(1, [60, 60, 60, 60, 67, 67, 60, 60, 60, 60]), 0, 3);
    line.forEach(([, pitch]) => expect(pitch).toBeCloseTo(60));
  });

  it("follows a slide without lagging it", () => {
    const slide = Array.from({ length: 30 }, (_, i) => 60 + i * 0.1);
    const [line] = guideLines(sung(1, slide), 0, 3);
    expect(line[15][1]).toBeCloseTo(61.5, 1);
  });

  it("ends a line still being sung at the tip, wherever frames fall", () => {
    const [line] = guideLines(flat(1, 20), 0, 1.153);
    expect(line.at(-1)).toEqual([1.153, expect.closeTo(60)]);
    const [reaching] = guideLines(flat(1, 6), 0, 1.13);
    expect(reaching.at(-1)[0]).toBe(1.13);
    const [ended] = guideLines(flat(1, 6), 0, 1.3);
    expect(ended.at(-1)[0]).toBeCloseTo(1.1);
    expect(guideLines(flat(2, 6), 0, 1.5)).toEqual([]);
  });

  it("starts a new line where the octave drawn changes", () => {
    expect(guideLines([...flat(1, 6), ...flat(1.12, 6, 72)], 0, 3)).toHaveLength(2);
  });

  it("keeps a singer in the octave they are drawn in while it fits", () => {
    expect(guideShift(48, 60, 0)).toBe(12);
    // A tritone away flips at half an octave; what was drawn until now stays.
    expect(guideShift(54, 61, 0)).toBe(0);
    expect(guideShift(54, 61, 12)).toBe(12);
    expect(guideShift(50, 61, 0)).toBe(12);
  });

  it("goes by the nearest bar in a gap, if one is near", () => {
    expect(guideNearestNote(NOTES, 10.7)[2]).toBe(62);
    expect(guideNearestNote(NOTES, 12.3)[2]).toBe(64);
    expect(guideNearestNote(NOTES, 13.6)[2]).toBe(67);
    expect(guideNearestNote(NOTES, 20)).toBeNull();
  });

  it("draws far enough behind now for late frames to have arrived", () => {
    const { guideLagFor } = loadGuide();
    const delays = Array.from({ length: 20 }, (_, i) => 0.05 + (i % 10) * 0.01);
    expect(guideLagFor(delays)).toBeCloseTo(0.14 + 0.03);
    expect(guideLagFor([])).toBeCloseTo(0.03);
    expect(guideLagFor([5])).toBe(1);
  });
});

describe("the lane's pages", () => {
  const { guidePageStart } = loadGuide();

  it("stand still while the line crosses them, then turn at once", () => {
    const start = guidePageStart(100, 0);
    expect(guidePageStart(start + 0.01, 0)).toBeCloseTo(start);
    expect(guidePageStart(start + 3.2, 0)).toBeCloseTo(start);
    expect(guidePageStart(start + 3.23, 0)).toBeCloseTo(start + 3.22);
  });

  it("wait for the sung line to reach the end, but not for long", () => {
    const start = guidePageStart(100, 0);
    expect(guidePageStart(start + 3.3, 0.15)).toBeCloseTo(start);
    expect(guidePageStart(start + 3.4, 0.15)).toBeCloseTo(start + 3.22);
    expect(guidePageStart(start + 3.5, 1)).toBeCloseTo(start + 3.22);
  });
});

describe("the lyrics wipe", () => {
  const { guideLineProgress } = loadGuide();

  it("follows the notes sung in the line", () => {
    expect(guideLineProgress(NOTES, 10, 13, 9.9)).toBe(0);
    expect(guideLineProgress(NOTES, 10, 13, 10.25)).toBeCloseTo(0.5 / 3);
    expect(guideLineProgress(NOTES, 10, 13, 11.5)).toBeCloseTo(2.5 / 3);
    expect(guideLineProgress(NOTES, 10, 13, 12.5)).toBe(1);
  });

  it("has nothing to go by in a line without notes", () => {
    expect(guideLineProgress(NOTES, 12.5, 13.5, 13)).toBeNull();
    expect(guideLineProgress([], 10, 13, 11)).toBeNull();
  });
});

describe("the guide", () => {
  let NoteGuide;
  const playing = (extra = {}) => ({
    now_playing_url: "/stream/song",
    now_playing_chart: "found",
    note_guide: true,
    now_playing_lyrics: { offset: 2 },
    now_playing_transpose: 0,
    ...extra,
  });

  beforeEach(async () => {
    globalThis.fetch = vi.fn(async () => ({ ok: true, json: async () => ({ notes: NOTES, free: [[20, 30]] }) }));
    ({ NoteGuide } = loadGuide());
    NoteGuide.update(playing());
    await vi.waitFor(() => expect(NoteGuide.lineProgress(12, 15, 12.6)).not.toBeNull());
  });

  it("fetches the chart and places it by the lyrics offset", () => {
    expect(globalThis.fetch).toHaveBeenCalledWith("/api/notes");
    // The first note, at 10 in the recording, sounds at 12 in the video.
    expect(NoteGuide.lineProgress(12, 15, 12.25)).toBeCloseTo(0.5 / 3);
  });

  it("shows while on with a chart, and not when turned off", () => {
    expect(NoteGuide.visible(12)).toBe(true);
    NoteGuide.update(playing({ note_guide: false }));
    expect(NoteGuide.visible(12)).toBe(false);
  });

  it("without a chart, shows only while someone sings", () => {
    window.requestAnimationFrame = () => {};
    NoteGuide.start(document.createElement("canvas"), () => 5.02);
    NoteGuide.update(playing({ now_playing_url: "/stream/other", now_playing_chart: "missing" }));
    expect(NoteGuide.visible(5)).toBe(false);
    NoteGuide.onPitch({ mic: 1, frames: [[5, 60.1], [5.02, null]] });
    expect(NoteGuide.visible(5.5)).toBe(true);
    expect(NoteGuide.visible(10)).toBe(false);
  });

  it("keeps each pitch frame at the time it was sung, however late it arrives", async () => {
    window.requestAnimationFrame = () => {};
    // The frame was sung at 12.25 but reaches the TV at 12.6.
    NoteGuide.start(document.createElement("canvas"), () => 12.6);
    NoteGuide.onPitch({ mic: 1, frames: [[12.25, 60]] });
    NoteGuide.update(playing({ now_playing_url: "/stream/other", now_playing_chart: "missing" }));
    NoteGuide.onPitch({ mic: 1, frames: [[12.25, 60]] });
    expect(NoteGuide.visible(12.25 + 2.9)).toBe(true);
    expect(NoteGuide.visible(12.25 + 3.1)).toBe(false);
  });

  it("draws the singing of a song started over", () => {
    const canvas = document.createElement("canvas");
    const strokes = [];
    const context = new Proxy({}, {
      get: (_, name) => (name === "getImageData" ? () => ({ data: [0, 0, 0] })
        : name === "stroke" ? () => strokes.push(name) : () => {}),
      set: () => true,
    });
    HTMLCanvasElement.prototype.getContext = () => context;
    let frame = null;
    window.requestAnimationFrame = (draw) => { frame = draw; };
    let now = 25;
    NoteGuide.start(canvas, () => now);
    const sing = () => NoteGuide.onPitch({ mic: 1, frames: [0.3, 0.2, 0.1, 0].map((ago) => [now - ago, 60]) });
    sing();
    now = 12.5;
    sing();
    now = 12.6;
    frame();
    expect(strokes).toHaveLength(1);
  });

  it("forgets the chart when the song changes", () => {
    NoteGuide.update(playing({ now_playing_url: "/stream/other", now_playing_chart: null }));
    expect(NoteGuide.lineProgress(12, 15, 12.6)).toBeNull();
  });
});

describe("a chart made again", () => {
  it("is fetched again once it is found", async () => {
    const { NoteGuide } = loadGuide();
    globalThis.fetch = vi.fn(async () => ({ ok: true, json: async () => ({ notes: NOTES, free: [[20, 30]] }) }));
    const playing = (chart) => ({ now_playing_url: "/stream/1", now_playing_chart: chart });

    NoteGuide.update(playing("found"));
    NoteGuide.update(playing("found"));
    expect(fetch).toHaveBeenCalledTimes(1);
    NoteGuide.update(playing("making"));
    NoteGuide.update(playing("found"));
    expect(fetch).toHaveBeenCalledTimes(2);
  });
});
