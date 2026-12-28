// Tests for the TV mixing the original singer into a karaoke track.

import { createRequire } from "node:module";
import { beforeEach, describe, expect, it, vi } from "vitest";

const require = createRequire(import.meta.url);

let contexts;

// A Web Audio graph that remembers what is connected to what.
class NodeFake {
  constructor(name) {
    this.name = name;
    this.outputs = [];
  }
  connect(to, output = 0, input = 0) {
    this.outputs.push([to.name, output, input]);
    return to;
  }
  disconnect() {
    this.outputs = [];
  }
}

class AudioContextFake {
  constructor() {
    this.state = "suspended";
    this.currentTime = 5;
    this.destination = new NodeFake("speakers");
    this.resume = vi.fn(() => {
      this.state = "running";
    });
    contexts.push(this);
  }
  createMediaElementSource() {
    return (this.source = new NodeFake("source"));
  }
  createChannelSplitter(count) {
    const node = new NodeFake(`splitter${count}`);
    if (count === 6) this.splitter = node;
    return node;
  }
  createChannelMerger() {
    return new NodeFake("merger");
  }
  createGain() {
    this.gain = new NodeFake("gain");
    this.gain.gain = { setTargetAtTime: vi.fn() };
    return this.gain;
  }
}

const song = (live, level) => ({
  now_playing_url: "/stream/1.m3u8",
  guide_vocals_live: live,
  guide_vocals: level,
});

describe("SongMix", () => {
  let mix;

  beforeEach(() => {
    contexts = [];
    globalThis.GanjaConfig = { vocalsLevel: 0.25 };
    globalThis.AudioContext = AudioContextFake;
    const path = require.resolve("../../ganja/static/js/song-mix.js");
    delete require.cache[path];
    mix = require(path).SongMix;
  });

  it("leaves the player alone until a song has its singer apart", () => {
    mix.update({}, song(false, 0.7));
    mix.update({}, { now_playing_url: null });
    expect(contexts).toEqual([]);
  });

  it("plays the front pair as it is and the back pair as loud as asked", () => {
    mix.update({}, song(true, 0));
    const [context] = contexts;
    expect(context.source.outputs).toEqual([["splitter6", 0, 0]]);
    expect(context.splitter.outputs.map(([, output, input]) => [output, input])).toEqual([
      [0, 0],
      [1, 1],
      [4, 0],
      [5, 1],
    ]);
    expect(context.gain.gain.setTargetAtTime.mock.lastCall[0]).toBe(0);

    mix.update({}, song(true, 0.7));
    // Made up for being sent at a quarter.
    expect(context.gain.gain.setTargetAtTime.mock.lastCall[0]).toBeCloseTo(2.8);
    expect(contexts.length).toBe(1);
  });

  it("plays an ordinary song after it straight through", () => {
    mix.update({}, song(true, 0.7));
    mix.update({}, song(false, null));
    expect(contexts[0].source.outputs).toEqual([["speakers", 0, 0]]);
  });

  it("starts sound the browser held back", () => {
    mix.resume();
    mix.update({}, song(true, 0));
    expect(contexts[0].resume).toHaveBeenCalledTimes(1);
  });
});
