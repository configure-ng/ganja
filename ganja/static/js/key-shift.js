// Changes the key of the playing song, on the browser's audio thread (an
// AudioWorklet, loaded by song-mix.js).
//
// The sound is read back faster or slower than it comes in, which moves its pitch,
// and to stay with the song the reading now and then skips a few hundredths of a
// second back or on, to where the waveform looks the same, and fades across.

// The points either side that a value between two samples is worked out from, and
// how many places between two samples are told apart.
const KEY_REACH = 16;
const KEY_PHASES = 512;
// A skip fades across this long, and is this long at least and at most.
const KEY_FADE_S = 0.02;
const KEY_SKIP_S = [0.012, 0.05];
// Skips are looked for in sound this much coarser, then placed to the sample.
const KEY_COARSE = 4;
// The sound kept to read back, in samples: a power of two, longer than any skip.
const KEY_KEPT = 32768;

// Windowed sincs, one row per place between two samples.
const KEY_SINC = (() => {
  const table = new Float32Array((KEY_PHASES + 1) * 2 * KEY_REACH);
  for (let phase = 0; phase <= KEY_PHASES; phase += 1) {
    for (let tap = 0; tap < 2 * KEY_REACH; tap += 1) {
      const x = tap - KEY_REACH + 1 - phase / KEY_PHASES;
      const window = Math.cos((Math.PI * x) / (2 * KEY_REACH)) ** 2;
      table[phase * 2 * KEY_REACH + tap] = x === 0 ? 1 : (Math.sin(Math.PI * x) / (Math.PI * x)) * window;
    }
  }
  return table;
})();

class KeyShifter {
  constructor(sampleRate, channels = 2) {
    this.fade = Math.round(KEY_FADE_S * sampleRate);
    this.skips = KEY_SKIP_S.map((s) => Math.round(s * sampleRate));
    this.kept = Array.from({ length: channels }, () => new Float32Array(KEY_KEPT));
    this.mono = new Float32Array(KEY_KEPT);
    this.written = KEY_KEPT; // samples taken in, counted from a full buffer of silence
    this.ratio = 1;
    this.wanted = 1; // the ratio to change to, once a fade under way is over
    // Where the sound is read, and how fast; `next` is what is being faded to.
    this.head = { at: this.written - KEY_REACH, speed: 1 };
    this.next = null;
    this.faded = 0;
  }

  // How much higher to play, as a ratio of frequencies; 1 plays the sound as it is.
  setRatio(ratio) {
    this.wanted = ratio;
  }

  changeKey(now) {
    const wasPlain = this.ratio === 1;
    this.ratio = this.wanted;
    if (this.ratio === 1) this.fadeTo(now - KEY_REACH, 1);
    else if (wasPlain) this.fadeTo(now - this.nearest() - this.skips[1] / 2, this.ratio);
    else this.head.speed = this.ratio;
  }

  // How close behind the newest sound a skip may start from or land.
  nearest() {
    return this.fade * Math.max(1, this.ratio) + 2 * KEY_REACH;
  }

  fadeTo(at, speed) {
    this.next = { at, speed };
    this.faded = 0;
  }

  // Takes in and gives out one block: arrays of channels of as many samples.
  process(input, output) {
    const count = output[0].length;
    for (let i = 0; i < count; i += 1) {
      const place = (this.written + i) & (KEY_KEPT - 1);
      let sum = 0;
      for (let c = 0; c < this.kept.length; c += 1) {
        const sample = input.length ? input[Math.min(c, input.length - 1)][i] : 0;
        this.kept[c][place] = sample;
        sum += sample;
      }
      this.mono[place] = sum;
    }
    for (let i = 0; i < count; i += 1) {
      this.moveIfDue(this.written + i);
      const share = this.next ? this.faded / this.fade : 0;
      for (let c = 0; c < output.length; c += 1) {
        let value = this.read(c, this.head.at);
        if (share) value += share * (this.read(c, this.next.at) - value);
        output[c][i] = value;
      }
      this.head.at += this.head.speed;
      if (this.next) {
        this.next.at += this.next.speed;
        this.faded += 1;
        if (this.faded >= this.fade) {
          this.head = this.next;
          this.next = null;
        }
      }
    }
    this.written += count;
  }

  moveIfDue(now) {
    if (this.next) return;
    if (this.wanted !== this.ratio) this.changeKey(now);
    if (this.next || this.ratio === 1) return;
    const behind = now - this.head.at;
    if (this.ratio > 1 && behind < this.nearest()) this.skip(-1);
    else if (this.ratio < 1 && behind > this.nearest() + this.skips[1]) this.skip(1);
  }

  // Skip back (-1) or on (1) to where the coming sound is most like what it was
  // about to be.
  skip(direction) {
    const from = Math.floor(this.head.at);
    const length = Math.floor(this.fade * this.ratio);
    const [shortest, longest] = this.skips;
    let best = this.likest(from, length, direction, shortest, longest, KEY_COARSE);
    best = this.likest(
      from, length, direction,
      Math.max(shortest, best - KEY_COARSE), Math.min(longest, best + KEY_COARSE), 1,
    );
    this.fadeTo(this.head.at + direction * best, this.ratio);
  }

  likest(from, length, direction, shortest, longest, step) {
    const mask = KEY_KEPT - 1;
    let best = shortest;
    let bestLikeness = -Infinity;
    for (let skip = shortest; skip <= longest; skip += step) {
      let product = 0;
      let energy = 1e-9;
      const to = from + direction * skip;
      for (let i = 0; i < length; i += step) {
        const there = this.mono[(to + i) & mask];
        product += this.mono[(from + i) & mask] * there;
        energy += there * there;
      }
      const likeness = product / Math.sqrt(energy);
      if (likeness > bestLikeness) [best, bestLikeness] = [skip, likeness];
    }
    return best;
  }

  read(channel, at) {
    const kept = this.kept[channel];
    const whole = Math.floor(at);
    const row = Math.round((at - whole) * KEY_PHASES) * 2 * KEY_REACH;
    let sum = 0;
    for (let tap = 0; tap < 2 * KEY_REACH; tap += 1) {
      sum += kept[(whole + tap - KEY_REACH + 1) & (KEY_KEPT - 1)] * KEY_SINC[row + tap];
    }
    return sum;
  }
}

if (typeof registerProcessor !== "undefined") {
  registerProcessor(
    "key-shift",
    class extends AudioWorkletProcessor {
      constructor() {
        super();
        this.shifter = new KeyShifter(sampleRate);
        this.port.onmessage = ({ data }) => this.shifter.setRatio(data);
      }

      process([input], [output]) {
        this.shifter.process(input, output);
        return true;
      }
    },
  );
}

// Test exports; `module` is not defined on the audio thread.
if (typeof module !== "undefined" && module.exports) module.exports = { KeyShifter };
