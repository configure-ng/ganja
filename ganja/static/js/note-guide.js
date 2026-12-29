// The note guide, laid out as JOYSOUND's: the melody as thin bars, one a syllable,
// scrolling past a "now" line in the middle of a lane across the top of the TV,
// each mic's pitch drawn over them as it is sung, giving off stars where it hits
// them, and over the lane a map of the half minute being sung. In a duet the bars have
// the colour of the singer they are for, which is also that of the mic taking their
// part: the one with their number, or with the parts swapped the other.
//
// Bars come from the song's note chart (made with the chart add-on); without
// one, the lane still draws each singer's pitch. The chart is in the time of
// the recording it was made from, so the lyrics' offset places it on the video.

// The lane shows this much of the song either side of "now".
const GUIDE_REACH_S = 1.6;
// Bars end this long before the next begins, so each syllable shows as its own...
const GUIDE_BAR_GAP_S = 0.07;
// ...but keep this share of their length.
const GUIDE_BAR_KEEP = 0.5;
// The lane spans the song's range plus this margin, in semitones, and no less
// than this many: a step in the melody looks as high in every song.
const GUIDE_MARGIN = 2;
const GUIDE_SPAN = 26;
// Semitones from one line of the lane to the next.
const GUIDE_LINE_EVERY = 2;
// The map shows this much of the song, then turns the page.
const GUIDE_MAP_S = 30;
// Where the map is, as shares of the canvas's width and height; the lane is below.
const GUIDE_MAP = { left: 0.33, right: 0.94, height: 0.13 };
const GUIDE_LANE_TOP = 0.16;
// Without a chart, a range a singing voice sits in.
const GUIDE_DEFAULT_RANGE = { low: 52, high: 76 };
// A sung note within this of a bar, octaves aside, hits it.
const GUIDE_HIT_TOLERANCE = 1.0;
// Pitch frames are kept this long, enough to cross the visible past.
const GUIDE_TRAIL_S = 3;
// Without a chart, the lane shows only while someone has sung this recently.
const GUIDE_IDLE_S = 3;
// A bar's thickness, as a share of the lane's height.
const GUIDE_BAR_SHARE = 0.055;
// Silences shorter than this (a consonant, a dropped frame) do not break the
// sung line; longer ones are a breath.
const GUIDE_BRIDGE_S = 0.2;
// A sound shorter than this is a click or the speakers, not singing.
const GUIDE_SPECK_S = 0.06;
// The line is smoothed over about this long either side, which rounds off the
// jitter of tracked pitch and leaves slides and vibrato be.
const GUIDE_SMOOTH_S = 0.035;
// The octave a singer is drawn in is kept until it puts them further than this
// from the bars, in semitones: half an octave would flip to and fro on the edge.
const GUIDE_OCTAVE_REACH = 7.5;
// With no bar sounding, one this near in time says where to draw a note.
const GUIDE_BAR_NEAR_S = 2;
// Pitch frames come timed to the moment they were sung, but reach the TV a
// little later and in bursts (the mic's buffering, the network). The line is
// drawn up to a moment just behind "now", far enough back that the frames for
// it have nearly always arrived, so its tip glides rather than jumping with
// each burst. That lag is the recent arrival delays' 90th percentile plus a
// margin, eased toward by this much per burst, or taken afresh after a jump.
const GUIDE_LAG_SAMPLES = 40;
const GUIDE_LAG_MARGIN_S = 0.03;
const GUIDE_LAG_EASE = 0.05;
const GUIDE_LAG_JUMP_S = 0.5;
const GUIDE_LAG_MAX_S = 1.0;
// The line reaches its tip when sung this shortly before.
const GUIDE_FRAME_REACH_S = 0.05;
// The marker at the line's tip fades in and out over about this long.
const GUIDE_HEAD_FADE_S = 0.12;
// The size of a free section's label, as a share of the lane's height.
const GUIDE_LABEL_SHARE = 0.2;
// Stars given off while a bar is being hit, which stay where they were sung.
const GUIDE_STAR_LIFE_S = 1.6;
const GUIDE_STAR_EVERY_S = 0.045;

