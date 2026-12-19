/* Haulbay - content script.
 *
 * Adds a small "Download" button on top of the playing video (created within
 * ~a second of playback starting, SC-001) and hands the current position to
 * the background script, which forwards it to the desktop app.
 */

"use strict";

const BTN_ID = "haulbay-btn";
const WRAP_ID = "haulbay-wrap";
const SENTINEL = "__sgInjected";
const LABEL = "Download";
let uiActive = false;
let uiChecking = false;
let overlayCleanup = null;
let watchTimer = null;   // the page watcher (500 ms, then 1.5 s)
let dead = false;        // this copy of the add-on is gone (shutDown)

function isMainVideo(v) {
  return v && v.readyState >= 1 && Number.isFinite(v.duration) && v.duration > 0;
}

function biggestVideo() {
  const list = Array.from(document.querySelectorAll("video")).filter(isMainVideo);
  if (!list.length) return null;
  list.sort((a, b) => (b.videoWidth * b.videoHeight) - (a.videoWidth * a.videoHeight));
  return list[0];
}

function wrapInto(parentEl, el) {
  // position a fixed overlay over the video rect, following scroll/resize
  el.style.position = "fixed";
  el.style.zIndex = "2147483647";
  parentEl.appendChild(el);
}

// outside the video's frame when
// there is room (a player's own buttons cover anything inside it): above it,
// right edges aligned; else just below it; else, the last resort, inside the
// frame's top-right corner, where players rarely put their controls
function spot(r, h) {
  const vw = document.documentElement.clientWidth || window.innerWidth || 0;
  const vh = document.documentElement.clientHeight || window.innerHeight || 0;
  const right = (r.right != null ? r.right : r.left + r.width);
  const above = r.top - h - 4;
  const below = r.top + r.height + 4;
  if (above >= 8) return { top: above, right: Math.max(8, vw - right), inside: false };
  if (below + h <= vh - 8) return { top: below, right: Math.max(8, vw - right), inside: false };
  return { top: Math.max(8, r.top + 8), right: Math.max(8, vw - right + 8), inside: true };
}

function placeAt(wrap, s) {
  Object.assign(wrap.style, {
    position: "fixed",
    left: "auto",
    right: `${s.right}px`,
    top: `${s.top}px`,
    zIndex: "2147483646",
    width: "auto",
  });
}

function isChild() {
  try { return !!window.parent && window.parent !== window; } catch (e) { return false; }
}

// Chromium only (a platform-specific spot): no getFrameId; null asks the
// background, which names the parent through webNavigation
function parentFrameId() {
  if (typeof browser.runtime.getFrameId !== "function") return null;
  try { return browser.runtime.getFrameId(window.parent); } catch (e) { return -1; }
}

// null (the background will know) or a frame id; -1 and errors mean nobody
function canRelay(parent) {
  return parent === null || parent >= 0;
}

function plainRect(r) {
  return { left: r.left, top: r.top, width: r.width, height: r.height };
}

// this frame's own window size: how the frame around finds its <iframe>
function ownView() {
  return { width: document.documentElement.clientWidth || window.innerWidth || 0,
           height: document.documentElement.clientHeight || window.innerHeight || 0 };
}

// an embedded player fills its own frame, and a frame cannot
// draw outside itself: the frame around it draws the button (through the
// background, never a message the page could see). Nobody there -> own corner.
function relayOwn(wrap, r, s) {
  const now = Date.now();
  const key = [r.left, r.top, r.width, r.height].join(",");
  // review: timeupdate fires 4 times a second; send a moved rect at most every
  // 250 ms and an unchanged one every 1.4 s (the frame around drops it after 4 s)
  if (wrap.__relayAt && now - wrap.__relayAt < (key === wrap.__relayKey ? 1400 : 250)) return;
  const first = !wrap.__relayAt;
  wrap.__relayAt = now;
  wrap.__relayKey = key;
  const inside = () => { wrap.style.display = ""; placeAt(wrap, s); };
  const parent = parentFrameId();
  if (!canRelay(parent)) { inside(); return; }
  if (first) wrap.style.display = "none";      // no flash inside while asking
  send({ type: "sg:frame-video", parentFrameId: parent, rect: plainRect(r),
                                view: ownView() })
    .then((res) => {
      if (res && res.drawn) wrap.style.display = "none";
      else inside();
    }, inside);
}

