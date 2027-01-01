// The lyrics on the TV, the way a karaoke box shows them: two lines at a time,
// one to the left above one to the right, each coloured in smoothly as it is
// sung, with furigana over kanji. As a line finishes, the line after next takes
// its place.
//
// Lyrics are timed word by word by the karaoke pipeline (see results.py), or
// only to the start of each line; then the sweep follows the note chart if the
// song has one, and otherwise a guess from the line's length.
//
// In a duet each singer has a colour, that of their notes and mic (duet.py). Tags
// say whose it is: all of them before the first line, then one over the words
// wherever the singer changes. Which mic takes which part is not guessed from
// the singing: mic 1 takes the first, unless swapped on a phone.

// A line counts as begun a beat before it is sung, to be read in time.
const LYRICS_LEAD_S = 0.3;
// After a break, the coming lines show this long before they are sung.
const LYRICS_PREVIEW_S = 4;
// The last line before a break stays up this long after it is sung.
const LYRICS_LINGER_S = 1;
// A silence longer than this is a break: the screen clears, and the lines
// after it start again from the top.
const LYRICS_BREAK_S = 6;
// Guessing how long a line timed only by its start takes to sing: the song's
// usual pace with some slack, but never quite up to the next line.
const LYRICS_PACE_SLACK = 1.2;
const LYRICS_GAP_SHARE = 0.92;
const LYRICS_DEFAULT_PACE_S = 0.25;
// A timed word is looked for this many letters ahead in its line at most, so
// one that is not there cannot match far along and skip the rest.
const LYRICS_WORD_SEARCH = 12;

// The dots over a line after a break go out one a second.
const LYRICS_COUNTDOWN_S = 3;
// No card for a break or an intro shorter than this.
const LYRICS_CARD_MIN_S = 2;

// Both singers of a duet, as their singer number.
const LYRICS_BOTH = 3;
// A mic's tag stays lit this long after it was last heard.
const LYRICS_HEARD_MS = 400;
// Between two tags over the same line, as a share of the screen's height.
const LYRICS_TAG_GAP = 0.01;

const lyricsInterpolate = (knots, x) => {
  if (x < knots[0][0]) return 0;
  for (let i = 1; i < knots.length; i += 1) {
    const [x0, y0] = knots[i - 1];
    const [x1, y1] = knots[i];
    if (x < x1) return y0 + ((y1 - y0) * (x - x0)) / (x1 - x0);
  }
  return knots[knots.length - 1][1];
};

// How much there is to sing in a line: its kana, or its letters.
const lyricsWeight = (line) => {
  const text = line.segments ? line.segments.map(([, kana]) => kana).join("") : line.text;
  return Math.max(1, text.replace(/\s/g, "").length);
};

// Seconds per letter over the song, going by the time between lines.
const lyricsPace = (lines) => {
  const paces = [];
  for (let i = 0; i + 1 < lines.length; i += 1) {
    if (lines[i].text) paces.push((lines[i + 1].t - lines[i].t) / lyricsWeight(lines[i]));
  }
  paces.sort((a, b) => a - b);
  return paces.length ? paces[Math.floor(paces.length / 2)] : LYRICS_DEFAULT_PACE_S;
};

// The lines to sing, each with when it ends, when it leaves the screen
// (`hide`), which of the two rows it shows in, and whether a break is before it.
const lyricsLayout = (raw) => {
  const pace = lyricsPace(raw);
  const lines = [];
  // When the last line in each row ends, since the last break.
  let rowEnds = [];
  raw.forEach((line, i) => {
    if (!line.text) return; // an empty line only marks where a break starts
    const following = raw[i + 1];
    const timed = Boolean(line.words && line.words.length);
    let end;
    let quiet; // when the singing is known to have stopped
    if (timed) {
      end = quiet = line.end ?? line.words[line.words.length - 1][1];
    } else {
      const guess = lyricsWeight(line) * pace * LYRICS_PACE_SLACK;
      const gap = following ? (following.t - line.t) * LYRICS_GAP_SHARE : Infinity;
      end = line.t + Math.min(guess, gap);
      quiet = following ? following.t : end;
    }
    const previous = lines[lines.length - 1];
    const opens = !previous || line.t - Math.max(previous.quiet, ...rowEnds) > LYRICS_BREAK_S;
    if (previous && !opens) previous.hide = line.t;
    if (opens) rowEnds = [-Infinity, -Infinity];
    // Under a line sung on over the next, the one after takes the next one's row.
    let row = opens ? 0 : 1 - previous.row;
    if (rowEnds[1 - row] < rowEnds[row]) row = 1 - row;
    rowEnds[row] = end;
    lines.push({
      ...line,
      timed,
      end,
      quiet,
      opens,
      hide: quiet + LYRICS_LINGER_S,
      row,
    });
  });
  return lines;
};

