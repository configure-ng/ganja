// How well each mic sings the section of the song at hand, and sang those before:
// a figure and a row of blocks over the note guide. Loaded by the splash screen.

// How a match (0-100) reads at a glance, here and on the score page.
const MATCH_GOOD = 80;
const MATCH_FAIR = 50;
const matchGrade = (value) => {
  if (value >= MATCH_GOOD) return "is-good";
  return value >= MATCH_FAIR ? "is-fair" : "is-poor";
};

const SectionMatch = (() => {
  let song = null;
  let isShown = true;

  const clear = () => $("#section-match").empty();

  // One mic's row: its number with two (in the colour of its part of a duet), its match now, and a block per section.
  const row = ({ number, part, sections }, count, isDuet) => {
    const now = sections.findLast((value) => value !== null);
    const $blocks = $("<span>").addClass("match-blocks");
    for (let i = 0; i < count; i += 1) {
      const value = sections[i] ?? null;
      const $block = $("<i>").appendTo($blocks);
      if (value !== null) $("<b>").addClass(matchGrade(value)).css("height", `${Math.max(8, value)}%`).appendTo($block);
    }
    return $("<div>")
      .addClass("match-mic")
      .append(
        isDuet ? $("<span>").addClass("match-name").addClass(part ? `singer-${part}` : "").text(number) : "",
        $("<strong>").text(now === undefined ? "" : `${now}%`),
        $blocks,
      );
  };

  return {
    // From each now_playing update: a new song starts afresh.
    update(np) {
      const playing = np.now_playing_url || null;
      isShown = np.note_guide !== false;
      if (playing !== song || !isShown) clear();
      song = playing;
    },

    // From the server, each second of singing: {count, mics: [{number, part, sections}]},
    // with the match (0-100) of each section begun; null where a mic has no notes.
    onMatch({ count, mics }) {
      if (!song || !isShown) return;
      clear().append(mics.map((mic) => row(mic, count, mics.length > 1)));
    },
  };
})();

// Test exports; `module` is not defined in the browser.
if (typeof module !== "undefined" && module.exports) module.exports = { SectionMatch, matchGrade };