function place(wrap, video) {
  const r = video.getBoundingClientRect();
  if (!r.width || !r.height) return;
  const s = spot(r, wrap.offsetHeight || 28);
  if (s.inside && isChild()) {
    relayOwn(wrap, r, s);
    return;
  }
  wrap.style.display = "";
  placeAt(wrap, s);
}

// ---- the buttons this frame draws for embedded players ----
const relayed = new Map();    // the player frame's id -> { wrap, iframe, rect, at }
let relayListening = false;

function frameElement(frameId, msg) {
  const all = Array.from(document.querySelectorAll("iframe, frame"));
  if (typeof browser.runtime.getFrameId !== "function") return matchFrame(all, msg);
  for (const f of all) {
    try {
      if (browser.runtime.getFrameId(f) === frameId) return f;
    } catch (e) { /* not a frame of this document */ }
  }
  return null;
}

// Chromium only (a platform-specific spot): the <iframe> of the player's
// window size; several -> the one at its address; still unsure -> none
// shortcut: a player that redirected (another address) or shows a scrollbar
// (a few px off) among same-size frames gets none, so its own corner; the
// click still goes to the player's frame id, so only the place can be off
function matchFrame(all, msg) {
  const v = msg && msg.view;
  if (!v || !(v.width > 0) || !(v.height > 0)) return null;
  const near = (a, b) => Math.abs((a || 0) - b) <= 2;
  let hits = all.filter((f) => near(f.clientWidth, v.width) && near(f.clientHeight, v.height));
  if (hits.length > 1) {
    const at = String(msg.frameUrl || "").split("#")[0];
    hits = hits.filter((f) => at && String(f.src || "").split("#")[0] === at);
  }
  return hits.length === 1 ? hits[0] : null;
}

function outerRect(entry) {
  const f = entry.iframe.getBoundingClientRect();
  const left = f.left + (entry.iframe.clientLeft || 0) + entry.rect.left;
  const top = f.top + (entry.iframe.clientTop || 0) + entry.rect.top;
  return { left, top, width: entry.rect.width, height: entry.rect.height,
           right: left + entry.rect.width, frameWidth: f.width, frameHeight: f.height };
}

function dropRelayed(origin) {
  const entry = relayed.get(origin);
  if (entry) entry.wrap.remove();
  relayed.delete(origin);
}

function placeRelayed() {
  const now = Date.now();
  for (const [origin, entry] of Array.from(relayed)) {
    if (now - entry.at > 4000 || entry.iframe.isConnected === false) {
      dropRelayed(origin);      // the player frame stopped sending
      continue;
    }
    placeAt(entry.wrap, spot(outerRect(entry), entry.wrap.offsetHeight || 28));
  }
}

function drawRelayed(origin, iframe, rect) {
  let entry = relayed.get(origin);
  if (!entry) {
    const wrap = document.createElement("div");
    wrap.id = WRAP_ID + "-f" + origin;
    wrap.style.cssText = WRAP_CSS;
    const btn = makeBtn(() => {
      send({ type: "sg:frame-click", frameId: origin })
        .then((res) => showAnswer(btn, res), () => showAnswer(btn, null));
    });
    wrap.appendChild(btn);
    wrapInto(document.documentElement, wrap);
    entry = { wrap };
    relayed.set(origin, entry);
    if (!relayListening) {
      relayListening = true;
      window.addEventListener("scroll", placeRelayed, true);
      window.addEventListener("resize", placeRelayed);
    }
  }
  Object.assign(entry, { iframe, rect, at: Date.now() });
  placeAt(entry.wrap, spot(outerRect(entry), entry.wrap.offsetHeight || 28));
  return { drawn: true };
}

