/* Popup/content messaging and startup. */

"use strict";

// the kept answer, read once at start (Firefox: no question)
const consentReady = loadConsent();

// Chromium only (a platform-specific spot): a frame without getFrameId sends
// null; webNavigation knows its parent, also for frames loaded before this
// worker started. -1: nobody to draw it.
// Chromium only (Manifest V3, a platform-specific spot): with Site
// access "On click" or "On specific sites" Chrome holds the clicked site only,
// so a player's requests to other sites are never seen (Windows test 6)
const LIMITED_ACCESS_WORDS = "Haulbay can only see this site, not the other sites its video comes " +
  "from. Click the Haulbay toolbar button and choose Allow on all sites, then reload the page.";
async function limitedAccess() {
  try {
    if (browser.runtime.getManifest().manifest_version !== 3 || !browser.permissions) return false;
    return !(await browser.permissions.contains({ origins: ["<all_urls>"] }));
  } catch (e) {
    return false;
  }
}

function frameParent(tabId, frameId, named) {
  if (named !== null) return Promise.resolve(named);
  if (!browser.webNavigation || !browser.webNavigation.getFrame) return Promise.resolve(-1);
  return browser.webNavigation.getFrame({ tabId, frameId })
    .then((f) => (f && Number.isInteger(f.parentFrameId) ? f.parentFrameId : -1), () => -1);
}

// the clicking frame's depth and whether its site
// differs from the tab's (only these leave the add-on)
function clickFacts(tabId, sender) {
  const frameId = (sender && sender.frameId) || 0;
  const own = originOf(sender && sender.url);
  const top = originOf(sender && sender.tab && sender.tab.url);
  const cross = own && top ? own !== top : null;
  if (!frameId) return Promise.resolve({ frameId, depth: 0, cross });
  const unknown = { frameId, depth: null, cross };
  let parent;
  try {
    parent = frameParent(tabId, frameId, null);
  } catch (e) {
    return Promise.resolve(unknown);
  }
  // a frame lookup that never answers must not hold the Download click
  const late = new Promise((resolve) => setTimeout(() => resolve(null), 300));
  return Promise.race([parent, late]).then((p) => (p == null ? unknown
    : { frameId, depth: p === 0 ? 1 : (p > 0 ? 2 : null), cross }), () => unknown);
}

// what the popup sees (never for a content script)
function popupState(msg, tabId) {
  const tabUrl = msg.tabUrl || "";
  if (msg.type === "sg:getStreams") requestSizes(tabId, tabUrl);
  return {
    ok: true,
    active: state.active,
    appOnline: state.active,
    checking: false,
    streams: state.active ? streamsForTab(tabId, tabUrl) : [],
    tabId,
    diagnostics: diagnostics(),
    media: mediaFacts(tabId),
    files: state.active ? filesForTab(tabId) : [],
    canFiles: appHasFeature("file"),
    candidates: state.active && appHasFeature("sniff") ? candidatesForTab(tabId).length : 0,
  };
}

// Allow, from the add-on's own notice page or popup only
// (a web page or a content script never answers for the user)
function giveConsent(sender) {
  if (!consentNeeded()) return Promise.resolve({ ok: true });
  const own = browser.runtime.getURL("");
  if (!sender || sender.id !== browser.runtime.id || typeof sender.url !== "string" ||
      sender.url.indexOf(own) !== 0 || !browser.storage || !browser.storage.local) {
    return Promise.resolve({ ok: false });
  }
  // kept first: an answer that is lost would ask again at the next start
  return browser.storage.local.set({ consent: true }).then(() => {
    state.consent = true;
    connectApp();
    return { ok: true };
  }, () => ({ ok: false }));
}

