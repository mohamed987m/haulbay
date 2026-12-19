/* Chromium only (a platform-specific spot): the one-time notice, opened
 * once on install. Allow is kept by the background; Not now closes it. */

"use strict";

const answer = document.getElementById("answer");
document.getElementById("allow").addEventListener("click", () => {
  browser.runtime.sendMessage({ type: "sg:consent" }).then((res) => {
    answer.textContent = res && res.ok
      ? "Allowed. Reload the page with the video."
      : "Haulbay could not keep this. Use Allow in the Haulbay button in the toolbar.";
  }, () => {
    answer.textContent = "Haulbay could not keep this. Use Allow in the Haulbay button in the toolbar.";
  });
});
document.getElementById("later").addEventListener("click", () => window.close());
