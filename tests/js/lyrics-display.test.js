// Tests for the lyrics on the TV: which lines show, and the sweep over them.

import { createRequire } from "node:module";
import { beforeEach, describe, expect, it, vi } from "vitest";

const require = createRequire(import.meta.url);

const load = () => {
  const path = require.resolve("../../ganja/static/js/lyrics-display.js");
  delete require.cache[path];
  return require(path);
};

const { lyricsLayout, lyricsRows, lyricsKnots, lyricsUnits, lyricsInterpolate, lyricsSweep, lyricsCard, lyricsCountdown, lyricsTags, lyricsTurns } = load();

// Timed by line only; the empty line starts a break.
const LINES = [
  { t: 10, text: "first line" },
  { t: 14, text: "second line" },
  { t: 18, text: "third line" },
  { t: 22, text: "" },
  { t: 40, text: "after break" },
  { t: 44, text: "last line" },
];

describe("which lines show", () => {
  const lines = lyricsLayout(LINES);
  const at = (time) => lyricsRows(lines, time).map((i) => (i === null ? null : lines[i].text));

  it("shows the line being sung above the next", () => {
    expect(at(11)).toEqual(["first line", "second line"]);
  });

  it("puts the line after next in the row of the line just sung", () => {
    expect(at(15)).toEqual(["third line", "second line"]);
  });

  it("starts a line a beat early", () => {
    expect(at(13.8)).toEqual(["third line", "second line"]);
  });

  it("clears in a break, then brings both coming lines up from the top", () => {
    expect(at(19)).toEqual(["third line", null]);
    expect(at(25)).toEqual([null, null]);
    expect(at(37)).toEqual(["after break", "last line"]);
  });

  it("clears after the last line", () => {
    expect(at(80)).toEqual([null, null]);
  });

  it("finishes a line that runs into the next before replacing it", () => {
    const overlapping = lyricsLayout([
      { t: 1, end: 4, text: "a", words: [[1, 4, "a"]] },
      { t: 3, end: 6, text: "b", words: [[3, 6, "b"]] },
      { t: 6, end: 8, text: "c", words: [[6, 8, "c"]] },
    ]);
    expect(lyricsRows(overlapping, 3.5)).toEqual([0, 1]);
    expect(lyricsRows(overlapping, 4.5)).toEqual([2, 1]);
  });

  it("keeps a line sung on over the next up to its end, with the one after in the other row", () => {
    const over = lyricsLayout([
      { t: 1, end: 9, text: "a", words: [[1, 9, "a"]] },
      { t: 3, end: 5, text: "b", words: [[3, 5, "b"]] },
      { t: 9, end: 11, text: "c", words: [[9, 11, "c"]] },
    ]);
    expect(lyricsRows(over, 4)).toEqual([0, 1]);
    expect(lyricsRows(over, 6)).toEqual([0, 2]);
    expect(lyricsRows(over, 8.5)).toEqual([0, 2]);
    expect(lyricsRows(over, 10)).toEqual([null, 2]);
  });

  it("finds breaks by the words' ends when there are some", () => {
    const timed = lyricsLayout([
      { t: 1, end: 3, text: "a", words: [[1, 3, "a"]] },
      { t: 30, end: 32, text: "b", words: [[30, 32, "b"]] },
    ]);
    expect(lyricsRows(timed, 2)).toEqual([0, null]);
    expect(lyricsRows(timed, 10)).toEqual([null, null]);
    expect(lyricsRows(timed, 28)).toEqual([1, null]);
  });

  it("shows nothing for a song with no lines", () => {
    expect(lyricsRows(lyricsLayout([]), 5)).toEqual([null, null]);
  });
});

