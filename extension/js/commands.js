/* App -> extension commands. The app is the authority. */

"use strict";

function sendRaw(msg) {
  if (!state.port) return false;
  try {
    state.port.postMessage(msg);
    return true;
  } catch (e) {
    return false;
  }
}

const REDETECT_WATCH_MS = 180000;
const REDETECT_COLLECT_MS = 3000;
const REDETECT_HINT = "Haulbay is waiting for a fresh video link. Keep this page open and press play.";
const redetectWatches = new Map();  // String(job_id) -> watch

function stripHash(url) {
  return String(url || "").split("#")[0];
}

function findRedetectStream(msg) {
  let found = null;
  for (const [tabId, perTab] of state.streams) {
    for (const entry of perTab.values()) {
      if (msg.stream_key && entry.playlistUrl === msg.stream_key) {
        if (!found || entry.at > found.at) found = entry;
      } else if (!found && msg.page_url && entry.pageUrl === msg.page_url) {
        found = entry;
      }
    }
  }
  return found;
}

function hintTab(tabId, text) {
  if (tabId == null) return;
  try {
    browser.tabs.sendMessage(tabId, { type: "sg:redetect-hint", text }).catch(() => {});
  } catch (e) { /* tab is gone; the watch will time out */ }
}

function clearHintTab(tabId) {
  if (tabId == null) return;
  try {
    browser.tabs.sendMessage(tabId, { type: "sg:redetect-hint-clear" }).catch(() => {});
  } catch (e) { /* tab is gone */ }
}

function clearWatch(key, tellApp) {
  const watch = redetectWatches.get(String(key));
  if (!watch) return false;
  redetectWatches.delete(String(key));
  if (watch.timer) clearTimeout(watch.timer);
  if (watch.collectTimer) clearTimeout(watch.collectTimer);
  clearHintTab(watch.tabId);
  if (tellApp) {
    sendRaw({ v: 2, type: "redetect.timeout", job_id: watch.jobId,
              nonce: watch.nonce, page_url: watch.pageUrl });
  }
  return true;
}

function clearRedetectWatches() {
  for (const key of Array.from(redetectWatches.keys())) clearWatch(key, false);
}

async function focusPageTab(pageUrl) {
  const target = stripHash(pageUrl);
  let tabs = [];
  try {
    if (typeof browser.tabs.query === "function") {
      tabs = await browser.tabs.query({});
    }
  } catch (e) { tabs = []; }
  const tab = (tabs || []).find((t) => stripHash(t.url) === target);
  if (tab && tab.id != null) {
    try { await browser.tabs.update(tab.id, { active: true }); } catch (e) { /* ignore */ }
    if (tab.windowId != null && browser.windows && browser.windows.update) {
      try { await browser.windows.update(tab.windowId, { focused: true }); } catch (e) { /* ignore */ }
    }
    return tab.id;
  }
  try {
    const created = await browser.tabs.create({ url: target });
    return created && created.id != null ? created.id : null;
  } catch (e) {
    return null;
  }
}

function startRedetectWatch(msg) {
  const pageUrl = stripHash(msg.page_url);
  const found = findRedetectStream(msg);
  if (!pageUrl) return false;
  clearWatch(msg.job_id, false);
  const watch = {
    jobId: msg.job_id, nonce: msg.id, pageUrl,
    startedAt: Date.now(), tabId: null, timer: null, sent: false,
    oldUrl: String(msg.stream_key || ""),        // the job's own playlist
  };
  watch.timer = setTimeout(() => clearWatch(msg.job_id, true), REDETECT_WATCH_MS);
  redetectWatches.set(String(msg.job_id), watch);
  focusPageTab(pageUrl).then((tabId) => {
    if (!redetectWatches.has(String(msg.job_id))) return;
    if (tabId != null) {
      watch.tabId = tabId;
      hintTab(tabId, REDETECT_HINT);
    }
  }).catch(() => {});
  log("waiting for a fresh link on", pageUrl,
      found ? "(old playlist ignored)" : "");
  return true;
}

// 0.4.0: every playlist seen within REDETECT_COLLECT_MS after the first one
// goes to the app in one message; a re-signed one counts once (newest link)
function maybeRedetectCapture(entry) {
  if (!entry || !redetectWatches.size) return;
  const page = stripHash(entry.pageUrl);
  const at = entry.at || 0;
  for (const watch of Array.from(redetectWatches.values())) {
    if (watch.pageUrl !== page) continue;
    if (watch.tabId != null && entry.tabId != null
        && String(entry.tabId) !== String(watch.tabId)) continue;
    if (at < watch.startedAt) continue;
    if (watch.sent) continue;
    if (!watch.collected) {
      watch.collected = new Map();
      watch.collectTimer = setTimeout(() => sendCollected(watch), REDETECT_COLLECT_MS);
    }
    watch.collected.set(entry.key || entry.playlistUrl, entry);
  }
}

function sendCollected(watch) {
  if (redetectWatches.get(String(watch.jobId)) !== watch || watch.sent) return;
  watch.sent = true;
  watch.collectTimer = null;
  clearWatch(watch.jobId, false);
  // earlier addresses too; the job's own playlist first
  // (its master may share one key with its qualities)
  const own = namingValues(watch.oldUrl);
  const all = Array.from(watch.collected.values()).flatMap(withEarlier);
  const streams = all.filter((e) => watch.oldUrl && namingValues(e.playlistUrl) === own)
    .concat(all.filter((e) => !(watch.oldUrl && namingValues(e.playlistUrl) === own)))
    .map((entry) => ({
    playlistUrl: entry.playlistUrl,
    kind: entry.kind || "hls",
    capture: entry.capture || {},
    pageUrl: stripHash(entry.pageUrl),
    pageTitle: entry.pageTitle || "",
  }));
  sendToApp({
    v: 2, type: "stream.detected", for_job: watch.jobId,
    page: { url: streams[0].pageUrl, title: streams[0].pageTitle },
    // the first playlist seen, for an app older than 0.4.0's list
    stream: streams[0],
    streams,
  });
}

function onRedetectTabUpdated(tabId, changeInfo) {
  if (!changeInfo || changeInfo.status !== "complete") return;
  for (const watch of redetectWatches.values()) {
    if (watch.tabId === tabId) hintTab(tabId, REDETECT_HINT);
  }
}

function handleAppCommand(msg) {
  if (!msg || !msg.type) return;
  // 0.6.0: the app's answer about a download taken over from Firefox
  if ((msg.type === "download.taken" || msg.type === "download.release") &&
      typeof handleOfferAnswer === "function") {
    handleOfferAnswer(msg);
    return;
  }
  if (msg.type === "redetect.request") {
    const started = startRedetectWatch(msg);
    sendRaw({
      v: 2, type: "redetect.ack", re: msg.id,
      job_id: msg.job_id, found: !!started,
    });
    return;
  }
  if (msg.type === "redetect.cancel") {
    const nonce = msg.nonce;
    let cleared = false;
    if (msg.job_id != null) cleared = clearWatch(msg.job_id, false);
    if (!cleared && nonce) {
      for (const [key, watch] of redetectWatches) {
        if (watch.nonce === nonce) {
          clearWatch(key, false);
          cleared = true;
          break;
        }
      }
    }
    if (msg.id != null) {
      sendRaw({ v: 2, type: "ack", re: msg.id, ok: cleared });
    }
  }
}

function notify(title, message) {
  log(title, message);
}
