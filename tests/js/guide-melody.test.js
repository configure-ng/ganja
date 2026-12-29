// Tests for the tune the TV plays along with a song.

import { createRequire } from "node:module";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const require = createRequire(import.meta.url);

const param = () => ({
  value: 0,
  setValueAtTime: vi.fn(),
  linearRampToValueAtTime: vi.fn(),
  setTargetAtTime: vi.fn(),
  cancelScheduledValues: vi.fn(),
});

class AudioContextFake {
  constructor() {
    this.currentTime = 0;
    this.destination = {};
    this.notes = [];
  }
  createGain() {
    return { gain: param(), connect: (to) => to };
  }
  createPeriodicWave() {
    return {};
  }
  createOscillator() {
    const note = {
      frequency: param(),
      setPeriodicWave: vi.fn(),
      connect: (to) => to,
      start: vi.fn(),
      stop: vi.fn(),
    };
    this.notes.push(note);
    return note;
  }
}

describe("GuideMelody", () => {
  let melody;
  let context;
  let video;
  let notes;

  // Lets the song play on for a while.
  const play = (seconds) => {
    for (let ms = 0; ms < seconds * 1000; ms += 50) {
      context.currentTime += 0.05;
      if (!video.paused) video.currentTime += 0.05 * video.playbackRate;
      vi.advanceTimersByTime(50);
    }
  };
  // Less how late the song itself is heard.
  const started = () => context.notes.map((note) => note.start.mock.lastCall[0] - 0.07);

  beforeEach(() => {
    vi.useFakeTimers();
    const path = require.resolve("../../ganja/static/js/guide-melody.js");
    delete require.cache[path];
    melody = require(path).GuideMelody;
    context = new AudioContextFake();
    video = { currentTime: 0, paused: false, seeking: false, readyState: 4, playbackRate: 1, volume: 1 };
    notes = [[1, 0.5, 69], [2, 0.5, 81], [10, 1, 60]];
    melody.start(video, {
      openAudio: () => context,
      getNotes: () => notes,
      getTime: () => video.currentTime,
    });
    melody.update({ now_playing_url: "/a.m3u8", guide_melody: 0.3 });
  });

  afterEach(() => vi.useRealTimers());

  it("plays each note once, on time and in tune", () => {
    play(3);
    expect(started()[0]).toBeCloseTo(1);
    expect(started()[1]).toBeCloseTo(2);
    expect(context.notes.map((note) => note.frequency.value)).toEqual([440, 880]);
  });

  it("keeps up with a faster song", () => {
    video.playbackRate = 1.25;
    play(3);
    expect(started()[1]).toBeCloseTo(2 / 1.25);
  });

  it("falls silent while the song is paused, and takes the note up again", () => {
    play(1.2);
    video.paused = true;
    play(0.05);
    expect(context.notes[0].stop).toHaveBeenCalledTimes(2);
    play(5);
    video.paused = false;
    play(0.1);
    expect(context.notes.length).toBe(2);
  });

  it("follows a song started over or changed in key", () => {
    play(2.2);
    video.currentTime = 0;
    play(1.2);
    expect(context.notes.length).toBe(3);

    notes = notes.map(([start, length, pitch]) => [start, length, pitch + 12]);
    play(0.05);
    expect(context.notes.at(-1).frequency.value).toBe(880);
  });

  it("is off when turned down", () => {
    melody.update({ now_playing_url: "/a.m3u8", guide_melody: 0 });
    play(3);
    expect(context.notes).toEqual([]);
  });
});
