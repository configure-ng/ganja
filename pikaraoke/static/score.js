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

// Long enough to read the analysis and hear the applause out.
const SCORE_SHOWN_MS = 9000;

// One mic's column: its qualities as bars, and what was heard. The name is only
// needed to tell mics apart, so a lone singer's is left out.
function renderMic(mic, isDuet) {
  const $mic = $("<div>").addClass("score-mic");
  if (isDuet) {
    $("<div>")
      .addClass("has-text-weight-bold mb-2")
      .text(`${mic.name}: ${formatScore(mic.score)}`)
      .appendTo($mic);
  }
  mic.qualities.forEach(({ label, value }) => {
    $("<div>")
      .addClass("score-quality")
      .append(
        $("<span>").text(label),
        $("<progress>").addClass("progress is-success is-small mb-0").attr({ value, max: 100 }),
        $("<span>").addClass("has-text-right").text(value)
      )
      .appendTo($mic);
  });
  $("<div>").addClass("mt-2").text(mic.facts.join("   \u00b7   ")).appendTo($mic);
  return $mic;
}

async function showFinalScoreWithAudio(result, scoreValue, scoreData, applauseElement) {
  $("#score-number-text").text(formatScore(scoreValue));
  $("#score-review-text").text(scoreData.review);
  $("#score-record-text").text(result.record);
  const heard = result.mics.filter((mic) => mic.qualities.length);
  $("#score-mics").append(heard.map((mic) => renderMic(mic, result.mics.length > 1)));
  launchFireworkShow(scoreValue);
  // The song's end report waits behind this, so it is timed by the clock: the
  // applause (under 8s) may be blocked or never finish.
  applauseElement.play().catch((e) => console.log("Applause blocked", e));
  return new Promise((resolve) => setTimeout(resolve, SCORE_SHOWN_MS));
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

// result: the server's scores, {mics: [{name, score, qualities, facts}], combined,
// record}. A duet shows the combined score, with each mic's own beneath it.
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
      const r = await fetch(PikaraokeConfig.scorePhrasesUrl);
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
  $("#score-mics").empty();
  $("#score").hide();
}
