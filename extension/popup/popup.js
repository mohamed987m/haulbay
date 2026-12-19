"use strict";

const els = {
  status: document.getElementById("app-status"),
  streams: document.getElementById("streams"),
  hint: document.getElementById("hint"),
  openApp: document.getElementById("open-app"),
  diagnostics: document.getElementById("diagnostics"),
  diagnosticsText: document.getElementById("diagnostics-text"),
};

const REPLY_TIMEOUT = 2800;

// how to start the app, in words (no install
// address exists yet)
const START_WORDS = "Haulbay app not connected. Start Haulbay from your applications " +
  "menu (on Windows, the Start menu).";

// the browser found no connection naming this
// add-on (Chromium's and Firefox's own words), which no start of the app fixes
const NOT_SET_UP_WORDS = "Haulbay is not set up for this browser yet. Update or reinstall " +
  "Haulbay, then restart the browser.";
function notSetUp(d) {
  return /native messaging host not found|no such native application|native messaging host is forbidden|permission to use native application/i
    .test(String((d && d.reason) || ""));
}

// 0.4.0: the app's size answer, marked as an estimate (the same marks and
// hover texts as the app's rows: hls/size ROUGH 1, SAMPLED 2, MEASURED 3)
const SIZE_EXACT_LATER = "The exact size is known when the download finishes.";
const SIZE_TIPS = {
  1: "Rough estimate from the bit rate the stream advertises; a better one " +
     "replaces it when the download starts. " + SIZE_EXACT_LATER,
  2: "Estimated from a few sampled parts; it gets better while the download runs. " +
     SIZE_EXACT_LATER,
  3: "Within 2 % of the download size, from the parts downloaded and sampled. " +
     SIZE_EXACT_LATER,
};
const PLAIN_FILE = "This page plays a plain video file, but too little of it was seen to offer it. " +
  "Play the video, then open this again.";
const UPDATE_FOR_FILES = "Update Haulbay to download this file.";

function approxSize(bytes) {
  let value = Number(bytes) || 0;
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  let text = unit === 0 ? String(Math.floor(value))
    : (value >= 100 ? value.toFixed(0) : value.toFixed(1));
  if (text.endsWith(".0")) text = text.slice(0, -2);
  return `~${text} ${units[unit]}`;
}

// "~X MiB" with its hover, "..." while the app measures, "" without an answer
function sizeLabel(size) {
  if (!size || size.state === "none") return { text: "", tip: "" };
  if (size.state !== "done") return { text: "...", tip: "Haulbay is measuring the stream." };
  // no "~" within 2 % (3); the quality the size belongs to
  const amount = size.quality === 3 ? approxSize(size.total).slice(1) : approxSize(size.total);
  const label = typeof size.label === "string" && size.label ? ` (${size.label.slice(0, 16)})` : "";
  return { text: amount + label, tip: SIZE_TIPS[size.quality] || SIZE_TIPS[1] };
}

