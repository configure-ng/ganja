// The song as it was sung, on the score page: every note of the melody, coloured by
// how well it was hit, the singer's line over them, and each section's match.

const ScoreGraph = (() => {
  // Room over and under the notes, in semitones.
  const MARGIN = 2;
  // Shares of a row's height, or of a lower one's for its width: the times above the
  // notes, the matches below them.
  const TIMES = 0.13;
  const MATCHES = 0.2;
  const BAR = 0.05;
  const LOWEST = 1 / 3;

  const clock = (seconds) =>
    `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;

  // The sections shared out over rows of about the same length, as [first, last + 1].
  const rowsOf = (sections, count) => {
    const start = sections[0][0];
    const length = (sections.at(-1)[1] - start) / count;
    const rows = [];
    let first = 0;
    for (let row = 1; row <= count && first < sections.length; row += 1) {
      let last = first + 1;
      const middle = (section) => (section[0] + section[1]) / 2;
      while (last < sections.length && (row === count || middle(sections[last]) < start + row * length)) last += 1;
      rows.push([first, last]);
      first = last;
    }
    return rows;
  };

  // The pitches to show: the melody's, but for a stray note at either end.
  const rangeOf = (notes) => {
    const pitches = notes.map((note) => note[2]).sort((a, b) => a - b);
    const at = (share) => pitches[Math.floor(share * (pitches.length - 1))];
    return { low: at(0.01) - MARGIN, high: at(0.99) + MARGIN };
  };

  // The font size (px) and unit at which every match fits under its section, short ones
  // too: their unit goes first.
  const fitMatches = (ctx, matches, size, font) => {
    const fits = (px, unit) => {
      ctx.font = `700 ${px}px ${font}`;
      return matches.every(({ value, room }) => ctx.measureText(`${value}${unit}`).width <= room);
    };
    if (fits(size, "%")) return [size, "%"];
    let px = size;
    while (px > size / 3 && !fits(px, "")) px *= 0.95;
    return [px, ""];
  };

  const drawRow = (canvas, song, mic, [first, last]) => {
    const scale = window.devicePixelRatio || 1;
    const [width, height] = [canvas.clientWidth, canvas.clientHeight];
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    const ctx = canvas.getContext("2d");
    ctx.scale(scale, scale);
    const style = getComputedStyle(canvas);
    const color = (name) => style.getPropertyValue(name).trim();
    const colors = {
      "is-good": color("--success"),
      "is-fair": color("--accent"),
      "is-poor": color("--danger"),
      none: color("--line"),
      text: color("--text"),
      muted: color("--muted"),
    };

    const [from, to] = [song.sections[first][0], song.sections[last - 1][1]];
    const x = (time) => ((time - from) / (to - from)) * width;
    const { low, high } = rangeOf(song.notes);
    const size = Math.min(height, width * LOWEST);
    const [top, bottom] = [size * TIMES, height - size * MATCHES];
    const y = (pitch) =>
      bottom - ((Math.min(high, Math.max(low, pitch)) - low) / (high - low)) * (bottom - top);

    const shown = song.sections.slice(first, last);
    const matches = mic.sections
      .slice(first, last)
      .map((value, i) => ({ value, room: x(shown[i][1]) - x(shown[i][0]) }))
      .filter(({ value }) => value !== null);
    const [matchSize, unit] = fitMatches(ctx, matches, size * 0.14, color("--font-display"));
    ctx.textBaseline = "middle";
    let written = -Infinity; // how far along the times go
    for (let i = first; i < last; i += 1) {
      const [start, end] = song.sections[i];
      ctx.globalAlpha = 0.35;
      ctx.fillStyle = colors.none;
      ctx.fillRect(x(start), top, x(end) - x(start), bottom - top);
      ctx.globalAlpha = 1;
      ctx.font = `500 ${size * 0.09}px ${color("--font")}`;
      ctx.fillStyle = colors.muted;
      ctx.textAlign = "left";
      const timeEnd = x(start) + ctx.measureText(clock(start)).width;
      if (x(start) > written && timeEnd <= width) {
        ctx.fillText(clock(start), x(start), top / 2);
        written = timeEnd + size * 0.03;
      }
      const value = mic.sections[i];
      if (value === null) continue;
      ctx.textAlign = "center";
      ctx.font = `700 ${matchSize}px ${color("--font-display")}`;
      ctx.fillStyle = colors[matchGrade(value)];
      ctx.fillText(`${value}${unit}`, x((start + end) / 2), bottom + (size * MATCHES) / 2);
    }

    const thickness = Math.max(3, size * BAR);
    song.notes.forEach(([start, length, pitch], i) => {
      if (start + length < from || start > to) return;
      const hit = mic.hits[i];
      ctx.fillStyle = hit === null ? colors.none : colors[matchGrade(hit)];
      ctx.fillRect(x(start), y(pitch) - thickness / 2, Math.max(1.5, x(start + length) - x(start) - 1), thickness);
    });

    // In a duet the line is the singer's colour, as it was in the note guide.
    ctx.strokeStyle = color("--singer") || colors.text;
    ctx.globalAlpha = 0.8;
    ctx.lineWidth = Math.max(1, size * 0.008);
    ctx.lineJoin = "round";
    ctx.beginPath();
    let previous = null;
    for (const [time, note] of mic.line) {
      if (note !== null && time >= from && time <= to) {
        // A leap to another octave of the melody is a new line, not a stroke up the graph.
        const isJoined = previous !== null && Math.abs(note - previous) < 6;
        ctx[isJoined ? "lineTo" : "moveTo"](x(time), y(note));
      }
      previous = note;
    }
    ctx.stroke();
    ctx.globalAlpha = 1;
  };

  // Draws a mic's singing of the song in `count` rows, each a canvas in $place,
  // which must be on screen to have a size.
  const draw = ($place, song, mic, count) => {
    // All in place first: each takes room from the others.
    const rows = rowsOf(song.sections, count).map((row) => [
      $("<canvas>").addClass("score-graph").appendTo($place)[0],
      row,
    ]);
    rows.forEach(([canvas, row]) => drawRow(canvas, song, mic, row));
  };

  return { draw, rowsOf };
})();

// Test exports; `module` is not defined in the browser.
if (typeof module !== "undefined" && module.exports) module.exports = { ScoreGraph };