function onChildVideo(msg) {
  const no = { drawn: false };
  if (!uiActive || !msg.rect) return Promise.resolve(no);
  const iframe = frameElement(msg.frameId, msg);
  if (!iframe) return Promise.resolve(no);
  const r = outerRect({ iframe, rect: msg.rect });
  if (!r.frameWidth || !r.frameHeight) return Promise.resolve(no);
  const s = spot(r, 28);
  const draw = () => drawRelayed(msg.origin, iframe, msg.rect);
  const parent = s.inside && isChild() ? parentFrameId() : -1;
  if (canRelay(parent)) {    // no room here either: one frame further out
    return send({ type: "sg:frame-video", parentFrameId: parent,
                                         origin: msg.origin, rect: plainRect(r), view: ownView() })
      .then((res) => {
        if (!(res && res.drawn)) return draw();
        dropRelayed(msg.origin);
        return { drawn: true };
      }, draw);
  }
  return Promise.resolve(draw());
}

const WRAP_CSS = "display:flex;gap:4px;font-family:system-ui,sans-serif;";

function makeBtn(onClick) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.textContent = LABEL;
  btn.title = "Download with Haulbay";
  btn.style.cssText = [
    "border:none;border-radius:6px;padding:5px 10px;font-size:12px;font-weight:600",
    "background:#c2410c;color:#fff;cursor:pointer;box-shadow:0 1px 3px rgba(0,0,0,.35)",
  ].join(";");
  // amber focus ring drawn inside the orange (3.59:1 against it);
  // an inline style cannot say :focus-visible, so it is set on focus
  btn.addEventListener("focus", () => {
    if (!btn.matches || btn.matches(":focus-visible")) {
      btn.style.outline = "2px solid #ffd166";
      btn.style.outlineOffset = "-3px";
    }
  });
  btn.addEventListener("blur", () => { btn.style.outline = ""; });
  btn.addEventListener("click", (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    if (ev.isTrusted === false) return;    // review: only the user's own click
    btn.textContent = "Checking...";
    onClick();
  });
  return btn;
}

let currentVideo = null;     // what a relayed click downloads

function makeButton(video) {
  if (document.getElementById(WRAP_ID)) return;
  const wrap = document.createElement("div");
  wrap.id = WRAP_ID;
  wrap.style.cssText = WRAP_CSS;
  const btn = makeBtn(() => askDownload(video));
  btn.id = BTN_ID;          // only this frame's own button (review: answers find it)
  currentVideo = video;

  wrap.appendChild(btn);
  wrapInto(document.documentElement, wrap);
  place(wrap, video);

  const repos = () => place(wrap, video);
  const detach = () => {
    clearInterval(tick);
    window.removeEventListener("scroll", repos, true);
    window.removeEventListener("resize", repos);
    video.removeEventListener("loadedmetadata", repos);
    video.removeEventListener("timeupdate", repos);
    video.removeEventListener("loadstart", noteLoad);
    video.removeEventListener("emptied", noteLoad);
    video.removeEventListener("loadedmetadata", notifyChange);
    if (overlayCleanup === detach) overlayCleanup = null;
    if (currentVideo === video) currentVideo = null;
  };
  overlayCleanup = detach;
  window.addEventListener("scroll", repos, true);
  window.addEventListener("resize", repos);
  video.addEventListener("loadedmetadata", repos);
  video.addEventListener("timeupdate", repos, { passive: true });
  // notify the background when the video element changes (single-page nav)
  let loadAt = 0;                       // when the element began a new load
  const noteLoad = () => { loadAt = Date.now(); };
  let lastSrc = video.currentSrc || video.src || '';
  let lastDur = video.duration;
  const notifyChange = () => {
    const src = video.currentSrc || video.src || '';
    if (src !== lastSrc || video.duration !== lastDur) {
      lastSrc = src; lastDur = video.duration;
      const msg = { type: 'sg:video-changed' };
      // how long ago the new load began, so the background
      // keeps the master the player fetched since then (a slow start)
      if (loadAt) msg.since = Math.min(Math.max(0, Date.now() - loadAt), 60000);
      loadAt = 0;                       // used once: a later change has its own load
      send(msg).catch(() => {});
    }
  };
  video.addEventListener('loadedmetadata', notifyChange);
  video.addEventListener('loadstart', noteLoad);
  video.addEventListener('emptied', noteLoad);
  const tick = setInterval(() => {
    if (!uiActive || !video.isConnected || !isMainVideo(video)) {
      detach();                       // never leave a timer or a listener behind
      wrap.remove();
      try { delete window[SENTINEL]; } catch (e) { window[SENTINEL] = false; }
      // let a later video get its own button (the watcher keeps polling)
    } else {
      repos();
    }
  }, 1500);
}

