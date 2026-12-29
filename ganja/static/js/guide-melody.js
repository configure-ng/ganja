// The guide melody: the tune to sing, from the song's note chart, played softly on
// a plain instrument along with the song. Loaded by the splash screen.

const GuideMelody = (() => {
  // Notes are handed to the audio thread a little ahead, so a busy page does not
  // make them late.
  const TICK_MS = 50;
  const AHEAD_S = 0.25;
  // A song further than this from where it was going was moved: play from there.
  const JUMP_S = 0.15;
  // A sound made here and now is heard with what the song is this much further on
  // than getTime says (measured in Chromium).
  const SONG_LATE_S = 0.03;
  const ATTACK_S = 0.015;
  // A note fades as it is held and rings on a little after, as a piano's does: at one
  // loudness throughout, short notes sound like beeps.
  const FADE_S = 0.5;
  const RELEASE_S = 0.2;
  // Too little of a note left to begin it.
  const SCRAP_S = 0.08;
  // The melody at its loudest, beside a song at full volume.
  const FULL_GAIN = 0.35;
  // A soft tone: the strength of each harmonic.
  const HARMONICS = [0, 1, 0.25, 0.12, 0.04];

  let video = null;
  let openAudio = null;
  let getNotes = () => [];
  let getTime = () => 0;
  let level = 0;
  let isSongLoaded = false;

  let context = null;
  let loudness = null;
  let tone = null;
  let playing = []; // the notes handed over: {oscillator, envelope}
  let handedTo = -Infinity; // the moment of the song notes are handed over up to
  let last = null; // where the song was, and when, and the notes then

  const connect = () => {
    context = openAudio();
    loudness = context.createGain();
    loudness.connect(context.destination);
    const nothing = new Float32Array(HARMONICS.length);
    tone = context.createPeriodicWave(new Float32Array(HARMONICS), nothing);
  };

  const silence = () => {
    for (const { oscillator, envelope } of playing) {
      envelope.gain.cancelScheduledValues(context.currentTime);
      envelope.gain.setTargetAtTime(0, context.currentTime, RELEASE_S / 4);
      oscillator.stop(context.currentTime + RELEASE_S);
    }
    playing = [];
    handedTo = -Infinity;
    last = null;
  };

  const play = (pitch, from, to) => {
    const oscillator = context.createOscillator();
    const envelope = context.createGain();
    oscillator.setPeriodicWave(tone);
    oscillator.frequency.value = 440 * 2 ** ((pitch - 69) / 12);
    envelope.gain.setValueAtTime(0, from);
    envelope.gain.linearRampToValueAtTime(1, from + ATTACK_S);
    envelope.gain.setTargetAtTime(0, from + ATTACK_S, FADE_S);
    const end = Math.max(from + ATTACK_S, to);
    envelope.gain.setTargetAtTime(0, end, RELEASE_S / 4);
    oscillator.connect(envelope).connect(loudness);
    oscillator.start(from);
    oscillator.stop(end + RELEASE_S);
    const note = { oscillator, envelope };
    oscillator.onended = () => { playing = playing.filter((other) => other !== note); };
    playing.push(note);
  };

  const tick = () => {
    const notes = getNotes();
    const isDue =
      level > 0 && isSongLoaded && notes.length > 0 && !video.paused && !video.seeking && video.readyState > 2;
    if (!isDue) {
      if (last) silence();
      return;
    }
    if (!context) connect();
    const now = context.currentTime;
    const time = getTime();
    const rate = video.playbackRate;
    const isMoved = last && Math.abs(time - (last.time + (now - last.now) * last.rate)) > JUMP_S;
    if (last && (isMoved || last.notes !== notes)) silence();
    last = { time, now, rate, notes };
    loudness.gain.setTargetAtTime(level * video.volume * FULL_GAIN, now, 0.02);

    const until = time + AHEAD_S * rate;
    const heardAt = (moment) => now + SONG_LATE_S + Math.max(0, moment - time) / rate;
    for (const [start, length, pitch] of notes) {
      if (start >= until) break;
      if (start < handedTo || start + length - time < SCRAP_S) continue;
      play(pitch, heardAt(start), heardAt(start + length));
    }
    handedTo = Math.max(handedTo, until);
  };

  return {
    // openAudio gives the audio context; getNotes the notes as [start, length, pitch],
    // in the song's time and key; getTime where in the song it is heard to be.
    start(player, sources) {
      video = player;
      ({ openAudio, getNotes, getTime } = sources);
      setInterval(tick, TICK_MS);
    },

    update(np) {
      level = np.guide_melody ?? 0;
      isSongLoaded = Boolean(np.now_playing_url);
    },
  };
})();

// Test exports; `module` is not defined in the browser.
if (typeof module !== "undefined" && module.exports) module.exports = { GuideMelody };