describe("the sweep's timing", () => {
  const line = (extra) => lyricsLayout([{ t: 1, text: "Hello, big world!", ...extra }])[0];

  it("follows the words, holding between them", () => {
    const knots = lyricsKnots(line({ end: 6, words: [[1, 2, "hello"], [4, 5, "big"], [5, 6, "world"]] }));
    expect(lyricsInterpolate(knots, 0.5)).toBe(0);
    expect(lyricsInterpolate(knots, 1.5)).toBe(2.5);
    expect(lyricsInterpolate(knots, 4)).toBe(7);
    expect(lyricsInterpolate(knots, 9)).toBe(17);
  });

  it("skips a word that is not in the line", () => {
    const knots = lyricsKnots(line({ end: 6, words: [[1, 2, "zzz"], [3, 4, "hello"]] }));
    expect(knots[0]).toEqual([3, 0]);
  });

  it("is guessed for a line timed only by its start, ending before the next", () => {
    const [first] = lyricsLayout(LINES);
    expect(first.end).toBeGreaterThan(12);
    expect(first.end).toBeLessThan(14);
    expect(lyricsInterpolate(lyricsKnots(first), 12)).toBeGreaterThan(0);
  });

  it("does not stretch a short line over a long wait", () => {
    const lines = lyricsLayout([...LINES.slice(0, 3), { t: 22, text: "oh" }, { t: 60, text: "x" }]);
    expect(lines[3].end).toBeLessThan(26);
  });
});

describe("the pieces of a line", () => {
  const japanese = {
    t: 1,
    text: "深い森",
    kana: "ふかいもり",
    romaji: "Fukai mori",
    segments: [["深", "ふか", 4], ["い", "い", 1], ["森", "もり", 4]],
  };

  it("carry furigana over kanji", () => {
    expect(lyricsUnits(japanese, "on").map((u) => [u.text, u.ruby])).toEqual([
      ["深", "ふか"],
      ["い", ""],
      ["森", "もり"],
    ]);
  });

  it("cover the same letters in kana", () => {
    expect(lyricsUnits(japanese, "kana").map((u) => [u.text, u.ruby, u.from, u.to])).toEqual([
      ["ふか", "", 0, 1],
      ["い", "", 1, 2],
      ["もり", "", 2, 3],
    ]);
  });

  it("place romaji words over the letters they spell", () => {
    const units = lyricsUnits(japanese, "romaji");
    expect(units.map((u) => u.text)).toEqual(["Fukai ", "mori"]);
    expect(units[0].to).toBeCloseTo(2);
    expect(units[1].to).toBeCloseTo(3);
  });

  it("are words otherwise", () => {
    expect(lyricsUnits({ text: "Hello big world" }, "on").map((u) => u.text).join("")).toBe("Hello big world");
  });

  it("are swept through by where they are drawn", () => {
    const units = [{ from: 0, to: 2 }, { from: 2, to: 4 }];
    const edges = [[0, 100], [100, 140]];
    expect(lyricsSweep(units, edges, 0)).toBe(0);
    expect(lyricsSweep(units, edges, 1)).toBe(50);
    expect(lyricsSweep(units, edges, 3)).toBe(120);
    expect(lyricsSweep(units, edges, 4)).toBe(Infinity);
  });
});

