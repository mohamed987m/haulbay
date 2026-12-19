// Chromium only (Manifest V3 service worker): the package's start file. See
// a platform-specific spot. Firefox loads the same scripts
// from its manifest's background.scripts; the two lists stay equal (a test).
browser.browserAction ??= browser.action;
importScripts(
  "js/state.js",
  "js/streams.js",
  "js/files.js",
  "js/candidates.js",
  "js/subtitles.js",
  "js/commands.js",
  "js/takeover.js",
  "js/main.js");
