// Shapes the playing song's sound: mixes the original singer into a karaoke track,
// so guide vocals change at once, and changes the key (key-shift.js). Loaded by the
// splash screen.
//
// A karaoke track arrives as 5.1 sound: its music on the front pair, the singer on
// the back pair, sent at vocalsLevel (see ffmpeg.py), which is made up for here.

const SongMix = (() => {
  // In the order Web Audio gives 5.1: L, R, C, LFE, SL, SR.
  const MUSIC = [0, 1];
  const VOCALS = [4, 5];
  // Long enough for a change not to click.
  const FADE_S = 0.03;
  // How far behind the player's clock a song taken into Web Audio is heard, and how
  // much further on average with its key changed (both measured in Chromium).
  const DELAY_S = 0.04;
  const KEY_DELAY_S = 0.04;

  let context = null;
  // Once a player's sound is taken into Web Audio it stays there, so the graph is
  // made for the first song that needs it and kept.
  let source = null;
  let splitter = null;
  let vocals = null;
  let out = null;
  let isApart = false;
  let shift = 0;
  let shifter = null; // a promise of the node that changes the key

  const open = () => {
    context ??= new AudioContext({ latencyHint: "balanced" });
    return context;
  };

  const take = (video) => {
    if (source) return;
    open();
    source = context.createMediaElementSource(video);
    out = context.createGain();
    out.connect(context.destination);
    source.connect(out);
    splitter = context.createChannelSplitter(6);
    vocals = context.createGain();
    const mix = context.createChannelMerger(2);
    const voice = context.createChannelMerger(2);
    const voiceSides = context.createChannelSplitter(2);
    MUSIC.forEach((channel, side) => splitter.connect(mix, channel, side));
    VOCALS.forEach((channel, side) => splitter.connect(voice, channel, side));
    voice.connect(vocals).connect(voiceSides);
    MUSIC.forEach((side) => voiceSides.connect(mix, side, side));
    mix.connect(out);
  };

  const makeShifter = async () => {
    await context.audioWorklet.addModule(GanjaConfig.keyShiftUrl);
    const node = new AudioWorkletNode(context, "key-shift", {
      channelCount: 2,
      channelCountMode: "explicit",
      outputChannelCount: [2],
    });
    out.disconnect();
    out.connect(node).connect(context.destination);
    return node;
  };

  const setShift = async (semitones) => {
    shift = semitones;
    try {
      shifter ??= makeShifter();
      const node = await shifter;
      node.port.postMessage(2 ** (shift / 12));
    } catch (e) {
      shifter = null;
      console.error("The key could not be changed", e);
    }
  };

  return {
    // Follow the playing song: its key, whether its singer comes apart, and how loud.
    update(video, np) {
      if (!np.now_playing_url) return;
      const apart = Boolean(np.guide_vocals_live);
      const semitones = np.now_playing_key_shift ?? 0;
      if (apart || semitones) take(video);
      if (!source) return;
      if (apart !== isApart) {
        isApart = apart;
        source.disconnect();
        source.connect(apart ? splitter : out);
      }
      if (apart) {
        const level = (np.guide_vocals ?? 0) / GanjaConfig.vocalsLevel;
        vocals.gain.setTargetAtTime(level, context.currentTime, FADE_S);
      }
      if (semitones !== shift) setShift(semitones);
      this.resume();
    },

    // The audio context, for sound to play along with the song. The song goes
    // through it too, for both to be as late to the speakers, unless this browser
    // cannot (canTake).
    openBeside(video, canTake) {
      if (canTake) take(video);
      else open();
      this.resume();
      return context;
    },

    // How far behind the player's clock the song is heard.
    delay: () => (source ? DELAY_S : 0) + (shift ? KEY_DELAY_S : 0),

    // The browser may hold the sound back until the page is clicked.
    resume() {
      if (context && context.state === "suspended") context.resume();
    },
  };
})();

// Test exports; `module` is not defined in the browser.
if (typeof module !== "undefined" && module.exports) module.exports = { SongMix };