describe("who sings what in a duet", () => {
  const duet = { singers: ["Danny", "Sandy"], swapped: false };

  it("gives no part to a lone mic, which either singer may hold", () => {
    expect(lyricsTags(duet, 1, "Matt", "Together")).toEqual({
      1: { mic: null, name: "Danny" },
      2: { mic: null, name: "Sandy" },
      3: { mic: null, name: "Together" },
    });
  });

  it("gives two mics a part each, the other's when swapped", () => {
    expect(lyricsTags(duet, 2, "Matt", "")[1]).toEqual({ mic: 1, name: "Danny" });
    const swapped = lyricsTags({ ...duet, swapped: true }, 2, "Matt", "");
    expect([swapped[1], swapped[2]]).toEqual([{ mic: 2, name: "Danny" }, { mic: 1, name: "Sandy" }]);
  });

  it("names the two people it is queued for, who swap too", () => {
    for (const user of ["Ana & Ben", "Ana and Ben", "Ana, Ben", "Ana\uff06Ben"]) {
      expect(lyricsTags(duet, 0, user, "")[2].name).toBe("Ben");
    }
    expect(lyricsTags({ ...duet, swapped: true }, 2, "Ana & Ben", "")[2]).toEqual({ mic: 1, name: "Ana" });
    expect(lyricsTags(duet, 0, "Ana, Ben & Cleo", "")[2].name).toBe("Sandy");
    expect(lyricsTags(duet, 0, "Sandy Anderson", "")[1].name).toBe("Danny");
  });

  it("has nothing to say without mics or names", () => {
    expect(lyricsTags({ singers: null, swapped: false }, 1, "Matt", "Together")).toBeNull();
    expect(lyricsTags({ singers: null, swapped: false }, 2, "Matt", "")[2]).toEqual({ mic: 2, name: "" });
  });

  it("names a singer where they take over, and again after a break", () => {
    const lines = lyricsLayout([
      { t: 1, end: 2, text: "one two", words: [[1, 2, "one two"]], parts: [[0, 1]] },
      { t: 3, end: 4, text: "three four", words: [[3, 4, "three four"]], parts: [[0, 1], [5, 3]] },
      { t: 5, end: 6, text: "five", words: [[5, 6, "five"]], parts: [[0, 3]] },
      { t: 30, end: 31, text: "six", words: [[30, 31, "six"]], parts: [[0, 3]] },
    ]);
    const turns = lines.map((line, i) => lyricsTurns(lines, i, lyricsUnits(line, "on")));
    expect(turns).toEqual([[[0, 1]], [[1, 3]], [], [[0, 3]]]);
  });
});

describe("on the TV", () => {
  let display;
  let time;
  let requests;
  let result;
  const overlay = () => document.getElementById("lyrics-overlay");
  const shown = () => [...overlay().querySelectorAll(".lyrics-line")].map((row) => row.querySelector(".lyrics-waiting")?.textContent ?? "");
  const found = (mode, offset = 0, version = 1) => ({ status: "found", mode, offset, version });
  const playing = (state, url = "/stream/1.m3u8") =>
    display.update({ now_playing: "Song", now_playing_url: url, now_playing_lyrics: state });

  beforeEach(() => {
    document.body.innerHTML =
      '<div id="lyrics-card"></div><div id="lyrics-overlay" style="display: none">' +
      '<div id="lyrics-countdown"></div>' +
      '<div class="lyrics-line"></div><div class="lyrics-line"></div></div>';
    globalThis.GanjaConfig = {
      lyricsUrl: "/api/lyrics",
      translations: { interlude: "Interlude", together: "Together", mics: ["Mic 1", "Mic 2"] },
    };
    window.requestAnimationFrame = () => 0;
    requests = [];
    result = { japanese: false, lines: LINES };
    globalThis.fetch = async (url) => {
      requests.push(url);
      return { ok: true, json: async () => result };
    };
    time = 11;
    display = load().LyricsDisplay;
    display.start(() => time);
  });

  it("fetches a song's lyrics once and shows them", async () => {
    playing(found("on"));
    playing(found("on"));
    await vi.waitFor(() => expect(shown()).toEqual(["first line", "second line"]));
    expect(requests).toEqual(["/api/lyrics"]);
    expect(overlay().style.display).toBe("");
  });

  it("gives each singer of a duet a colour, within a line too", async () => {
    result = { japanese: false, lines: [{ t: 10, text: "Four, five six", parts: [[0, 1], [4, 3]] }] };
    playing(found("on"));
    await vi.waitFor(() => expect(shown()[0]).toBe("Four, five six"));
    for (const layer of [".lyrics-waiting", ".lyrics-sung"]) {
      const pieces = [...overlay().querySelector(layer).children];
      expect(pieces.map((piece) => piece.className)).toEqual(["singer-1", "singer-3", "singer-3"]);
    }
  });

  it("shows a duet's key before the first line, with the mics once heard, then tags", async () => {
    const parts = [[[0, 1]], [[0, 2]]];
    result = { japanese: false, lines: LINES.slice(0, 2).map((line, i) => ({ ...line, parts: parts[i] })) };
    const state = { ...found("on"), duet: { singers: ["Danny", "Sandy"], swapped: false } };
    const texts = (root) => [...root.querySelectorAll(".lyrics-tag")].map((tag) => tag.textContent);
    time = 1;
    playing(state);
    await vi.waitFor(() => expect(document.querySelector("#lyrics-card .key")).not.toBeNull());
    const key = document.querySelector("#lyrics-card .key");
    expect(texts(key)).toEqual(["Danny", "Sandy", "Together"]);

    display.onPitch({ mic: 1, frames: [[1, null]] });
    display.onPitch({ mic: 2, frames: [[1, 60]] });
    display.render();
    expect(texts(key)).toEqual(["Mic 1Danny", "Mic 2Sandy", "Together"]);
    expect([...key.children].map((el) => el.classList.contains("is-heard"))).toEqual([false, true, false]);

    time = 11;
    display.render();
    expect(document.getElementById("lyrics-card").style.display).toBe("none");
    expect(texts(overlay())).toEqual(["1Danny", "2Sandy"]);
  });

  it("stays hidden while the lyrics are off", async () => {
    playing(found("off"));
    await new Promise((r) => setTimeout(r));
    expect(overlay().style.display).toBe("none");
  });

  it("shifts by the offset without fetching again", async () => {
    playing(found("on"));
    await vi.waitFor(() => expect(shown()[0]).toBe("first line"));
    time = 15;
    playing(found("on", 4));
    expect(shown()).toEqual(["first line", "second line"]);
    expect(requests).toHaveLength(1);
  });

  it("fetches again when the lyrics change", async () => {
    playing(found("on"));
    await vi.waitFor(() => expect(shown()[0]).toBe("first line"));
    result = { japanese: false, lines: [{ t: 10, text: "timed again" }] };
    playing(found("on", 0, 2));
    await vi.waitFor(() => expect(shown()[0]).toBe("timed again"));
  });

  it("drops the last song's lyrics when the song changes", async () => {
    playing(found("on"));
    await vi.waitFor(() => expect(shown()[0]).toBe("first line"));
    playing(null, "/stream/2.m3u8");
    expect(overlay().style.display).toBe("none");
  });

  it("shows the title before the song's first line, and nothing over the lines", async () => {
    time = 1;
    playing(found("on"));
    const card = () => document.getElementById("lyrics-card");
    await vi.waitFor(() => expect(card().textContent).toContain("Song"));
    time = 11;
    playing(found("on"));
    expect(card().style.display).toBe("none");
  });

  it("asks for nothing while a lookup is running", () => {
    playing({ status: "searching", mode: "off", offset: 0 });
    expect(requests).toEqual([]);
  });
});