// Which line (by index) each of the two rows shows at `time`; null for none.
const lyricsRows = (lines, time) => {
  const rows = [null, null];
  let newest = -1;
  while (newest + 1 < lines.length && lines[newest + 1].t <= time + LYRICS_LEAD_S) newest += 1;
  let first = newest;
  while (first > 0 && !lines[first].opens) first -= 1;
  const next = newest + 1;
  const follows = next < lines.length && !lines[next].opens;
  const begun = (row) => {
    for (let i = newest; i >= first && i >= 0; i -= 1) if (lines[i].row === row) return i;
    return null;
  };
  const coming = (row, from) => {
    for (let i = from; i < from + 2 && i < lines.length; i += 1) {
      if (i > from && lines[i].opens) return null;
      if (lines[i].row === row) return i;
    }
    return null;
  };
  const up = newest >= 0 && time <= Math.max(lines[newest].hide, lines[newest].t);
  if (!up && !follows && next < lines.length && lines[next].t - time <= LYRICS_PREVIEW_S) {
    return [coming(0, next), coming(1, next)];
  }
  return rows.map((_, row) => {
    const i = begun(row);
    // A line still being sung when the next begins keeps its row to its end.
    if (i !== null && time < lines[i].end) return i;
    const after = follows ? coming(row, next) : null;
    if (i === newest && up && after !== next) return i;
    return up ? after : null;
  });
};

// What to show while there is nothing to sing: the song's title before its first
// line, or the seconds a break has left. Null while lines are up, or after the last.
// `start` is when the video starts, in the lyrics' time.
const lyricsCard = (lines, time, start = 0) => {
  const next = lines.findIndex((line) => line.t > time);
  if (next < 0 || !lines[next].opens) return null;
  const opening = lines[next].t - LYRICS_PREVIEW_S;
  const from = next ? lines[next - 1].hide : start;
  if (opening - from < LYRICS_CARD_MIN_S || time < from || time >= opening) return null;
  return next ? { left: Math.ceil(lines[next].t - time) } : { title: true };
};

// Seconds to a line after a break, as a number of dots; 0 for none.
const lyricsCountdown = (lines, time) => {
  const next = lines.find((line) => line.t > time);
  if (!next || !next.opens) return 0;
  const left = Math.ceil(next.t - time);
  return left <= LYRICS_COUNTDOWN_S ? left : 0;
};

// When each letter of a line is reached: [time, letters sung] points.
const lyricsKnots = (line) => {
  const length = line.text.length;
  const knots = [];
  const text = line.text.toLowerCase();
  let cursor = 0;
  let clock = -Infinity;
  for (const [start, end, word] of line.words || []) {
    const wanted = word.trim().toLowerCase();
    const at = text.indexOf(wanted, cursor);
    if (!wanted || at < 0 || at - cursor > LYRICS_WORD_SEARCH) continue;
    cursor = at + wanted.length;
    const from = Math.max(clock, start);
    clock = Math.max(from, end);
    knots.push([from, at], [clock, cursor]);
  }
  if (!knots.length) return [[line.t, 0], [line.end, length]];
  knots[knots.length - 1][1] = length; // closing punctuation goes with the last word
  return knots;
};

// The pieces a line is drawn as. Each covers the letters `from`-`to` of the
// line as written, whatever it is shown as, so one timing sweeps every mode.
const lyricsUnits = (line, mode) => {
  const length = line.text.length;
  if (mode === "romaji" && line.romaji) return lyricsRomajiUnits(line);
  if (line.segments) {
    let at = 0;
    return line.segments.map(([text, kana]) => {
      const from = at;
      at += text.length;
      const ruby = mode === "on" && kana !== text ? kana : "";
      return { text: mode === "kana" ? kana : text, ruby, from, to: at };
    });
  }
  if (mode === "kana" && line.kana) return [{ text: line.kana, ruby: "", from: 0, to: length }];
  return [...line.text.matchAll(/\s*\S+\s*/g)].map((m) => ({
    text: m[0],
    ruby: "",
    from: m.index,
    to: m.index + m[0].length,
  }));
};