function ageOf(ts) {
  if (!ts) return "";
  const s = Math.max(0, Math.round((Date.now() - ts) / 1000));
  if (s < 60) return `${s}s ago`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m}m ago`;
  return `${Math.round(m / 60)}h ago`;
}

function shortUrl(url) {
  try {
    const u = new URL(url);
    const path = u.pathname.length > 26 ? u.pathname.slice(0, 24) + "..." : u.pathname;
    return u.host + path;
  } catch (e) {
    return url;
  }
}

async function currentTab() {
  const [tab] = await browser.tabs.query({ active: true, currentWindow: true });
  return tab;
}

function within(promise, ms) {
  let timer = null;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error("timeout")), ms);
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

function mediaLines(media) {
  if (!media) return "";
  const head = ` HLS playlists reported: ${media.hls || 0}; other media requests ` +
    `not reported: ${media.media || 0}; segments ignored: ${media.segments || 0}.`;
  const recent = (media.recent || []).map(
    (r) => ` ${r.host || "?"} - ${r.type || "?"} - ${r.status || "?"}`).join(";");
  const all = recent ? `${head} Last not reported:${recent}.` : head;
  return all + piecesLine(media.pieces || []);
}

// files the page fetched in pieces, as shapes (never an address)
function piecesLine(groups) {
  const yes = (v) => (v ? "yes" : "no");
  const one = (g) => `${g.pieces} pieces of ${g.size} bytes, the range in the ${g.where}; ` +
    `status ${(g.statuses || []).join("/")}; type ${(g.kinds || []).join("/")}; ` +
    `attachment ${yes(g.attachment)}; a piece from 0 ${yes(g.fromZero)}; ` +
    `a shorter last piece ${yes(g.lastSeen)}; the rest of the address the same ` +
    `${yes(g.restSame)}; Range header ${yes(g.rangeHeader)}; up to byte ${g.upTo}; ` +
    `differs from the newest in ${g.diffParts} path parts`;
  return ` Pieced files: ${groups.length}` +
    (groups.length ? ` (${groups.map(one).join("), (")}).` : ".");
}

function renderDiagnostics(d, media) {
  if (!els.diagnosticsText) return;
  if (!d) {
    els.diagnosticsText.textContent = "No reply from the app yet.";
    return;
  }
  const pong = d.last_pong_age == null ? "never" : `${d.last_pong_age}s ago`;
  const err = d.last_ping_error ? `; error: ${d.last_ping_error}` : "";
  els.diagnosticsText.textContent =
    `state: ${d.status || "dormant"}; port: ${d.port || "unknown"}; ` +
    `last pong: ${pong}; reconnect: ${d.reconnect_attempt || 0} ` +
    `(next ${d.reconnect_delay || 0}s)${err}; extension: ${d.version || "unknown"}` +
    mediaLines(media);
}

let refreshing = false;
// a help text, an answer or a pending click is not redrawn by the
// 1 s poll; `holdFor(0)` holds until `release()`
let holding = false;
let holdTimer = null;
function holdFor(ms) {
  holding = true;
  clearTimeout(holdTimer);
  holdTimer = ms ? setTimeout(release, ms) : null;
}
function release() {
  holding = false;
  clearTimeout(holdTimer);
  holdTimer = null;
}
// the app's own plain sentence, when it sent a short one
function appSays(res) {
  const text = res && typeof res.message === "string" ? res.message : "";
  return text && text.length <= 200 ? text : "";
}

// Chromium only: a Manifest V3 add-on's site can be withheld
// by the user; the Manifest V2 one (Firefox) holds every site, never asked
const NO_ACCESS_WORDS = "Haulbay has no access to this site: allow it in the extension's " +
  "site access, then reload the page.";
const FOUND_BEFORE_WORDS = "Videos found here before are not offered until you allow it.";
// a Windows test: "On click" holds the clicked site only, so a
// player's requests to other sites are never seen; Firefox never asks
const LIMITED_WORDS = "Haulbay can only see this site, not the other sites its video comes " +
  "from. Choose Allow on all sites, then reload the page.";
async function allSitesHeld() {
  try {
    const v3 = browser.runtime.getManifest && browser.runtime.getManifest().manifest_version === 3;
    if (!v3 || !browser.permissions || !browser.permissions.contains) return true;
    return await within(browser.permissions.contains({ origins: ["<all_urls>"] }), REPLY_TIMEOUT);
  } catch (e) {
    return true;
  }
}
function offerAllSites() {
  els.hint.textContent = LIMITED_WORDS;
  const row = document.createElement("div");
  row.className = "row";
  const btn = document.createElement("button");
  btn.type = "button";
  btn.textContent = "Allow on all sites";
  btn.addEventListener("click", () => {
    holdFor(8000);       // Chrome's prompt may close the popup: the words come first
    els.hint.textContent = "After you allow it, reload the page.";
    browser.permissions.request({ origins: ["<all_urls>"] }).then((ok) => {
      els.hint.textContent = ok ? "Allowed. Reload the page to find its video." : LIMITED_WORDS;
    }, () => { els.hint.textContent = LIMITED_WORDS; });
  });
  row.appendChild(btn);
  els.streams.appendChild(row);
}
async function siteAllowed(tab) {
  const m = /^(https?:\/\/[^/?#]+)/i.exec((tab && tab.url) || "");
  try {      // never rejects: refresh() asks it together with the streams
    const v3 = browser.runtime.getManifest && browser.runtime.getManifest().manifest_version === 3;
    if (!m || !v3 || !browser.permissions || !browser.permissions.contains) return true;
    return await within(browser.permissions.contains({ origins: [m[1] + "/*"] }), REPLY_TIMEOUT);
  } catch (e) {
    return true;
  }
}

// Chromium only (a platform-specific spot): until the one-time notice was
// allowed the add-on catches nothing; the same words as consent/consent.html
const CONSENT_WORDS = "Haulbay looks at the requests of the pages you open to find videos and " +
  "files. For the ones you download, it gives their request headers and cookies only to the " +
  "Haulbay app on this computer. Nothing goes anywhere else.";
let consentShown = false;     // built once: a poll never swaps the button under a click
function renderConsent() {
  if (consentShown) return;
  consentShown = true;
  els.status.textContent = "Haulbay is waiting for your permission";
  els.status.className = "bad";
  els.openApp.style.display = "none";
  els.hint.textContent = "";
  els.streams.innerHTML = "";
  const words = document.createElement("p");
  words.textContent = CONSENT_WORDS;
  const allow = document.createElement("button");
  allow.type = "button";
  allow.textContent = "Allow";
  allow.addEventListener("click", () => {
    allow.disabled = true;
    browser.runtime.sendMessage({ type: "sg:consent" }).then(refresh, refresh);
  });
  els.streams.appendChild(words);
  els.streams.appendChild(allow);
}

async function refresh() {
  if (refreshing || holding) return;
  refreshing = true;
  try {
    const tab = await within(currentTab(), REPLY_TIMEOUT);
    // asked together, so the access answer never holds the list back
    const [res, allowed, allSites] = await Promise.all([
      within(browser.runtime.sendMessage(
        { type: "sg:getStreams", tabId: tab && tab.id,
          tabUrl: (tab && tab.url) || "" }), REPLY_TIMEOUT),
      siteAllowed(tab), allSitesHeld()]);
    if (holding) return;      // the user acted while it asked: their words stay (review)
    if (res && res.consentNeeded === true) {
      renderConsent();
      return;
    }
    consentShown = false;
    const active = !!res && (res.active === true || res.appOnline === true);
    if (!res) {
      renderStatus(false, null);
      renderStreams([], tab && tab.id);
      return;
    }
    renderStatus(active, res.diagnostics, res.media);
    if (active && !allowed) {
      // Windows test 5, finding 5: the user withheld this site, so nothing
      // from it is offered (the page has no button either); kept, not deleted
      const had = (res.streams || []).length || (res.files || []).length || Number(res.candidates) > 0;
      els.streams.innerHTML = "";
      els.hint.textContent = NO_ACCESS_WORDS + (had ? " " + FOUND_BEFORE_WORDS : "");
      return;
    }
    renderStreams(active ? (res.streams || []) : [], tab && tab.id, res.media,
                  active ? (res.files || []) : [], res.canFiles === true,
                  active ? Number(res.candidates) || 0 : 0);
    if (active && !allSites && /^https?:\/\//i.test((tab && tab.url) || "")) offerAllSites();
  } catch (e) {
    // Disconnect, connectNative error, a thrown sendMessage or silence:
    // always give the user a definite answer, never "checking" forever.
    consentShown = false;
    renderStatus(false, {
      status: "dormant",
      port: "unavailable",
      last_pong_age: null,
      reconnect_attempt: 0,
      reconnect_delay: 0,
      last_ping_error: (e && e.message === "timeout") ? "timeout" : String(e && e.message || e),
      version: "",
    });
  } finally {
    refreshing = false;
  }
}

function renderStatus(online, diagnostics, media) {
  if (online) {
    els.status.textContent = "Haulbay connected";
    els.status.className = "ok";
    els.openApp.style.display = "none";
  } else {
    els.status.textContent = "Haulbay app not connected";
    els.status.className = "bad";
    els.openApp.style.display = "";
  }
  renderDiagnostics(diagnostics, media);
  els.hint.textContent = "";
  if (online) {
    els.hint.textContent = "Click a stream below to choose what to download.";
  } else {
    // no install address exists yet, so words only
    els.hint.textContent = notSetUp(diagnostics) ? NOT_SET_UP_WORDS
      : START_WORDS + " Then reload the page.";
  }
}

// 0.5.0: a file the tab received, offered by the user's click
function renderFiles(files, tabId, canFiles) {
  for (const f of files) {
    const row = document.createElement("div");
    row.className = "row";
    const info = document.createElement("div");
    info.className = "info";
    const title = document.createElement("div");
    title.className = "title";
    const size = f.total ? (f.atLeast ? " - at least " : " - ") + approxSize(f.total).slice(1) : "";
    title.textContent = `${f.name || "file"}${size}`;     // a pieced file, seen so far
    info.appendChild(title);
    row.appendChild(info);
    if (!canFiles) {
      const note = document.createElement("div");
      note.className = "muted";
      note.textContent = UPDATE_FOR_FILES;
      row.appendChild(note);
      els.streams.appendChild(row);
      continue;
    }
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "Download file";
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      btn.textContent = "...";
      holdFor(0);
      const res = await browser.runtime.sendMessage({ type: "sg:downloadFile", tabId, fileId: f.fileId });
      if (res && res.ok) {
        release();
        window.close();
        return;
      }
      holdFor(8000);
      btn.disabled = false;
      btn.textContent = res && res.reason === "update" ? UPDATE_FOR_FILES
        : (res && res.reason === "refused" ? "Haulbay did not answer" : "App not running");
    });
    row.appendChild(btn);
    els.streams.appendChild(row);
  }
}

function renderStreams(streams, tabId, media, files, canFiles, candidates) {
  els.streams.innerHTML = "";
  if (files && files.length) renderFiles(files, tabId, canFiles);
  if (!streams.length && files && files.length) return;
  if (!streams.length && candidates > 0) {
    // the app checks the page's possible playlists
    const row = document.createElement("div");
    row.className = "row";
    const note = document.createElement("div");
    note.className = "muted";
    note.textContent = "No video stream was named, but the page made requests that may hold one.";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "Find the video in this page's requests";
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      const res = await browser.runtime.sendMessage({ type: "sg:openStream", tabId });
      if (res && res.ok) window.close();
      else {
        btn.disabled = false;
        btn.textContent = "App not running";
      }
    });
    row.appendChild(note);
    row.appendChild(btn);
    els.streams.appendChild(row);
    return;
  }
  if (!streams.length) {
    const empty = document.createElement("div");
    empty.className = "muted empty";
    // 0.4.0: say it plainly when the page plays a plain file, not a stream
    empty.textContent = media && media.plainFile ? PLAIN_FILE
      : "No video stream detected yet on this tab. Play the video first.";
    els.streams.appendChild(empty);
    return;
  }
  for (const s of streams) {
    const row = document.createElement("div");
    row.className = "row";

    const info = document.createElement("div");
    info.className = "info";
    const title = document.createElement("div");
    title.className = "title";
    title.textContent = s.pageTitle || shortUrl(s.pageUrl || s.playlistUrl);
    title.title = s.pageUrl || "";
    const sub = document.createElement("div");
    sub.className = "sub";
    sub.textContent = `${shortUrl(s.playlistUrl)} - ${ageOf(s.at)}` +
      // how many addresses this row stands for (counts only)
      ((s.seen || 1) > 1 ? ` - ${s.seen} addresses seen, ${s.different || 1} different` : "");
    info.appendChild(title);
    info.appendChild(sub);
    const label = sizeLabel(s.size);
    if (label.text) {
      const size = document.createElement("div");
      size.className = "size";
      size.textContent = label.text;
      size.title = label.tip;
      info.appendChild(size);
    }

    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "Download";
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      btn.textContent = "...";
      holdFor(0);
      const res = await browser.runtime.sendMessage({
        type: "sg:openStream",
        tabId,
        streamId: s.streamId,
        pageUrl: s.pageUrl,
        pageTitle: s.pageTitle,
      });
      if (res && res.ok) {
        release();
        window.close();
        return;
      }
      holdFor(8000);
      btn.disabled = false;
      const said = appSays(res);
      if (said) {
        btn.textContent = "Download";
        els.hint.textContent = said;
      } else {
        btn.textContent = res && res.error === "no-streams" ? "Not found" : "App not running";
      }
    });

    row.appendChild(info);
    row.appendChild(btn);
    els.streams.appendChild(row);
  }
}

els.openApp.addEventListener("click", () => {
  holdFor(8000);
  const el = els.hint;
  el.classList.add("howto");
  el.textContent = "";
  el.appendChild(document.createTextNode(
    "Start Haulbay from your applications menu (on Windows, the Start menu). " +
    "It can then stay in the tray."));
});

refresh();
setInterval(refresh, 1000);