describe("between the lines", () => {
  const lines = lyricsLayout([
    { t: 10, text: "first", words: [[10, 12, "first"]] },
    { t: 13, text: "second", words: [[13, 15, "second"]] },
    { t: 40, text: "after a break", words: [[40, 43, "after a break"]] },
  ]);

  it("titles the song until its first lines show", () => {
    expect(lyricsCard(lines, 0)).toEqual({ title: true });
    expect(lyricsCard(lines, 6.5)).toBeNull();
  });

  it("titles a video that starts well before the recording its lyrics are timed to", () => {
    const late = lyricsLayout([{ t: 1, text: "first" }]);
    expect(lyricsCard(late, -11, -12)).toEqual({ title: true });
    expect(lyricsCard(late, 0.5, 0)).toBeNull();
  });

  it("says how long a break lasts, once its last line has gone", () => {
    expect(lyricsCard(lines, 15.5)).toBeNull();
    expect(lyricsCard(lines, 20)).toEqual({ left: 20 });
    expect(lyricsCard(lines, 37)).toBeNull();
    expect(lyricsCard(lines, 44)).toBeNull();
  });

  it("has no card for a song that starts right away", () => {
    expect(lyricsCard(lyricsLayout([{ t: 3, text: "now" }]), 0)).toBeNull();
  });

  it("counts down to the line after a break only", () => {
    expect([36, 37.5, 38.5, 39.5, 40].map((t) => lyricsCountdown(lines, t))).toEqual([0, 3, 2, 1, 0]);
    expect(lyricsCountdown(lines, 12.5)).toBe(0);
  });
});