// Romaji is spaced its own way, so its words are placed by how many letters of
// romaji come before each letter as written.
const lyricsRomajiUnits = (line) => {
  const words = line.romaji.match(/\S+\s*/g);
  const letters = (word) => word.trim().length;
  const total = words.reduce((sum, word) => sum + letters(word), 0);
  const segments = line.segments || [[line.text, line.text, total]];
  const spelled = segments.reduce((sum, s) => sum + s[2], 0) || 1;
  const toWritten = [[0, 0]];
  let written = 0;
  let sounded = 0;
  for (const [text, , weight] of segments) {
    written += text.length;
    sounded += weight;
    toWritten.push([(sounded * total) / spelled, written]);
  }
  let at = 0;
  return words.map((word) => {
    const from = lyricsInterpolate(toWritten, at);
    at += letters(word);
    return { text: word, ruby: "", from, to: lyricsInterpolate(toWritten, at) };
  });
};

// Who sings the line from its letter `at` on, 1-3 (see duet.py), or null: a line's
// parts are [letters and digits before it, singer] rows.
const lyricsSinger = (line, at) => {
  const before = (line.text.slice(0, Math.round(at)).match(/[\p{L}\p{N}]/gu) || []).length;
  const part = (line.parts || []).findLast(([start]) => start <= before);
  return part ? part[1] : null;
};

// The two people a song is queued for ("Ana & Ben"), or none if it is not two.
const lyricsPeople = (user) => {
  const names = (user || "").split(/\s*[&\uff06+/,\u3001]\s*|\s+and\s+/i).filter(Boolean);
  return names.length === 2 ? names : [];
};

// What each singer's tag says, by singer number: {mic, name}, or null when there
// is nothing to tell them apart by. A lone mic follows whoever holds it, so it is
// not given a part. `duet` is from LyricsManager.state.
const lyricsTags = (duet, micCount, user, together) => {
  const people = lyricsPeople(user);
  const names = duet.singers || [];
  if (micCount < 2 && !people.length && !names.length) return null;
  const tag = (part) => {
    const taker = duet.swapped ? 1 - part : part;
    return { mic: micCount < 2 ? null : taker + 1, name: people[taker] || names[part] || "" };
  };
  return { 1: tag(0), 2: tag(1), [LYRICS_BOTH]: { mic: null, name: together } };
};

// The pieces of a line where another singer takes over from the one before, in
// this line or the last: [piece, singer] rows. After a break they are named anew.
const lyricsTurns = (lines, index, units) => {
  const line = lines[index];
  const last = line.opens ? null : lines[index - 1];
  let singing = last ? lyricsSinger(last, last.text.length) : null;
  const turns = [];
  units.forEach((unit, i) => {
    const singer = lyricsSinger(line, unit.from);
    if (singer && singer !== singing) turns.push([i, singer]);
    singing = singer;
  });
  return turns;
};

// How many pixels into a line the sweep is, from where its pieces are drawn.
const lyricsSweep = (units, edges, sung) => {
  if (sung <= 0) return 0;
  for (let i = 0; i < units.length; i += 1) {
    const { from, to } = units[i];
    if (sung < to) {
      const share = Math.max(0, (sung - from) / (to - from));
      return edges[i][0] + (edges[i][1] - edges[i][0]) * share;
    }
  }
  return Infinity;
};

