// Mixes the original singer into a karaoke track while it plays, so guide vocals
// change at once. Loaded by the splash screen.
//
// The song arrives as 5.1 sound: its music on the front pair, the singer on the
// back pair, sent at vocalsLevel (see ffmpeg.py), which is made up for here.

const SongMix = (() => {
  // In the order Web Audio gives 5.1: L, R, C, LFE, SL, SR.
  const MUSIC = [0, 1];
  const VOCALS = [4, 5];
  // Long enough for a change not to click.
  const FADE_S = 0.03;

  // Once a player's sound is taken into Web Audio it stays there, so the graph is
  // made for the first song that needs it and kept.
  let context = null;
  let source = null;
  let splitter = null;
  let vocals = null;
  let isApart = false;

  const build = (video) => {
    context = new AudioContext({ latencyHint: "balanced" });
    source = context.createMediaElementSource(video);
    source.connect(context.destination);
    splitter = context.createChannelSplitter(6);
    vocals = context.createGain();
    const out = context.createChannelMerger(2);
    const voice = context.createChannelMerger(2);
    const voiceSides = context.createChannelSplitter(2);
    MUSIC.forEach((channel, side) => splitter.connect(out, channel, side));
    VOCALS.forEach((channel, side) => splitter.connect(voice, channel, side));
    voice.connect(vocals).connect(voiceSides);
    MUSIC.forEach((side) => voiceSides.connect(out, side, side));
    out.connect(context.destination);
  };

  return {
    // Follow the playing song: whether its singer comes apart, and how loud.
    update(video, np) {
      if (!np.now_playing_url) return;
      const apart = Boolean(np.guide_vocals_live);
      if (!context) {
        if (!apart) return;
        build(video);
      }
      if (apart !== isApart) {
        isApart = apart;
        source.disconnect();
        source.connect(apart ? splitter : context.destination);
      }
      if (apart) {
        const level = (np.guide_vocals ?? 0) / GanjaConfig.vocalsLevel;
        vocals.gain.setTargetAtTime(level, context.currentTime, FADE_S);
      }
      this.resume();
    },

    // The browser may hold the sound back until the page is clicked.
    resume() {
      if (context && context.state === "suspended") context.resume();
    },
  };
})();

// Test exports; `module` is not defined in the browser.
if (typeof module !== "undefined" && module.exports) module.exports = { SongMix };