function showOverlayMessage(text) {
  // the box resets what a page passes in (its text colour gave white on white)
  let host = document.getElementById("haulbay-msg-host");
  if (host) host.remove();       // the newest message, never a stale one
  host = document.createElement("div");
  host.id = "haulbay-msg-host";
  host.style.cssText = "position:fixed;z-index:2147483647;top:8px;right:8px;";
  const shadow = host.attachShadow({ mode: "open" });
  const box = document.createElement("div");
  box.style.cssText = "all:initial;display:block;color:#1a1a1a;line-height:1.4;text-align:left;direction:ltr;background:#fff;border:1px solid #ccc;border-radius:8px;padding:12px;max-width:320px;font-family:system-ui,sans-serif;font-size:13px;box-shadow:0 2px 8px rgba(0,0,0,.2);";
  const p = document.createElement("p");
  p.textContent = text;
  box.appendChild(p);
  shadow.appendChild(box);
  document.documentElement.appendChild(host);
  setTimeout(() => { if (host.parentNode) host.remove(); }, 8000);
  host.addEventListener("click", () => { if (host.parentNode) host.remove(); });
}

function showRedetectHint(text) {
  let host = document.getElementById("haulbay-redetect-host");
  if (!host) {
    host = document.createElement("div");
    host.id = "haulbay-redetect-host";
    host.style.cssText = "position:fixed;z-index:2147483647;top:8px;right:8px;";
    const shadow = host.attachShadow({ mode: "open" });
    const box = document.createElement("div");
    box.style.cssText = "all:initial;display:block;color:#1a1a1a;line-height:1.4;text-align:left;direction:ltr;background:#fff;border:1px solid #c2410c;border-radius:8px;padding:12px;max-width:320px;font-family:system-ui,sans-serif;font-size:13px;box-shadow:0 2px 8px rgba(0,0,0,.2);";
    const p = document.createElement("p");
    p.id = "haulbay-redetect-text";
    p.textContent = text;
    p.style.margin = "0";
    box.appendChild(p);
    shadow.appendChild(box);
    document.documentElement.appendChild(host);
  } else {
    const p = host.shadowRoot && host.shadowRoot.getElementById
      ? host.shadowRoot.getElementById("haulbay-redetect-text") : null;
    if (p) p.textContent = text;
  }
}

function hideRedetectHint() {
  const host = document.getElementById("haulbay-redetect-host");
  if (host) host.remove();
}

if (browser.runtime.onMessage && browser.runtime.onMessage.addListener) {
  browser.runtime.onMessage.addListener((msg) => {
    if (!msg || !msg.type) return;
    if (msg.type === "sg:redetect-hint") {
      showRedetectHint(String(msg.text || "Haulbay is waiting for a fresh video link."));
    } else if (msg.type === "sg:redetect-hint-clear") {
      hideRedetectHint();
    } else if (msg.type === "sg:child-video") {
      return onChildVideo(msg);
    } else if (msg.type === "sg:do-download") {
      // the frame around this one drew the button
      return currentVideo
        ? sendDownload(currentVideo).catch(() => ({ ok: false, error: "app-not-running" }))
        : Promise.resolve({ ok: false, error: "frame-gone" });
    }
    return undefined;
  });
}

// no install address exists yet, so words only
const NOT_RUNNING = "Haulbay is not running. Start Haulbay from your applications menu " +
  "(on Windows, the Start menu), then try again. If Firefox asks to start the " +
  "WebExtension backend, choose Allow.";

function sendDownload(video) {
  return send({
    type: "sg:playerDownload",
    tabId: null,
    position: video.currentTime,
    duration: video.duration,
    pageUrl: location.href,
    title: document.title,
    // an embedded player's own file (never a blob: address)
    src: /^https?:\/\//i.test(video.currentSrc || "") ? video.currentSrc : "",
  });
}

function askDownload(video) {
  return sendDownload(video).then((res) => showAnswer(btn_el(), res),
                                  () => showAnswer(btn_el(), null));
}

