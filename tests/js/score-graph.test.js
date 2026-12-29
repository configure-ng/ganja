// Tests for the song as it was sung, on the score page, and the match shown live.

import { createRequire } from "node:module";
import $ from "jquery";
import { beforeEach, describe, expect, it } from "vitest";

const require = createRequire(import.meta.url);

globalThis.$ = $;
const { SectionMatch, matchGrade } = require("../../ganja/static/js/section-match.js");
globalThis.matchGrade = matchGrade;
const { ScoreGraph } = require("../../ganja/static/js/score-graph.js");

describe("rowsOf", () => {
  it("shares the sections out over rows of about the same length", () => {
    const sections = [[0, 20], [20, 40], [40, 60], [60, 80]];
    expect(ScoreGraph.rowsOf(sections, 2)).toEqual([[0, 2], [2, 4]]);
    expect(ScoreGraph.rowsOf(sections, 1)).toEqual([[0, 4]]);
  });

  it("makes no empty rows", () => {
    expect(ScoreGraph.rowsOf([[0, 20]], 2)).toEqual([[0, 1]]);
    expect(ScoreGraph.rowsOf([[0, 90], [90, 100]], 2)).toEqual([[0, 1], [1, 2]]);
  });
});

describe("the live match", () => {
  const playing = { now_playing_url: "/stream/1", note_guide: true };

  beforeEach(() => {
    document.body.innerHTML = '<div id="section-match"></div>';
    SectionMatch.update({ now_playing_url: null });
    SectionMatch.update(playing);
  });

  it("shows the section being sung, and a block for each", () => {
    SectionMatch.onMatch({ count: 3, mics: [{ number: 1, sections: [90, 40] }] });

    expect($("#section-match strong").text()).toBe("40%");
    expect($("#section-match i")).toHaveLength(3);
    expect($("#section-match b").toArray().map((block) => block.className)).toEqual(["is-good", "is-poor"]);
    expect($(".match-name")).toHaveLength(0);
  });

  it("numbers the mics of a duet, and keeps a singer's match through the other's part", () => {
    SectionMatch.onMatch({
      count: 2,
      mics: [{ number: 1, sections: [60, null] }, { number: 2, part: 1, sections: [null, 85] }],
    });

    expect($(".match-name").text()).toBe("12");
    expect($(".match-name").last().hasClass("singer-1")).toBe(true);
    expect($("#section-match strong").first().text()).toBe("60%");
  });

  it("goes with the song, and with the note guide", () => {
    const match = { count: 1, mics: [{ number: 1, sections: [90] }] };
    SectionMatch.onMatch(match);
    SectionMatch.update({ ...playing, now_playing_url: "/stream/2" });
    expect($("#section-match").children()).toHaveLength(0);

    SectionMatch.update({ ...playing, now_playing_url: "/stream/2", note_guide: false });
    SectionMatch.onMatch(match);
    expect($("#section-match").children()).toHaveLength(0);
  });
});
