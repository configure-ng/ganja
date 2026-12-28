// The note guide: the melody as bars scrolling toward a "now" line across the
// top of the TV, each mic's pitch drawn over them as it is sung, and the bars
// filling in where a singer hits them. In a duet the bars have the colour of the
// singer they are for, which is also that of the mic taking their part: the one
// with their number, or with the parts swapped the other.
//
// Bars come from the song's note chart (made with the chart add-on); without
// one, the lane still draws each singer's pitch. The chart is in the time of
// the recording it was made from, so the lyrics' offset places it on the video.

// The lane shows this much of the song: a little just sung, more to come.
const GUIDE_PAST_S = 1.5;
const GUIDE_FUTURE_S = 4.5;
// The lane spans the song's range plus this margin, in semitones.
const GUIDE_MARGIN = 2;
// Without a chart, a range a singing voice sits in.
const GUIDE_DEFAULT_RANGE = { low: 52, high: 76 };
// A sung note within this of a bar, octaves aside, hits it.
const GUIDE_HIT_TOLERANCE = 1.0;
// Pitch frames are kept this long, enough to cross the visible past.
const GUIDE_TRAIL_S = 3;
// Without a chart, the lane shows only while someone has sung this recently.
const GUIDE_IDLE_S = 3;
// The least a bar's thickness may be, as a share of the lane's height.
const GUIDE_BAR_SHARE = 0.11;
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
// Hit moments closer than this fill a bar as one stretch, not as specks.
const GUIDE_HIT_JOIN_S = 0.15;
// A bar counts as sung through once this share of it was hit.
const GUIDE_FULL_HIT = 0.75;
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
// Sparks given off while a bar is being hit.
const GUIDE_SPARK_LIFE_S = 0.55;
const GUIDE_SPARK_EVERY_S = 0.06;
const GUIDE_SPARKS_MAX = 90;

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
  return { low: at(0.03) - GUIDE_MARGIN, high: at(0.97) + GUIDE_MARGIN };
};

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

// The moments a bar was hit, [time...], as stretches [start, end] to fill.
const guideHitSpans = (times) => {
  const sorted = [...times].sort((a, b) => a - b);
  const spans = [];
  for (const t of sorted) {
    const last = spans[spans.length - 1];
    if (last && t - last[1] <= GUIDE_HIT_JOIN_S) last[1] = t;
    else spans.push([t, t]);
  }
  return spans;
};

