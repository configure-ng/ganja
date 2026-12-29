// Tests for changing the key of a playing song.

import { createRequire } from "node:module";
import { describe, expect, it } from "vitest";

const require = createRequire(import.meta.url);
const { KeyShifter } = require("../../ganja/static/js/key-shift.js");

const RATE = 48000;
const BLOCK = 128;

// What a tone sounds like through it, a semitone count per second of sound.
const play = (hertz, keys) => {
  const shifter = new KeyShifter(RATE);
  const heard = [];
  keys.forEach((semitones, second) => {
    shifter.setRatio(2 ** (semitones / 12));
    for (let at = 0; at + BLOCK <= RATE; at += BLOCK) {
      const from = second * RATE + at;
      const tone = Float32Array.from({ length: BLOCK }, (_, i) =>
        0.5 * Math.sin((2 * Math.PI * hertz * (from + i)) / RATE),
      );
      const output = [new Float32Array(BLOCK), new Float32Array(BLOCK)];
      shifter.process([tone, tone], output);
      heard.push(...output[0]);
    }
  });
  return heard;
};

// The frequency of the last half second, by its rising zero crossings.
const pitchOf = (sound) => {
  const end = sound.slice(-RATE / 2);
  const rises = [];
  for (let i = 1; i < end.length; i += 1) if (end[i - 1] < 0 && end[i] >= 0) rises.push(i);
  return ((rises.length - 1) * RATE) / (rises.at(-1) - rises[0]);
};

describe("KeyShifter", () => {
  it("leaves a song in its own key as it is", () => {
    const heard = play(440, [0]);
    const late = 16;
    const off = heard
      .slice(1000)
      .map((s, i) => Math.abs(s - 0.5 * Math.sin((2 * Math.PI * 440 * (i + 1000 - late)) / RATE)));
    expect(Math.max(...off)).toBeLessThan(0.001);
  });

  it.each([1, -1, 4, -5, 12, -12])("moves a tone by %i semitones", (semitones) => {
    expect(pitchOf(play(440, [semitones]))).toBeCloseTo(440 * 2 ** (semitones / 12), 0);
  });

  it("goes from key to key and back without a click", () => {
    const heard = play(220, [0, 3, -2, 0]);
    expect(pitchOf(heard)).toBeCloseTo(220, 0);
    // The steepest a tone of this height and pitch gets, and a little.
    const steepest = (0.5 * 2 * Math.PI * 220 * 2 ** (3 / 12)) / RATE;
    const steps = heard.slice(BLOCK).map((s, i, all) => (i ? Math.abs(s - all[i - 1]) : 0));
    expect(steps.reduce((most, step) => Math.max(most, step))).toBeLessThan(steepest * 1.3);
  });
});