// null: the background could not be reached
function showAnswer(b, res) {
  if (res && res.ok) {
    flash(b, res.reading ? "Haulbay is reading the page..." : "Sent to app");
    return;
  }
  if (b) b.textContent = LABEL;      // never left on "Checking..."
  if (res === null) {
    showOverlayMessage(NOT_RUNNING);
    return;
  }
  // EVERY non-ok result shows a visible message
  const err = (res && res.error) || "unknown";
  // the app's own short sentence (e.g. "Open the Haulbay window ...")
  const said = res && typeof res.message === "string" && res.message.length <= 200
    ? res.message : "";
  if (said) {
    showOverlayMessage(said);
  } else if (err === "app-not-running" || err === "timeout") {
    showOverlayMessage(NOT_RUNNING);
  } else if (err === "update-app") {
    showOverlayMessage("Update the Haulbay app to download this video file.");
  } else if (err.indexOf("file-") === 0) {
    showOverlayMessage("The Haulbay app did not take this video file. Reload the page, play the video, then try again.");
  } else if (err === "no-streams") {
    showOverlayMessage("No video stream detected yet. Play the video for a few seconds, then try again.");
  } else if (err === "frame-gone") {
    showOverlayMessage("The video's player went away. Reload the page, play the video, then try again.");
  } else {
    showOverlayMessage("Haulbay could not download this video (" + err + ").");
  }
}

function btn_el() {
  return document.getElementById(BTN_ID);
}

function flash(el, text) {
  if (!el) return;
  el.textContent = text;
  // back to the label (the text found here was "Checking...")
  setTimeout(() => { el.textContent = LABEL; }, 2500);
}

function removeOverlay() {
  if (overlayCleanup) overlayCleanup();
  for (const origin of Array.from(relayed.keys())) dropRelayed(origin);
  const wrap = document.getElementById(WRAP_ID);
  if (wrap) wrap.remove();
  try { delete window[SENTINEL]; } catch (e) { window[SENTINEL] = false; }
}

// Chrome family: a tab open while its add-on copy was removed or reloaded
// keeps this script running with no add-on behind it: runtime.id is gone and
// sendMessage throws at once. Stop everything, silently; a reload of the tab
// gets the new copy.
function shutDown() {
  dead = true;
  uiActive = false;
  clearInterval(watchTimer);
  removeOverlay();
  hideRedetectHint();
  const msg = document.getElementById("haulbay-msg-host");
  if (msg) msg.remove();
  window.removeEventListener("scroll", placeRelayed, true);
  window.removeEventListener("resize", placeRelayed);
}

// every message to the add-on goes through here: a throw means it is gone;
// the answer then never comes (there is nobody to give it)
function send(msg) {
  try {
    return browser.runtime.sendMessage(msg);
  } catch (e) {
    shutDown();
    return new Promise(() => {});
  }
}

function refreshActive() {
  if (dead) return;
  // gone while a check waited: Chrome never answers it, but clears the id
  if (!(browser.runtime && browser.runtime.id)) { shutDown(); return; }
  if (uiChecking) return;
  const asked = send({ type: "sg:uiState" });
  if (dead) return;
  uiChecking = true;
  asked.then((res) => {
    uiChecking = false;
    uiActive = !!(res && res.active);
    if (!uiActive) removeOverlay();
  }).catch(() => {
    uiChecking = false;
    uiActive = false;
    removeOverlay();
  });
}

function tick() {
  refreshActive();
  if (dead) return false;
  placeRelayed();
  if (!uiActive) return Boolean(document.getElementById(WRAP_ID));
  const video = biggestVideo();
  if (video && !document.getElementById(WRAP_ID)) {
    makeButton(video);
    return true;
  }
  return Boolean(document.getElementById(WRAP_ID));
}

if (!window[SENTINEL]) {
  window[SENTINEL] = true;
  refreshActive();
  // poll lightly: SC-001 wants the control within 2s of playback starting
  let tries = 0;
  watchTimer = setInterval(() => {
    tries += 1;
    const ok = tick();
    if (dead) { clearInterval(watchTimer); return; }   // also when it died at load
    if ((ok && tries > 4) || tries > 240) {
      clearInterval(watchTimer);
      watchTimer = setInterval(tick, 1500); // keep watching for later videos
    }
  }, 500);
}
