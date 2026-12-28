import { defineConfig } from "vitest/config";

// The first-party JS files are spa-navigation.js, splash.js, note-guide.js, lyrics-display.js and song-mix.js, so coverage is scoped to them.
// Vendored files are excluded by the include list, not an omission list, so
// a re-vendor cannot silently enter the coverage denominator.
export default defineConfig({
  test: {
    environment: "jsdom",
    include: ["tests/js/**/*.test.js"],
    coverage: {
      provider: "v8",
      include: [
        "ganja/static/spa-navigation.js",
        "ganja/static/js/splash.js",
        "ganja/static/js/note-guide.js",
        "ganja/static/js/lyrics-display.js",
        "ganja/static/js/song-mix.js",
      ],
      reporter: ["text", "html"],
      reportsDirectory: "coverage/js",
    },
  },
});