const LyricsDisplay = (() => {
  let getTime = () => 0;
  let song = null;
  let lines = null;
  // The version of the lyrics fetched (see LyricsManager.state), or null.
  let fetched = null;
  let mode = "off";
  let offset = 0;
  let animating = false;
  let singing = {};
  // In a duet, what its tags say (see lyricsTags); and when each mic was last heard.
  let duet = null;
  let tags = null;
  let heard = {};
  // A duet's tags, all of them, on the title card.
  const key = document.createElement("div");
  key.className = "key";
  // What each row has drawn: {line, mode, units, edges, knots, swept}.
  const drawn = [null, null];

  const overlay = () => document.getElementById("lyrics-overlay");

  const fetchLines = async () => {
    const wanted = song;
    const version = fetched;
    try {
      const response = await fetch(GanjaConfig.lyricsUrl);
      const data = response.ok ? await response.json() : null;
      if (wanted !== song || version !== fetched) return;
      lines = data ? lyricsLayout(data.lines) : null;
      render();
    } catch (e) {
      console.log("Lyrics unavailable", e);
    }
  };

  // The TV's state (see get_now_playing): the song, and how to show its lyrics.
  const update = (np) => {
    const state = np.now_playing_lyrics || null;
    const url = np.now_playing_url || null;
    if (url !== song) {
      song = url;
      lines = null;
      fetched = null;
      heard = {};
    }
    singing = { title: np.now_playing, singer: np.now_playing_user };
    mode = state ? state.mode : "off";
    offset = state ? state.offset || 0 : 0;
    duet = (state && state.duet) || null;
    labelSingers();
    const version = state ? state.version ?? "found" : null;
    if (song && state && state.status === "found" && fetched !== version) {
      fetched = version;
      fetchLines();
    }
    render();
  };

  const labelSingers = () => {
    const { together } = GanjaConfig.translations;
    const next = duet && lyricsTags(duet, Object.keys(heard).length, singing.singer, together);
    if (JSON.stringify(next) === JSON.stringify(tags)) return;
    tags = next;
    drawn.fill(null);
    key.replaceChildren(...(tags ? [1, 2, LYRICS_BOTH].map((who) => tagFor(who, true)) : []));
  };

  // A singer's tag; one without a mic or a name has only its colour.
  const tagFor = (singer, inKey) => {
    const { mic, name } = tags[singer];
    const el = document.createElement("span");
    el.className = `lyrics-tag singer-${singer}`;
    if (mic) {
      el.dataset.mic = mic;
      el.appendChild(document.createElement("i")).className = "ph ph-microphone-stage";
      const label = el.appendChild(document.createElement("span"));
      label.textContent = inKey ? GanjaConfig.translations.mics[mic - 1] : mic;
    }
    if (name) {
      const label = el.appendChild(document.createElement("span"));
      label.className = "name";
      label.textContent = name;
    }
    return el;
  };

  // A mic's newest pitch frames: that it is on, and lights its tag if it is sung into.
  const onPitch = ({ mic, frames }) => {
    const isNew = !(mic in heard);
    if (isNew) heard[mic] = -Infinity;
    if (frames.some(([, note]) => note !== null)) heard[mic] = performance.now();
    if (isNew) labelSingers();
  };

  const layer = (line, units, className) => {
    const el = document.createElement("div");
    el.className = className;
    for (const unit of units) {
      const piece = document.createElement(unit.ruby ? "ruby" : "span");
      piece.textContent = unit.text;
      const singer = lyricsSinger(line, unit.from);
      if (singer) piece.className = `singer-${singer}`;
      if (unit.ruby) piece.appendChild(document.createElement("rt")).textContent = unit.ruby;
      el.appendChild(piece);
    }
    return el;
  };

  // Draw a line into a row: once as it waits to be sung, and over that once as
  // it looks sung, which the sweep uncovers.
  const draw = (row, el, index) => {
    const line = lines[index];
    const units = lyricsUnits(line, mode);
    const waiting = layer(line, units, "lyrics-waiting");
    const sung = layer(line, units, "lyrics-sung");
    sung.setAttribute("aria-hidden", "true");
    el.style.fontSize = "";
    el.replaceChildren(waiting, sung);
    // A line is never wrapped, which no sweep could follow; a long one shrinks.
    const room = overlay().clientWidth;
    const size = parseFloat(getComputedStyle(el).fontSize);
    if (el.offsetWidth > room) el.style.fontSize = `${(size * room) / el.offsetWidth}px`;
    const left = waiting.getBoundingClientRect().left;
    const edges = [...waiting.children].map((piece) => {
      const box = piece.getBoundingClientRect();
      return [box.left - left, box.right - left];
    });
    if (tags) placeTags(el, waiting, edges, lyricsTurns(lines, index, units), room);
    drawn[row] = { line, mode, units, edges, knots: lyricsKnots(line), sung, swept: null };
  };

  // Tags over the pieces they start at. One too long for the space to the next, or
  // to the screen's edge, is cut short, after moving the last one left.
  const placeTags = (el, waiting, edges, turns, room) => {
    let limit = room - el.offsetLeft;
    turns.reverse().forEach(([i, singer], fromLast) => {
      const tag = el.appendChild(tagFor(singer, false));
      tag.style.bottom = `${waiting.offsetHeight}px`;
      const left = fromLast ? edges[i][0] : Math.min(edges[i][0], limit - tag.offsetWidth);
      tag.style.left = `${left}px`;
      tag.style.maxWidth = `${Math.max(0, limit - left)}px`;
      limit = left - window.innerHeight * LYRICS_TAG_GAP;
    });
  };

  // How many letters of a line are sung by `time`, the video's.
  const sungBy = (row, time) => {
    const { line, knots } = drawn[row];
    if (!line.timed && typeof NoteGuide !== "undefined") {
      const share = NoteGuide.lineProgress(line.t + offset, line.quiet + offset, time);
      if (share !== null) return share * line.text.length;
    }
    return lyricsInterpolate(knots, time - offset);
  };

  const sweep = (row, time) => {
    const { units, edges, sung, swept } = drawn[row];
    const x = lyricsSweep(units, edges, sungBy(row, time));
    if (x === swept) return;
    drawn[row].swept = x;
    // Reaching past the letters takes in their outlines too.
    sung.style.setProperty("--sweep", x === Infinity ? "calc(100% + 1em)" : `${x.toFixed(1)}px`);
    sung.style.visibility = x > 0 ? "visible" : "hidden";
  };

  const setText = (el, text) => {
    if (el.textContent !== text) el.textContent = text;
  };

  // The title (and a duet's key) before the song, or the time left in a break, over the dark screen.
  const renderCard = (time) => {
    const el = document.getElementById("lyrics-card");
    if (!el) return;
    const card = time === null ? null : lyricsCard(lines, time, -offset);
    el.style.display = card ? "" : "none";
    if (!card) return;
    if (!el.contains(key)) {
      el.append(document.createElement("div"), document.createElement("div"), key);
      el.children[0].className = "title";
    }
    key.style.display = tags && card.title ? "" : "none";
    for (const tag of key.children) {
      const lit = performance.now() - heard[tag.dataset.mic] < LYRICS_HEARD_MS;
      tag.classList.toggle("is-heard", lit);
    }
    const seconds = card.left % 60;
    setText(el.children[0], card.title ? singing.title : GanjaConfig.translations.interlude);
    setText(
      el.children[1],
      card.title
        ? singing.singer
        : `${Math.floor(card.left / 60)}:${String(seconds).padStart(2, "0")}`,
    );
  };

  const render = () => {
    const el = overlay();
    if (!el) return;
    const show = Boolean(mode !== "off" && lines && song);
    el.style.display = show ? "" : "none";
    if (!show) return renderCard(null);
    el.classList.toggle("is-tagged", Boolean(tags));
    const time = getTime();
    renderCard(time - offset);
    const dots = document.getElementById("lyrics-countdown");
    if (dots) setText(dots, "\u25cf".repeat(lyricsCountdown(lines, time - offset)));
    const rowEls = el.querySelectorAll(".lyrics-line");
    lyricsRows(lines, time - offset).forEach((index, row) => {
      const rowEl = rowEls[row];
      if (index === null) {
        if (drawn[row]) rowEl.replaceChildren();
        drawn[row] = null;
        return;
      }
      const line = lines[index];
      if (!drawn[row] || drawn[row].line !== line || drawn[row].mode !== mode) draw(row, rowEl, index);
      sweep(row, time);
    });
    if (!animating) {
      animating = true;
      window.requestAnimationFrame(() => {
        animating = false;
        render();
      });
    }
  };

  // Begin following a video, whose time `currentTime` gives.
  const start = (currentTime) => {
    getTime = currentTime;
    window.addEventListener("resize", () => {
      drawn.fill(null); // sizes follow the screen's
      render();
    });
  };

  return { start, update, onPitch, render };
})();

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    LyricsDisplay,
    lyricsLayout,
    lyricsRows,
    lyricsCard,
    lyricsCountdown,
    lyricsKnots,
    lyricsUnits,
    lyricsInterpolate,
    lyricsSinger,
    lyricsTags,
    lyricsTurns,
    lyricsSweep,
  };
}
