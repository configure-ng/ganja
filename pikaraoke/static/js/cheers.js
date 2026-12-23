// Cheers from the phones, floating up the TV. Loaded by the splash screen.

const CHEER_ICONS = {
  applause: ["ph-hands-clapping", "has-text-warning"],
  heart: ["ph-heart", "has-text-danger"],
  fire: ["ph-fire", "has-text-warning"],
  star: ["ph-star", "has-text-info"],
};
// Under the song, not over it.
const CHEER_VOLUME = 0.25;
let cheerSound = null;

const showCheer = (kind) => {
  if (!CHEER_ICONS[kind]) return;
  const [icon, colour] = CHEER_ICONS[kind];
  $("<i>")
    .addClass(`ph ${icon} ${colour} cheer`)
    // Up the sides, clear of the lyrics and the notes.
    .css("left", `${(Math.random() < 0.5 ? 0 : 94) + Math.random() * 1.5}%`)
    .on("animationend", (e) => e.currentTarget.remove())
    .appendTo("#cheers");
  if (kind !== "applause") return;
  // One round of applause at a time, however many are clapping.
  cheerSound ??= new Audio(withBasePath("/static/sounds/applause-l.mp3"));
  if (!cheerSound.paused) return;
  cheerSound.volume = CHEER_VOLUME;
  cheerSound.play().catch((e) => console.log("Applause blocked", e));
};