// Index of the note sounding at `time`, or -1. notes are [start, length, pitch]
// in video time, sorted by start.
const guideNoteAt = (notes, time) => {
  let lo = 0;
  let hi = notes.length - 1;
  let found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (notes[mid][0] <= time) {
      found = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return found >= 0 && time < notes[found][0] + notes[found][1] ? found : -1;
};

// A sung note moved by octaves to sit nearest the target: a man singing a
// woman's melody an octave down is singing it right.
const guideFold = (sung, target) => sung + 12 * Math.round((target - sung) / 12);

// The octaves (in semitones) to draw a sung note away from where it was sung, to
// sit by the target: the ones it was drawn at until now, if they still do.
const guideShift = (sung, target, shift) =>
  Math.abs(sung + shift - target) <= GUIDE_OCTAVE_REACH ? shift : guideFold(sung, target) - sung;

// The bar sounding at `time`, or the nearest one in time if that is near; or null.
const guideNearestNote = (notes, time) => {
  let nearest = null;
  let gap = GUIDE_BAR_NEAR_S;
  for (const note of notes) {
    const away = Math.max(note[0] - time, time - (note[0] + note[1]), 0);
    if (away < gap) [nearest, gap] = [note, away];
    if (note[0] > time) break;
  }
  return nearest;
};

// The pitch span the lane draws: the whole song's, so bars do not jump about.
// A stray note far outside the melody is pinned to the edge rather than
// squashing every bar to make room for it.
const guideRange = (notes) => {
  if (!notes || notes.length === 0) return { ...GUIDE_DEFAULT_RANGE };
  const pitches = notes.map((note) => note[2]).sort((a, b) => a - b);
  const at = (share) => pitches[Math.min(pitches.length - 1, Math.floor(share * pitches.length))];
  const [low, high] = [at(0.03) - GUIDE_MARGIN, at(0.97) + GUIDE_MARGIN];
  const more = Math.max(0, GUIDE_SPAN - (high - low)) / 2;
  return { low: low - more, high: high + more };
};

// The notes as the bars to draw, [start, end, pitch], each ending clear of the next.
const guideBars = (notes) =>
  notes.map(([start, length, pitch], i) => {
    const next = i + 1 < notes.length ? notes[i + 1][0] : Infinity;
    const clear = Math.max(next - GUIDE_BAR_GAP_S, start + length * GUIDE_BAR_KEEP);
    return [start, Math.min(start + length, clear), pitch];
  });

// The free sections (nobody leads, so there is no melody to show) in view, as
// [start, end], cut to what is between `from` and `to`.
const guideFreeInView = (free, from, to) =>
  free
    .filter(([start, end]) => end > from && start < to)
    .map(([start, end]) => [Math.max(start, from), Math.min(end, to)]);

// How far through a lyrics line the singing is, 0-1, from the notes sung in
// it so far; null when the chart has no notes in the line to go by.
const guideLineProgress = (notes, start, end, time) => {
  if (!notes || notes.length === 0) return null;
  let count = 0;
  let done = 0;
  for (const [noteStart, length] of notes) {
    if (noteStart < start - 0.2) continue;
    if (noteStart >= end) break;
    count += 1;
    done += Math.min(1, Math.max(0, (time - noteStart) / length));
  }
  return count ? done / count : null;
};

// A mic's frames, [[time, pitch or null]], as the smooth lines to draw between
// `from` and `tip`: each stretch of singing [[time, pitch]...], short silences
// bridged and specks left out. Frames past the tip shape the line up to it, so
// it does not bend as they come. A line still being sung ends right at the tip.
const guideLines = (trail, from, tip) => {
  const stretches = [];
  let current = null;
  for (const frame of trail) {
    const [time, pitch] = frame;
    if (pitch === null || time < from - GUIDE_BRIDGE_S) continue;
    const last = current && current[current.length - 1];
    // Drawn an octave elsewhere from here on: a new line, not a stroke up the lane.
    if (!last || time - last[0] > GUIDE_BRIDGE_S || Math.abs(pitch - last[1]) > 10) {
      current = [];
      stretches.push(current);
    }
    current.push(frame);
  }
  return stretches
    .filter((points) => points[points.length - 1][0] - points[0][0] >= GUIDE_SPECK_S)
    .map((points) => guideEndAt(guideSmooth(points), tip))
    .filter((points) => points.length > 0);
};

// Points with each pitch the middle one of five, which drops a wrong frame or
// two, then averaged with its neighbours, the nearer counting for more.
const guideSmooth = (points) => {
  const steady = points.map((_, i) => {
    const reach = Math.min(2, i, points.length - 1 - i);
    const around = points.slice(i - reach, i + reach + 1).map((point) => point[1]);
    return around.sort((a, b) => a - b)[reach];
  });
  return points.map(([time], i) => {
    let sum = 0;
    let weights = 0;
    const add = (j) => {
      const off = (points[j][0] - time) / GUIDE_SMOOTH_S;
      if (Math.abs(off) > 3) return false;
      const weight = Math.exp(-0.5 * off * off);
      sum += weight * steady[j];
      weights += weight;
      return true;
    };
    for (let j = i; j >= 0 && add(j); j -= 1);
    for (let j = i + 1; j < points.length && add(j); j += 1);
    return [time, sum / weights];
  });
};

// A line cut off at the tip, or carried on to it if it all but reaches it.
const guideEndAt = (points, tip) => {
  const next = points.findIndex(([time]) => time > tip);
  if (next === 0) return [];
  if (next === -1) {
    const [time, pitch] = points[points.length - 1];
    return tip - time <= GUIDE_FRAME_REACH_S ? [...points, [tip, pitch]] : points;
  }
  const [before, after] = [points[next - 1], points[next]];
  const share = (tip - before[0]) / (after[0] - before[0]);
  return [...points.slice(0, next), [tip, before[1] + share * (after[1] - before[1])]];
};

// How far behind "now" to draw the sung line: the recent arrival delays' 90th
// percentile plus a margin, within bounds.
const guideLagFor = (delays) => {
  if (!delays.length) return GUIDE_LAG_MARGIN_S;
  const sorted = [...delays].sort((a, b) => a - b);
  const p90 = sorted[Math.min(sorted.length - 1, Math.floor(0.9 * sorted.length))];
  return Math.min(GUIDE_LAG_MAX_S, Math.max(0, p90) + GUIDE_LAG_MARGIN_S);
};

const NoteGuide = (() => {
  let canvas = null;
  let getTime = () => 0;
  let song = null;
  let fetched = false;
  // The chart in the recording's time: notes as [start, length, pitch], in a duet
  // the singer of each (see duet.py), and free sections as [start, end].
  let chart = null;
  let notes = []; // in video time, transposed
  let bars = []; // the notes as drawn
  let free = []; // in video time
  let offset = 0;
  let semitones = 0;
  let enabled = true;
  let status = null;
  let swapped = false; // the mics of a duet take each other's part
  let range = { ...GUIDE_DEFAULT_RANGE };
  // Per mic: [[time, pitch to draw or null]] on the video's clock.
  let trails = {};
  let lastSung = -Infinity;
  // Recent arrival delays of pitch frames, and how far behind "now" the sung
  // line is drawn (null until measured).
  let delays = [];
  let lag = null;
  // Per mic: the marker at the line's tip, and when it last gave off a star.
  let heads = {};
  let stars = [];
  let colors = null;
  let lastFrame = null;

  const reset = () => {
    trails = {};
    heads = {};
    stars = [];
    lastSung = -Infinity;
    delays = [];
    lag = null;
  };

  const place = () => {
    free = (chart ? chart.free : []).map(([start, end]) => [start + offset, end + offset]);
    notes = (chart ? chart.notes : []).map(([start, length, pitch]) => [
      start + offset,
      length,
      pitch + semitones,
    ]);
    bars = guideBars(notes);
    range = guideRange(notes);
  };

  const fetchNotes = async (forSong) => {
    try {
      const response = await fetch(GanjaConfig.notesUrl);
      const data = response.ok ? await response.json() : null;
      if (forSong === song) {
        chart = data;
        place();
      }
    } catch (e) {
      console.log("Note chart unavailable", e);
    }
  };

  // From each now_playing update: which song, its chart, offset and key.
  const update = (np) => {
    const playing = np.now_playing_url || null;
    if (playing !== song) {
      song = playing;
      chart = null;
      fetched = false;
      reset();
      place();
    }
    enabled = np.note_guide !== false;
    status = np.now_playing_chart || null;
    const lyrics = np.now_playing_lyrics || null;
    swapped = Boolean(lyrics && lyrics.duet && lyrics.duet.swapped);
    const newOffset = lyrics ? lyrics.offset || 0 : 0;
    const newSemitones = np.now_playing_transpose || 0;
    if (newOffset !== offset || newSemitones !== semitones) {
      offset = newOffset;
      semitones = newSemitones;
      place();
    }
    // One being made again is fetched again once found.
    if (status !== "found") fetched = false;
    if (song && status === "found" && !fetched) {
      fetched = true;
      fetchNotes(song);
    }
  };

  // A mic's newest pitch frames, from the server: {mic, frames: [[time, note]]},
  // each at the time it was sung.
  const onPitch = (data) => {
    if (!song || !data.frames || data.frames.length === 0) return;
    const newest = data.frames[data.frames.length - 1][0];
    // Started over: what was sung before is not from here on.
    if (trails[data.mic] && trails[data.mic].at(-1)[0] - newest > GUIDE_TRAIL_S) reset();
    delays.push(getTime() - newest);
    if (delays.length > GUIDE_LAG_SAMPLES) delays.shift();
    const target = guideLagFor(delays);
    if (lag === null || Math.abs(target - lag) > GUIDE_LAG_JUMP_S) lag = target;
    else lag += (target - lag) * GUIDE_LAG_EASE;

    const trail = (trails[data.mic] = trails[data.mic] || []);
    heads[data.mic] = heads[data.mic] || { y: null, alpha: 0, starred: -Infinity, shift: 0 };
    for (const [time, note] of data.frames) {
      // Kept in time order: a frame stamped before the last (the song clock
      // corrected) goes in its place.
      let at = trail.length;
      while (at > 0 && trail[at - 1][0] > time) at -= 1;
      trail.splice(at, 0, [time, note === null ? null : placePitch(heads[data.mic], note, time)]);
      if (note !== null) lastSung = Math.max(lastSung, time);
    }
    const cutoff = trail[trail.length - 1][0] - GUIDE_TRAIL_S;
    while (trail.length && trail[0][0] < cutoff) trail.shift();
  };

  const visible = (time) =>
    Boolean(enabled && song && (notes.length > 0 || free.length > 0 || time - lastSung < GUIDE_IDLE_S));

  // Canvas colours from the lane's CSS variables, with alpha added in code.
  const readColors = () => {
    const style = getComputedStyle(canvas);
    const get = (name) => rgb(style.getPropertyValue(name).trim());
    return {
      font: style.getPropertyValue("--font-display").trim(),
      bar: get("--note-bar"),
      panel: get("--note-panel"),
      line: get("--note-line"),
      now: get("--note-now"),
      star: get("--note-star"),
      voice: get("--note-voice"),
      together: get("--note-together"),
      mics: [get("--note-mic-1"), get("--note-mic-2"), get("--note-mic-3"), get("--note-mic-4")],
    };
  };

  // Any CSS colour as [r, g, b], by letting a canvas parse it.
  const rgb = (color) => {
    const probe = document.createElement("canvas").getContext("2d");
    probe.fillStyle = color || "white";
    probe.fillRect(0, 0, 1, 1);
    const [r, g, b] = probe.getImageData(0, 0, 1, 1).data;
    return [r, g, b];
  };
  const rgba = ([r, g, b], alpha) => `rgba(${r}, ${g}, ${b}, ${alpha})`;

  const draw = () => {
    const time = getTime();
    const show = visible(time);
    const opacity = show ? "1" : "0";
    if (canvas.style.opacity !== opacity) canvas.style.opacity = opacity;
    if (!show) return;

    const nowMs = performance.now();
    const dt = lastFrame === null ? 0 : Math.min(0.1, (nowMs - lastFrame) / 1000);
    lastFrame = nowMs;

    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    const scale = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(width * scale) || canvas.height !== Math.round(height * scale)) {
      canvas.width = Math.round(width * scale);
      canvas.height = Math.round(height * scale);
      colors = null;
    }
    colors = colors || readColors();
    const ctx = canvas.getContext("2d");
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const top = height * GUIDE_LANE_TOP;
    const laneHeight = height - top;
    const x = (t) => (0.5 + (t - time) / (2 * GUIDE_REACH_S)) * width;
    const barHeight = laneHeight * GUIDE_BAR_SHARE;
    // The middle of a pitch's bar, those out of range pinned to the lane's edges.
    const y = (pitch) => top + barHeight + (laneHeight - 2 * barHeight) * depth(pitch);
    const from = time - GUIDE_REACH_S;
    const to = time + GUIDE_REACH_S;
    // Singing is drawn up to here: just behind "now", where it has arrived.
    const tip = time - (lag || 0);

    ctx.fillStyle = rgba(colors.panel, 0.7);
    ctx.fillRect(0, top, width, laneHeight);
    drawLines(ctx, width, y);
    drawFreeSections(ctx, { from, to, x, top, laneHeight });
    drawBars(ctx, { time, from, to, x, y, barHeight });
    ctx.fillStyle = rgba(colors.now, 0.9);
    ctx.fillRect(width / 2 - 1, top, 2, laneHeight);
    drawTrails(ctx, { tip, from, x, y, barHeight, dt, nowMs });
    drawStars(ctx, { x, y, barHeight, nowMs });
    drawMap(ctx, { time, width, height });
  };

  // How far down the range a pitch is, 0-1.
  const depth = (pitch) => {
    const inside = Math.min(range.high, Math.max(range.low, pitch));
    return (range.high - inside) / (range.high - range.low);
  };

  const drawLines = (ctx, width, y) => {
    ctx.fillStyle = rgba(colors.line, 0.38);
    for (let pitch = range.low; pitch <= range.high; pitch += GUIDE_LINE_EVERY) {
      ctx.fillRect(0, Math.round(y(pitch)), width, 1);
    }
  };

  // The map: the bars of the half minute being sung, and where in it the song is.
  const drawMap = (ctx, { time, width, height }) => {
    const [left, right] = [GUIDE_MAP.left * width, GUIDE_MAP.right * width];
    const mapHeight = GUIDE_MAP.height * height;
    const from = Math.floor(time / GUIDE_MAP_S) * GUIDE_MAP_S;
    const x = (t) => left + Math.min(1, Math.max(0, (t - from) / GUIDE_MAP_S)) * (right - left);
    ctx.fillStyle = rgba(colors.panel, 0.7);
    ctx.fillRect(left, 0, right - left, mapHeight);
    ctx.strokeStyle = rgba(colors.line, 0.35);
    ctx.lineWidth = 1;
    ctx.strokeRect(left + 0.5, 0.5, right - left - 1, mapHeight - 1);
    bars.forEach(([start, end, pitch], i) => {
      if (start > from + GUIDE_MAP_S || end < from) return;
      ctx.fillStyle = rgba(barColor(i), 0.9);
      const barTop = mapHeight * (0.12 + 0.7 * depth(pitch));
      ctx.fillRect(x(start), barTop, Math.max(1, x(end) - x(start)), Math.max(1.5, mapHeight * 0.09));
    });
    ctx.fillStyle = rgba(colors.now, 1);
    ctx.fillRect(x(time) - 1, 0, 2, mapHeight);
  };

  // A free section: a panel across the lane, its label kept in the middle of
  // what shows of it.
  const drawFreeSections = (ctx, { from, to, x, top, laneHeight }) => {
    for (const [start, end] of guideFreeInView(free, from, to)) {
      const [left, right] = [x(start), x(end)];
      ctx.save();
      ctx.beginPath();
      ctx.rect(left, top, right - left, laneHeight);
      ctx.fillStyle = rgba(colors.bar, 0.2);
      ctx.fill();
      ctx.clip();
      ctx.font = `700 ${Math.round(laneHeight * GUIDE_LABEL_SHARE)}px ${colors.font}`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillStyle = rgba(colors.line, 0.95);
      ctx.fillText(GanjaConfig.translations.freeSection, (left + right) / 2, top + laneHeight / 2);
      ctx.restore();
    }
  };

  const micColor = (mic) => {
    // Outside a duet the bars are blue like the first mic's part in one.
    if (mic === 1 && !(chart && chart.singers && chart.singers.length)) return colors.voice;
    return colors.mics[swapped && mic <= 2 ? 2 - mic : (mic - 1) % colors.mics.length];
  };

  const barColor = (i) => {
    const singer = chart.singers ? chart.singers[i] : null;
    if (!singer) return colors.bar;
    return singer === 3 ? colors.together : colors.mics[singer - 1];
  };

  // The bars, lit along their top edge; the part already sung is dimmed.
  const drawBars = (ctx, { time, from, to, x, y, barHeight }) => {
    bars.forEach(([start, end, pitch], i) => {
      if (start > to || end < from) return;
      const top = y(pitch) - barHeight / 2;
      const color = barColor(i);
      const stretch = (a, b, alpha, light) => {
        if (b <= a) return;
        ctx.fillStyle = rgba(color, alpha);
        ctx.fillRect(x(a), top, x(b) - x(a), barHeight);
        ctx.fillStyle = rgba(colors.line, light);
        ctx.fillRect(x(a), top, x(b) - x(a), barHeight * 0.35);
      };
      stretch(start, Math.min(end, time), 0.5, 0.1);
      stretch(Math.max(start, time), end, 1, 0.55);
    });
  };

  // Each mic's pitch, folded onto the bar it is singing against: a thin smooth
  // line up to a star at its tip.
  const drawTrails = (ctx, { tip, from, x, y, barHeight, dt, nowMs }) => {
    const lineWidth = Math.max(2, barHeight * 0.36);
    const tipX = x(tip);
    Object.keys(trails).forEach((mic) => {
      const color = micColor(Number(mic));
      const head = heads[mic];
      const lines = guideLines(trails[mic], from, tip);
      const newest = lines.length ? lines[lines.length - 1].at(-1) : null;
      const atTip = newest && newest[0] === tip ? newest[1] : null;

      ctx.save();
      ctx.strokeStyle = rgba(color, 1);
      ctx.lineWidth = lineWidth;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      for (const points of lines) {
        smoothPath(
          ctx,
          points.map(([t, pitch]) => [x(t), y(pitch)]),
        );
        ctx.stroke();
      }
      ctx.restore();

      // The marker rides the tip, fading in and out as singing starts and stops.
      const fadeStep = dt / GUIDE_HEAD_FADE_S;
      head.alpha = Math.max(0, Math.min(1, head.alpha + (atTip !== null ? fadeStep : -fadeStep)));
      if (atTip !== null) {
        head.y = y(atTip);
        // Stars while the tip is on a bar.
        const i = guideNoteAt(notes, tip);
        const onBar = i >= 0 && Math.abs(guideFold(atTip, notes[i][2]) - notes[i][2]) <= GUIDE_HIT_TOLERANCE;
        if (onBar && nowMs - head.starred >= GUIDE_STAR_EVERY_S * 1000) {
          head.starred = nowMs;
          const [size, rise] = [0.4 + Math.random() * 0.7, (Math.random() - 0.5) * 1.8];
          stars.push({ time: tip, pitch: atTip, color, born: nowMs, size, rise });
        }
      }
      if (head.alpha <= 0 || head.y === null) return;
      ctx.fillStyle = rgba(colors.star, head.alpha);
      starPath(ctx, tipX, head.y, barHeight * 0.9);
      ctx.fill();
    });
  };

  // Stars stay about the line where the note was hit, twinkling as they fade.
  const drawStars = (ctx, { x, y, barHeight, nowMs }) => {
    stars = stars.filter((star) => nowMs - star.born < GUIDE_STAR_LIFE_S * 1000);
    stars.forEach((star, i) => {
      const age = (nowMs - star.born) / 1000 / GUIDE_STAR_LIFE_S;
      const twinkle = 0.6 + 0.4 * Math.sin(age * 25 + i);
      ctx.fillStyle = rgba(star.size > 0.7 ? colors.star : star.color, (1 - age * age) * twinkle);
      starPath(ctx, x(star.time), y(star.pitch) + star.rise * barHeight, star.size * barHeight);
      ctx.fill();
    });
  };

  // A star of four points.
  const starPath = (ctx, x, y, radius) => {
    ctx.beginPath();
    for (let point = 0; point < 8; point += 1) {
      const reach = point % 2 ? radius * 0.35 : radius;
      const angle = (point * Math.PI) / 4;
      ctx.lineTo(x + Math.cos(angle) * reach, y + Math.sin(angle) * reach);
    }
    ctx.closePath();
  };

  // A line through points, rounded off between them.
  const smoothPath = (ctx, points) => {
    ctx.beginPath();
    if (points.length === 1) {
      ctx.moveTo(points[0][0] - 0.5, points[0][1]);
      ctx.lineTo(points[0][0] + 0.5, points[0][1]);
      return;
    }
    ctx.moveTo(points[0][0], points[0][1]);
    for (let i = 1; i < points.length - 1; i += 1) {
      const midX = (points[i][0] + points[i + 1][0]) / 2;
      const midY = (points[i][1] + points[i + 1][1]) / 2;
      ctx.quadraticCurveTo(points[i][0], points[i][1], midX, midY);
    }
    const last = points[points.length - 1];
    ctx.lineTo(last[0], last[1]);
  };

  // Where to draw a sung note: octaves aside, by the bar sounding then or near
  // it; with none, inside the lane's range.
  const placePitch = (head, note, time) => {
    const near = guideNearestNote(notes, time);
    head.shift = guideShift(note, near ? near[2] : (range.low + range.high) / 2, head.shift);
    return note + head.shift;
  };

  const loop = () => {
    try {
      draw();
    } catch (e) {
      console.log("Note guide draw failed", e);
    }
    window.requestAnimationFrame(loop);
  };

  const start = (laneCanvas, timeSource) => {
    canvas = laneCanvas;
    getTime = timeSource;
    window.requestAnimationFrame(loop);
  };

  // How far through a lyrics line the singing is, for the lyrics wipe.
  const lineProgress = (start, end, time) => guideLineProgress(notes, start, end, time);

  // The notes as [start, length, pitch], in video time and the key they are heard in;
  // the same array until one of them changes.
  const heardNotes = () => notes;

  return { start, update, onPitch, lineProgress, visible, heardNotes };
})();

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    NoteGuide,
    guideNoteAt,
    guideFold,
    guideRange,
    guideLineProgress,
    guideFreeInView,
    guideShift,
    guideNearestNote,
    guideLines,
    guideBars,
    guideLagFor,
  };
}
