function getScoreData(scoreValue) {
  function randomPhrase(phrases) {
    return phrases[Math.floor(Math.random() * phrases.length)];
  }

  if (scoreValue < 30) {
    return { applause: "applause-l.mp3", review: randomPhrase(scoreReviews.low) };
  } else if (scoreValue < 60) {
    return { applause: "applause-m.mp3", review: randomPhrase(scoreReviews.mid) };
  } else {
    return { applause: "applause-h.mp3", review: randomPhrase(scoreReviews.high) };
  }
}

const formatScore = (value) => String(value).padStart(2, "0");

// Long enough to read the analysis and hear the applause out; longer with the whole
// song to look over.
const SCORE_SHOWN_MS = 9000;
const SCORE_SONG_SHOWN_MS = 20000;

// Whose of a duet it is, in the colour of their part, as over the lyrics.
function nameTag(mic) {
  return $("<span>").addClass("score-name").addClass(mic.part ? `singer-${mic.part}` : "").text(mic.name);
}

// One mic's qualities, as bars. The name is only needed to tell mics apart, so a
// lone singer's is left out.
function renderMic(mic, isDuet) {
  const $mic = $("<div>").addClass("score-mic");
  if (isDuet) {
    $("<div>")
      .addClass("score-singer")
      .append(nameTag(mic), $("<strong>").text(formatScore(mic.score)))
      .appendTo($mic);
  }
  mic.qualities.forEach(({ label, value }) => {
    $("<div>")
      .addClass("score-quality")
      .append(
        $("<span>").text(label),
        $("<progress>").addClass("progress").attr({ value, max: 100 }),
        $("<span>").text(value)
      )
      .appendTo($mic);
  });
  return $mic;
}

// What was heard of one mic, and what to make of it.
function renderAdvice(mic, isDuet) {
  return $("<div>")
    .addClass("score-advice")
    .append(
      isDuet ? nameTag(mic) : "",
      $("<ul>").append(mic.advice.map((line) => $("<li>").text(line))),
      $("<p>").append(mic.facts.map((fact) => $("<span>").text(fact)))
    );
}

async function showFinalScoreWithAudio(result, scoreValue, scoreData, applauseElement) {
  $("#score-number-text").text(formatScore(scoreValue));
  $("#score-review-text").text(scoreData.review);
  $("#score-record-text").text(result.record);
  $("#score-save-text").toggle(Boolean(result.can_save));
  const heard = result.mics.filter((mic) => mic.qualities.length);
  const isDuet = result.mics.length > 1;
  $("#score-mics").append(heard.map((mic) => renderMic(mic, isDuet)));
  $("#score-advice").append(heard.map((mic) => renderAdvice(mic, isDuet)));
  // There is no room for the songs of more than two.
  const hasSong = Boolean(result.song) && (heard.length === 1 || heard.length === 2);
  $("#score-content").toggleClass("has-song", hasSong);
  if (hasSong) {
    // One singer's song in two rows; of several, a row each.
    const graphs = heard.map((mic) => [
      $("<div>")
        .addClass("score-sung")
        .addClass(mic.part ? `singer-${mic.part}` : "")
        .append(isDuet ? nameTag(mic) : "")
        .appendTo("#score-song"),
      mic,
    ]);
    graphs.forEach(([$place, mic]) => ScoreGraph.draw($place, result.song, mic, isDuet ? 1 : 2));
  }
  launchFireworkShow(scoreValue);
  // The song's end report waits behind this, so it is timed by the clock: the
  // applause (under 8s) may be blocked or never finish.
  applauseElement.play().catch((e) => console.log("Applause blocked", e));
  return new Promise((resolve) => setTimeout(resolve, hasSong ? SCORE_SONG_SHOWN_MS : SCORE_SHOWN_MS));
}

async function rotateScore(scoreTextElement, duration) {
  const interval = 100;
  const startTime = performance.now();

  while (true) {
    const elapsed = performance.now() - startTime;

    if (elapsed >= duration) break;

    const randomScore = String(Math.floor(Math.random() * 99) + 1).padStart(
      2,
      "0"
    );
    scoreTextElement.text(randomScore);

    const nextUpdate = interval - (performance.now() - (startTime + elapsed));
    await new Promise((resolve) =>
      setTimeout(resolve, Math.max(0, nextUpdate))
    );
  }
}

// Takes the score screen down before its time; does nothing when it is not up.
let dismissScore = () => {};

// result: the server's scores, {mics: [{name, part, score, qualities, facts, advice}],
// combined, record, song}. A duet shows the combined score, with each mic's own
// beneath it. song, of one with a note chart, is drawn as it was sung.
async function startScore(staticPath, result) {
  let isDismissed = false;
  const dismissed = new Promise((resolve) => {
    dismissScore = () => {
      isDismissed = true;
      resolve();
    };
  });
  const scoreValue = result.combined ?? result.mics[0].score;
  const drums = new Audio(staticPath + "sounds/score-drums.mp3");
  let applause = null;

  const show = async () => {
    try {
      const r = await fetch(GanjaConfig.scorePhrasesUrl);
      scoreReviews = await r.json();
    } catch (_e) {
      // Network failure: keep the last successfully fetched phrases
    }
    if (isDismissed) return;
    const scoreData = getScoreData(scoreValue);
    // Pre-create applause audio NOW to capture the user activation window
    // Mobile Safari only allows audio.play() within a brief window after user events
    applause = new Audio(staticPath + "sounds/" + scoreData.applause);

    $("#score").show();
    drums.volume = 0.3;
    drums.play().catch((e) => console.log("Drums blocked", e));
    const drumDuration = 4100;

    await rotateScore($("#score-number-text"), drumDuration);
    if (isDismissed) return;
    await showFinalScoreWithAudio(result, scoreValue, scoreData, applause);
  };

  await Promise.race([show(), dismissed]);
  drums.pause();
  applause?.pause();
  $("#score-review-text, #score-record-text").text("");
  $("#score-save-text").hide();
  $("#score-mics, #score-song, #score-advice").empty();
  $("#score-content").removeClass("has-song");
  $("#score").hide();
}