const NoteGuide = (() => {
  let canvas = null;
  let getTime = () => 0;
  let song = null;
  let fetched = false;
  // The chart in the recording's time: notes as [start, length, pitch], in a duet
  // the singer of each (see duet.py), and free sections as [start, end].
  let chart = null;
  let notes = []; // in video time, transposed: what is drawn
  let free = []; // in video time
  let offset = 0;
  let semitones = 0;
  let enabled = true;
  let status = null;
  let swapped = false; // the mics of a duet take each other's part
  let range = { ...GUIDE_DEFAULT_RANGE };
  // Per mic: [[time, pitch to draw or null]] on the video's clock, and per
  // chart note the times it was hit.
  let trails = {};
  let hits = new Map();
  let lastSung = -Infinity;
  // Recent arrival delays of pitch frames, and how far behind "now" the sung
  // line is drawn (null until measured).
  let delays = [];
  let lag = null;
  // Per mic: the marker at the line's tip, and when it last gave off sparks.
  let heads = {};
  let sparks = [];
  let colors = null;
  let lastFrame = null;

  const reset = () => {
    trails = {};
    hits = new Map();
    heads = {};
    sparks = [];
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
      hits = new Map();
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
    delays.push(getTime() - data.frames[data.frames.length - 1][0]);
    if (delays.length > GUIDE_LAG_SAMPLES) delays.shift();
    const target = guideLagFor(delays);
    if (lag === null || Math.abs(target - lag) > GUIDE_LAG_JUMP_S) lag = target;
    else lag += (target - lag) * GUIDE_LAG_EASE;

    const trail = (trails[data.mic] = trails[data.mic] || []);
    heads[data.mic] = heads[data.mic] || { y: null, alpha: 0, sparked: -Infinity, shift: 0 };
    for (const [time, note] of data.frames) {
      // Kept in time order: a frame stamped before the last (the song clock
      // corrected) goes in its place.
      let at = trail.length;
      while (at > 0 && trail[at - 1][0] > time) at -= 1;
      trail.splice(at, 0, [time, note === null ? null : placePitch(heads[data.mic], note, time)]);
      if (note === null) continue;
      lastSung = Math.max(lastSung, time);
      const i = guideNoteAt(notes, time);
      if (i >= 0 && Math.abs(guideFold(note, notes[i][2]) - notes[i][2]) <= GUIDE_HIT_TOLERANCE) {
        if (!hits.has(i)) hits.set(i, []);
        hits.get(i).push(time);
      }
    }
    const cutoff = trail[trail.length - 1][0] - GUIDE_TRAIL_S;
    while (trail.length && trail[0][0] < cutoff) trail.shift();
  };

  const spark = (pitch, time) => {
    if (sparks.length >= GUIDE_SPARKS_MAX) sparks.shift();
    const angle = Math.PI * (0.55 + Math.random() * 0.9); // up and back, away from the bars
    const speed = 0.4 + Math.random() * 0.6;
    sparks.push({
      pitch,
      time,
      born: performance.now(),
      dx: Math.cos(angle) * speed,
      dy: -Math.abs(Math.sin(angle)) * speed,
    });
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
      hit: get("--note-hit"),
      now: get("--note-now"),
      shade: get("--note-shade"),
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

    const span = GUIDE_PAST_S + GUIDE_FUTURE_S;
    const nowX = (GUIDE_PAST_S / span) * width;
    const x = (t) => nowX + ((t - time) / span) * width;
    // A little room above and below, so bars at the edges are not cut off.
    const pad = height * 0.08;
    const inner = height - 2 * pad;
    const rows = range.high - range.low + 1;
    const rowHeight = inner / rows;
    const clamp = (pitch) => Math.min(range.high, Math.max(range.low, pitch));
    // The centre of a pitch's row.
    const y = (pitch) => pad + inner - (clamp(pitch) - range.low + 0.5) * rowHeight;
    // Bars thick enough to read from the sofa; neighbouring notes may overlap.
    const barHeight = Math.max(rowHeight * 0.9, height * GUIDE_BAR_SHARE);
    const from = time - GUIDE_PAST_S;
    const to = time + GUIDE_FUTURE_S;
    // Singing is drawn up to here: just behind "now", where it has arrived.
    const tip = time - (lag || 0);

    drawStaff(ctx, width, y);
    // The part already sung is shaded, so the eye goes to what is coming.
    const shade = ctx.createLinearGradient(0, 0, 0, height);
    shade.addColorStop(0, rgba(colors.shade, 0));
    shade.addColorStop(0.15, rgba(colors.shade, 0.3));
    shade.addColorStop(0.85, rgba(colors.shade, 0.3));
    shade.addColorStop(1, rgba(colors.shade, 0));
    ctx.fillStyle = shade;
    ctx.fillRect(0, 0, nowX, height);

    drawFreeSections(ctx, { from, to, x, height, pad });
    drawBars(ctx, { time, tip, from, to, x, y, span, width, barHeight });
    drawNowLine(ctx, nowX, height);
    drawTrails(ctx, { tip, from, x, y, barHeight, dt, nowMs });
    drawSparks(ctx, { x, y, barHeight, nowMs });
    fadeEdges(ctx, width, height);
  };

  // Faint lines across the lane, a stronger one at each C, like a stave. Bars
  // sit on the recording's own tuning, so the lines are shifted to match.
  const drawStaff = (ctx, width, y) => {
    ctx.lineWidth = 1;
    const tuning = notes.length ? notes[0][2] - Math.round(notes[0][2]) : 0;
    for (let pitch = Math.ceil(range.low - tuning); pitch + tuning <= range.high; pitch += 1) {
      const isC = pitch % 12 === 0;
      if (!isC && pitch % 2 !== 0) continue;
      ctx.strokeStyle = rgba(colors.bar, isC ? 0.12 : 0.05);
      ctx.beginPath();
      ctx.moveTo(0, Math.round(y(pitch + tuning)) + 0.5);
      ctx.lineTo(width, Math.round(y(pitch + tuning)) + 0.5);
      ctx.stroke();
    }
  };

  // A free section: a panel across the lane, its label kept in the middle of
  // what shows of it.
  const drawFreeSections = (ctx, { from, to, x, height, pad }) => {
    for (const [start, end] of guideFreeInView(free, from, to)) {
      const [left, right] = [x(start), x(end)];
      ctx.save();
      roundRect(ctx, left, pad, right - left, height - 2 * pad, height * 0.08);
      ctx.fillStyle = rgba(colors.bar, 0.1);
      ctx.fill();
      ctx.strokeStyle = rgba(colors.bar, 0.35);
      ctx.lineWidth = 1.5;
      ctx.stroke();
      ctx.clip();
      ctx.font = `700 ${Math.round(height * GUIDE_LABEL_SHARE)}px ${colors.font}`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillStyle = rgba(colors.bar, 0.95);
      ctx.fillText(GanjaConfig.translations.freeSection, (left + right) / 2, height / 2);
      ctx.restore();
    }
  };

  const micColor = (mic) =>
    colors.mics[swapped && mic <= 2 ? 2 - mic : (mic - 1) % colors.mics.length];

  const barColor = (i) => {
    const singer = chart.singers ? chart.singers[i] : null;
    if (!singer) return colors.bar;
    return singer === 3 ? colors.together : colors.mics[singer - 1];
  };

  const drawBars = (ctx, { time, tip, from, to, x, y, span, width, barHeight }) => {
    notes.forEach(([start, length, pitch], i) => {
      if (start > to || start + length < from) return;
      const top = y(pitch) - barHeight / 2;
      const left = x(start);
      const barWidth = Math.max(barHeight / 2, (length / span) * width - 3);
      const radius = barHeight / 2;
      const color = barColor(i);
      const passed = start + length < time;
      const current = start <= time && time < start + length;
      // Hits show as the line's tip reaches them, not before.
      const noteHits = (hits.get(i) || []).filter((t) => t <= tip);
      const spans = guideHitSpans(noteHits);
      const hitShare = spans.reduce((sum, [a, b]) => sum + (b - a + GUIDE_HIT_JOIN_S / 2), 0) / length;

      // The bar: a soft top-to-bottom sheen, brightest while it is sung.
      const alpha = passed ? 0.28 : current ? 1 : 0.85;
      const body = ctx.createLinearGradient(0, top, 0, top + barHeight);
      body.addColorStop(0, rgba(color, alpha));
      body.addColorStop(1, rgba(color, alpha * 0.62));
      ctx.save();
      if (current) {
        ctx.shadowColor = rgba(color, 0.6);
        ctx.shadowBlur = barHeight * 0.6;
      }
      roundRect(ctx, left, top, barWidth, barHeight, radius);
      ctx.fillStyle = body;
      ctx.fill();
      ctx.restore();

      // Where it was hit, filled gold, in stretches rather than specks.
      if (spans.length) {
        ctx.save();
        roundRect(ctx, left, top, barWidth, barHeight, radius);
        ctx.clip();
        const gold = ctx.createLinearGradient(0, top, 0, top + barHeight);
        gold.addColorStop(0, rgba(colors.hit, 1));
        gold.addColorStop(1, rgba(colors.hit, 0.75));
        ctx.fillStyle = gold;
        const pad = GUIDE_HIT_JOIN_S / 2;
        for (const [a, b] of spans) {
          const hitLeft = Math.max(left, x(a - pad));
          const hitRight = Math.min(left + barWidth, x(Math.min(b + pad, tip)));
          if (hitRight > hitLeft) ctx.fillRect(hitLeft, top, hitRight - hitLeft, barHeight);
        }
        ctx.restore();
      }

      // A thin gloss along the top edge, and a gold rim on a bar sung through.
      ctx.save();
      roundRect(ctx, left + 1, top + 1, barWidth - 2, barHeight - 2, radius - 1);
      ctx.lineWidth = 1.5;
      if (passed && hitShare >= GUIDE_FULL_HIT) {
        ctx.strokeStyle = rgba(colors.hit, 0.95);
        ctx.shadowColor = rgba(colors.hit, 0.8);
        ctx.shadowBlur = barHeight * 0.5;
      } else {
        ctx.strokeStyle = rgba(color, passed ? 0.15 : 0.45);
      }
      ctx.stroke();
      ctx.restore();
    });
  };

  // The "now" line: a soft glow with a bright core, fading at its ends.
  const drawNowLine = (ctx, nowX, height) => {
    const line = ctx.createLinearGradient(0, 0, 0, height);
    line.addColorStop(0, rgba(colors.now, 0));
    line.addColorStop(0.15, rgba(colors.now, 0.95));
    line.addColorStop(0.85, rgba(colors.now, 0.95));
    line.addColorStop(1, rgba(colors.now, 0));
    ctx.save();
    ctx.shadowColor = rgba(colors.now, 0.9);
    ctx.shadowBlur = 12;
    ctx.fillStyle = line;
    ctx.fillRect(nowX - 1.5, 0, 3, height);
    ctx.restore();
  };

  // Each mic's pitch, folded onto the bar it is singing against: a smooth line
  // fading into the past, up to a glowing marker at its tip.
  const drawTrails = (ctx, { tip, from, x, y, barHeight, dt, nowMs }) => {
    const lineWidth = Math.max(3, barHeight * 0.28);
    const tipX = x(tip);
    Object.keys(trails).forEach((mic) => {
      const color = micColor(Number(mic));
      const head = heads[mic];
      const lines = guideLines(trails[mic], from, tip);
      const newest = lines.length ? lines[lines.length - 1].at(-1) : null;
      const atTip = newest && newest[0] === tip ? newest[1] : null;

      ctx.save();
      const fade = ctx.createLinearGradient(x(from), 0, tipX, 0);
      fade.addColorStop(0, rgba(color, 0));
      fade.addColorStop(0.6, rgba(color, 0.75));
      fade.addColorStop(1, rgba(color, 1));
      ctx.strokeStyle = fade;
      ctx.lineWidth = lineWidth;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      ctx.shadowColor = rgba(color, 0.8);
      ctx.shadowBlur = lineWidth * 1.5;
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
        // Sparks while the tip is on a bar.
        const i = guideNoteAt(notes, tip);
        const onBar = i >= 0 && Math.abs(guideFold(atTip, notes[i][2]) - notes[i][2]) <= GUIDE_HIT_TOLERANCE;
        if (onBar && nowMs - head.sparked >= GUIDE_SPARK_EVERY_S * 1000) {
          head.sparked = nowMs;
          spark(notes[i][2], tip);
        }
      }
      if (head.alpha <= 0 || head.y === null) return;
      const radius = Math.max(6, barHeight * 0.5);
      ctx.save();
      ctx.globalAlpha = head.alpha;
      const glow = ctx.createRadialGradient(tipX, head.y, 0, tipX, head.y, radius * 2.6);
      glow.addColorStop(0, rgba(color, 0.55));
      glow.addColorStop(1, rgba(color, 0));
      ctx.fillStyle = glow;
      ctx.fillRect(tipX - radius * 2.6, head.y - radius * 2.6, radius * 5.2, radius * 5.2);
      ctx.beginPath();
      ctx.arc(tipX, head.y, radius, 0, 2 * Math.PI);
      ctx.fillStyle = rgba(color, 1);
      ctx.fill();
      ctx.lineWidth = Math.max(1.5, radius * 0.22);
      ctx.strokeStyle = rgba(colors.bar, 0.9);
      ctx.stroke();
      ctx.restore();
    });
  };

  // Sparks drift up and back from where the note was hit, fading as they go.
  const drawSparks = (ctx, { x, y, barHeight, nowMs }) => {
    sparks = sparks.filter((s) => (nowMs - s.born) / 1000 < GUIDE_SPARK_LIFE_S);
    if (!sparks.length) return;
    ctx.save();
    ctx.shadowColor = rgba(colors.hit, 1);
    ctx.shadowBlur = 8;
    for (const s of sparks) {
      const age = (nowMs - s.born) / 1000 / GUIDE_SPARK_LIFE_S;
      const travel = age * barHeight * 2.2;
      const px = x(s.time) + s.dx * travel;
      const py = y(s.pitch) + s.dy * travel;
      ctx.fillStyle = rgba(colors.hit, (1 - age) * 0.95);
      ctx.beginPath();
      ctx.arc(px, py, Math.max(1.5, barHeight * 0.09 * (1 - age * 0.6)), 0, 2 * Math.PI);
      ctx.fill();
    }
    ctx.restore();
  };

  // The lane's ends fade out rather than cut bars off sharply.
  const fadeEdges = (ctx, width, height) => {
    ctx.save();
    ctx.globalCompositeOperation = "destination-out";
    const edge = (x0, x1) => {
      const g = ctx.createLinearGradient(x0, 0, x1, 0);
      g.addColorStop(0, "rgba(0, 0, 0, 1)");
      g.addColorStop(1, "rgba(0, 0, 0, 0)");
      ctx.fillStyle = g;
      ctx.fillRect(Math.min(x0, x1), 0, Math.abs(x1 - x0), height);
    };
    edge(0, width * 0.05);
    edge(width, width * 0.92);
    ctx.restore();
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

  const roundRect = (ctx, x, y, w, h, r) => {
    const radius = Math.max(0, Math.min(r, w / 2, h / 2));
    ctx.beginPath();
    ctx.moveTo(x + radius, y);
    ctx.arcTo(x + w, y, x + w, y + h, radius);
    ctx.arcTo(x + w, y + h, x, y + h, radius);
    ctx.arcTo(x, y + h, x, y, radius);
    ctx.arcTo(x, y, x + w, y, radius);
    ctx.closePath();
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

  return { start, update, onPitch, lineProgress, visible };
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
    guideHitSpans,
    guideLagFor,
  };
}