browser.runtime.onMessage.addListener((msg, sender) => {
  if (!msg || !msg.type) return;
  if (msg.type === "sg:consent") return giveConsent(sender);
  if (msg.type === "sg:getStreams" || msg.type === "sg:uiState") {
    const tabId = (sender.tab && sender.tab.id) != null
      ? sender.tab.id : msg.tabId;
    // 0.4.0: a content script (a sender with a tab) learns only
    // whether the link is active - never a stream URL or the diagnostics
    if (sender && sender.tab) return Promise.resolve({ ok: true, active: state.active });
    // a worker just started reads the kept answer first (no Allow flash)
    if (consentNeeded()) {
      return consentReady.then(() => (consentNeeded()
        ? { ok: true, consentNeeded: true, active: false } : popupState(msg, tabId)));
    }
    return Promise.resolve(popupState(msg, tabId));
  }
  if (msg.type === "sg:video-changed") {
    if (!state.active) return Promise.resolve({ ok: true, active: false });
    const tabId = (sender.tab && sender.tab.id) != null
      ? sender.tab.id : msg.tabId;
    // the content script's "began loading N ms ago", bounded
    const since = typeof msg.since === "number" && msg.since >= 0 && msg.since <= 60000
      ? msg.since : 0;
    clearForVideoChanged(tabId, sender && sender.frameId, since);
    return Promise.resolve({ ok: true, active: true });
  }
  if (msg.type === "sg:playerDownload") {
    // review 16G: a content script never chooses the tab: its own tab wins
    const tabId = (sender.tab && sender.tab.id) != null ? sender.tab.id
      : (msg.tabId != null ? msg.tabId : -1);
    const frameId = sender && sender.frameId;
    // the player's own file first, then streams, then the frame's file;
    // a file of the clicking frame (no stream there) before streams
    const own = (msg.src ? playerFile(tabId, frameId, msg.src) : null) || frameOwnFile(tabId, frameId);
    if (own) return downloadPlayerFile(own);
    return clickFacts(tabId, sender).catch(() => null)
      .then((click) => openDownloadForTab(tabId, msg.streamId || "", msg.position, msg.duration,
                                          msg.pageUrl, msg.title, click))
      .then(async (res) => {
        const f = res && res.error === "no-streams" ? playerFile(tabId, frameId, "") : null;
        if (f) return downloadPlayerFile(f);
        if (res && res.error === "no-streams" && await limitedAccess()) {
          return { ok: false, error: "limited-access", message: LIMITED_ACCESS_WORDS };
        }
        // nothing caught; an app that reads pages reads it
        if (res && res.error === "no-streams" && appHasFeature("pagereader")) {
          return openPageInApp(tabId, msg.title);
        }
        return res;
      });
  }
  // an embedded player's button is drawn by the
  // frame around it. Only inside the sender's own tab: the rect goes up to the
  // named parent frame, a click goes down to the player's frame.
  if (msg.type === "sg:frame-video") {
    const tabId = sender && sender.tab && sender.tab.id;
    const r = msg.rect || {};
    const known = Number.isInteger(msg.parentFrameId) && msg.parentFrameId >= 0;
    if (tabId == null || !(known || msg.parentFrameId === null) ||
        !["left", "top", "width", "height"].every((k) => Number.isFinite(r[k]))) {
      return Promise.resolve({ drawn: false });
    }
    const origin = Number.isInteger(msg.origin) ? msg.origin : sender.frameId;
    const child = { type: "sg:child-video", frameId: sender.frameId, origin,
                    rect: { left: r.left, top: r.top, width: r.width, height: r.height } };
    const v = msg.view || {};
    if (!known) {     // only a parent that cannot ask by id gets these
      child.frameUrl = String(sender.url || "").slice(0, 2048);
      if (Number.isFinite(v.width) && Number.isFinite(v.height)) child.view = { width: v.width, height: v.height };
    }
    return frameParent(tabId, sender.frameId, known ? msg.parentFrameId : null)
      .then((parent) => (parent >= 0
        ? browser.tabs.sendMessage(tabId, child, { frameId: parent })
          .then((res) => ({ drawn: !!(res && res.drawn) }), () => ({ drawn: false }))
        : { drawn: false }));
  }
  if (msg.type === "sg:frame-click") {
    const tabId = sender && sender.tab && sender.tab.id;
    const gone = { ok: false, error: "frame-gone" };
    if (tabId == null || !Number.isInteger(msg.frameId)) return Promise.resolve(gone);
    return browser.tabs.sendMessage(tabId, { type: "sg:do-download" }, { frameId: msg.frameId })
      .then((res) => res || gone, () => gone);
  }
  if (msg.type === "sg:downloadFile") {     // 0.5.0: the popup's Download file
    return downloadFileFromPopup(msg, sender);
  }
  if (msg.type === "sg:openStream") {
    return openDownloadForTab(
      msg.tabId || -1, msg.streamId || "", null, null, msg.pageUrl, msg.pageTitle);
  }
  return undefined;
});

// the one-time notice opens on install only, never again
if (browser.runtime.onInstalled) {
  browser.runtime.onInstalled.addListener((details) => {
    if (!details || details.reason !== "install") return;
    loadConsent().then((ok) => {
      if (!ok) browser.tabs.create({ url: browser.runtime.getURL("consent/consent.html") });
    });
  });
}

// Windows only (state.js passFront)
if (browser.runtime.getPlatformInfo) {
  Promise.resolve(browser.runtime.getPlatformInfo())
    .then((info) => { state.windows = isWindows(info); }, () => {});
}

// Firefox connects at once, as always; a Chromium add-on once it was allowed
if (!consentNeeded()) connectApp();
else consentReady.then((ok) => { if (ok) connectApp(); });
