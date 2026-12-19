/* Haulbay link machine. Dormant until a real app welcome arrives. */

"use strict";

const NATIVE_HOST = "haulbay";
const RETRY_DELAYS = [1, 2, 4, 8, 10];
const HEARTBEAT_MS = 5000;
// 0.4.0: two missed pings are tolerated, the third drops
// the link; silence is judged on the same scale
const MAX_MISSED_PINGS = 3;
const LINK_TIMEOUT_MS = (MAX_MISSED_PINGS + 1) * HEARTBEAT_MS;
const REQUEST_TIMEOUT_MS = 8000;
// the app measures a size on its worker, one stream after another
const SIZE_TIMEOUT_MS = 30000;
const PING_TIMEOUT_MS = 2500;
// Windows only (a platform-specific spot): the port's host was started
// long before the click, so Windows lets it pass no right to come to the
// front; a host the browser starts at the click can. A message that opens a
// Haulbay window first sends one ping through such a host (it passes the
// right on before it forwards), and waits for it at most this long.
const FRONT_WAIT_MS = 1500;
// not "download.offer": its whole offer has OFFER_MS (takeover.js), so it
// cannot wait; such a window may still only flash
const FRONT_TYPES = new Set(["stream.detected", "page.open", "file.request"]);

function isWindows(info) {
  return !!info && info.os === "win";
}

const state = {
  port: null,
  active: false,
  windows: false,         // set once from runtime.getPlatformInfo
  dormantReason: "",
  pending: new Map(),
  requestSeq: 0,
  portState: "disconnected",
  lastTrafficAt: 0,
  lastPongAt: 0,
  lastPingResult: "none",
  lastPingError: "",
  missedPings: 0,
  reconnectAttempt: 0,
  reconnectDelay: 0,
  retryTimer: null,
  heartbeatTimer: null,
  config: { detect_streams: true },
  // streams/requestHeaders/pageUrl/... live in streams.js
  streams: new Map(),
  media: new Map(),      // 0.4.0: tabId -> media request counts (memory only)
  sizes: new Map(),      // 0.4.0: streamId -> the app's size answer
  files: new Map(),      // 0.5.0: tabId -> plain files seen (memory only)
  candidates: new Map(), // 0.5.0: tabId -> maybe hidden playlists
  subtitles: new Map(),  // tabId -> subtitle files the page loaded
  pieces: new Map(),     // tabId -> files fetched in pieces (shapes)
  filesHidden: 0,        // 0.5.0: files under 1 MiB not offered
  requestHeaders: new Map(),
  pageUrl: new Map(),     // tab -> its address without a #fragment
  maxStreamsPerTab: 8,
  maxRequestCache: 500,
  listenersRegistered: false,
  consent: false,         // the one-time notice was allowed
};

function log(...args) {
  if (globalThis.SG_DEBUG) console.log("[Haulbay]", ...args);
}

function extensionVersion() {
  try {
    return browser.runtime.getManifest().version || "";
  } catch (e) {
    return "";
  }
}

function diagnostics() {
  return {
    status: state.active ? "active" : "dormant",
    port: state.portState,
    reason: state.dormantReason,
    last_pong_age: state.lastPongAt
      ? Math.max(0, Math.round((Date.now() - state.lastPongAt) / 1000)) : null,
    reconnect_attempt: state.reconnectAttempt,
    reconnect_delay: state.reconnectDelay,
    last_ping: state.lastPingResult,
    last_ping_error: state.lastPingError,
    version: extensionVersion(),
  };
}

function clearTimers() {
  if (state.retryTimer) {
    clearTimeout(state.retryTimer);
    state.retryTimer = null;
  }
  if (state.heartbeatTimer) {
    clearInterval(state.heartbeatTimer);
    state.heartbeatTimer = null;
  }
}

function goDormant(reason) {
  const wasActive = state.active;
  state.active = false;
  state.dormantReason = reason || "not connected";
  state.portState = "disconnected";
  state.lastPingResult = reason || "not connected";
  if (state.heartbeatTimer) {
    clearInterval(state.heartbeatTimer);
    state.heartbeatTimer = null;
  }
  try {
    if (typeof clearRedetectWatches === "function") clearRedetectWatches();
  } catch (e) { /* no watches */ }
  try {
    if (typeof deactivateStreams === "function") deactivateStreams();
  } catch (e) { /* ignore */ }
  if (wasActive) log("extension dormant:", state.dormantReason);
}

function scheduleReconnect() {
  if (state.retryTimer) return;
  const idx = Math.min(state.reconnectAttempt, RETRY_DELAYS.length - 1);
  const seconds = RETRY_DELAYS[idx];
  state.reconnectAttempt += 1;
  state.reconnectDelay = seconds;
  log("reconnect attempt", state.reconnectAttempt, "in", seconds, "s");
  state.retryTimer = setTimeout(() => {
    state.retryTimer = null;
    connectApp();
  }, seconds * 1000);
}

function startHeartbeat() {
  if (state.heartbeatTimer) clearInterval(state.heartbeatTimer);
  state.heartbeatTimer = setInterval(() => {
    if (!state.active) return;
    if (Date.now() - state.lastTrafficAt > LINK_TIMEOUT_MS) {
      loseLink("heartbeat lost");
      return;
    }
    sendToApp({ type: "ping" }).then((res) => {
      if (res && res.ok !== false) {
        state.missedPings = 0;
        return;
      }
      state.missedPings += 1;
      if (state.missedPings >= MAX_MISSED_PINGS) loseLink("heartbeat lost");
    });
  }, HEARTBEAT_MS);
}

// the one way a link ends: dormant, the port closed, every pending request
// answered with `error`, then a reconnect is scheduled
function dropLink(reason, error) {
  goDormant(reason);
  // 0.6.0 (F2-1, fail open): the app is gone; Firefox resumes every download
  // it was still asked about
  if (typeof releaseOffers === "function") releaseOffers();
  const port = state.port;
  state.port = null;
  if (port) {
    try { port.disconnect(); } catch (e) { /* already gone */ }
  }
  for (const finish of state.pending.values()) {
    finish({ ok: false, error: error || "app-not-running" });
  }
  state.pending.clear();
  scheduleReconnect();
}

function loseLink(reason) {
  dropLink(reason, reason);
}

function activate(config) {
  state.active = true;
  state.dormantReason = "";
  state.portState = "connected";
  state.reconnectAttempt = 0;
  state.reconnectDelay = 0;
  state.lastPingResult = "ok";
  state.lastPingError = "";
  state.lastTrafficAt = Date.now();
  state.lastPongAt = state.lastTrafficAt;
  state.missedPings = 0;
  if (config && typeof config === "object") {
    state.config = Object.assign({ detect_streams: true }, config);
  }
  if (state.config.detect_streams && typeof registerStreamListeners === "function") {
    registerStreamListeners();
  }
  startHeartbeat();
  log("extension active");
}

// Chromium only (a platform-specific spot): a Manifest V3 add-on asks once,
// before it looks at any request or cookie (the Chrome store's rule).
// Firefox's add-on (Manifest V2) never asks: its install prompt covers it.
function consentNeeded() {
  const m = typeof browser.runtime.getManifest === "function" ? browser.runtime.getManifest() : null;
  return !!m && m.manifest_version === 3 && state.consent !== true;
}

// true when nothing must be asked or the answer kept earlier was Allow
function loadConsent() {
  if (!consentNeeded()) return Promise.resolve(true);
  if (!browser.storage || !browser.storage.local) return Promise.resolve(false);
  return browser.storage.local.get("consent").then((v) => {
    // an Allow given while this was read stays
    state.consent = state.consent === true || (!!v && v.consent === true);
    return state.consent;
  }, () => false);
}

function connectApp() {
  if (state.port) return state.port;
  if (state.retryTimer) {
    clearTimeout(state.retryTimer);
    state.retryTimer = null;
  }
  state.active = false;
  state.portState = "connecting";
  let port;
  try {
    port = browser.runtime.connectNative(NATIVE_HOST);
  } catch (e) {
    state.portState = "disconnected";
    state.lastPingResult = "connectNative-error";
    state.lastPingError = String(e && e.message || e);
    scheduleReconnect();
    return null;
  }
  state.port = port;
  state.portState = "connected";
  port.onMessage.addListener((msg) => {
    if (state.port === port) onAppMessage(msg);
  });
  port.onDisconnect.addListener(() => {
    if (state.port !== port) return;
    const reason = browser.runtime.lastError
      ? String(browser.runtime.lastError.message) : "native host closed";
    state.port = null;      // already closed: nothing to disconnect
    dropLink(reason, "app-not-running");
  });
  try {
    port.postMessage({
      v: 2, type: "hello", id: "h" + (++state.requestSeq),
      extension_version: extensionVersion(), protocol: 2,
    });
  } catch (e) {
    state.portState = "disconnected";
    state.lastPingError = String(e && e.message || e);
    scheduleReconnect();
  }
  return port;
}

function handleHostError(payload) {
  const error = (payload && payload.error) || "app-not-running";
  dropLink(String(error), error);
}

// 0.4.0: only the native host's own error (it has no
// type) or an explicit app-not-running error ends the link. A negative ack
// or an error about one message (an older app's "unknown-type") is just the
// answer to that request.
function isLinkFailure(msg) {
  if (msg.type === "error") return msg.code === "app-not-running";
  if (!msg.type) return msg.ok === false || msg.error === "app-not-running";
  return false;
}

function onAppMessage(msg) {
  if (!msg || typeof msg !== "object") return;
  state.lastTrafficAt = Date.now();
  if (isLinkFailure(msg)) {
    handleHostError(msg);
    return;
  }
  state.lastPongAt = state.lastTrafficAt;
  state.lastPingResult = "ok";
  state.lastPingError = "";

  if (msg.type === "welcome") {
    activate(msg.config || {});
  } else if (msg.type === "incompatible") {
    goDormant(msg.message || "The app is too old for this extension.");
  } else if (msg.type === "error") {
    state.lastPingError = String(msg.message || msg.code || "error");
  }

  const rid = msg.re != null ? String(msg.re) : (msg.id != null ? String(msg.id) : null);
  if (rid != null && state.pending.has(rid)) {
    const finish = state.pending.get(rid);
    state.pending.delete(rid);
    finish(msg);
    return;
  }
  if (typeof handleAppCommand === "function" && msg.type) {
    handleAppCommand(msg);
  }
}

function passFront(payload) {
  // no link: no fresh host either (it would start the app by itself)
  if (!state.windows || !state.active || !FRONT_TYPES.has(payload.type) || payload.for_job ||
      !browser.runtime.sendNativeMessage) return null;
  let sent;
  try {
    sent = Promise.resolve(browser.runtime.sendNativeMessage(NATIVE_HOST,
      { v: 2, type: "ping", id: "front" }));
  } catch (e) {
    return null;          // the port still carries the message
  }
  let timer = null;
  const cap = new Promise((resolve) => { timer = setTimeout(resolve, FRONT_WAIT_MS); });
  return Promise.race([sent.catch(() => null), cap]).then(() => clearTimeout(timer));
}

function sendToApp(payload) {
  const front = passFront(payload);
  return front ? front.then(() => postToApp(payload)) : postToApp(payload);
}

function postToApp(payload) {
  const port = state.port;
  if (!port || !state.active) {
    return Promise.resolve({ ok: false, error: "app-not-running" });
  }
  const type = payload.type || "ping";
  const id = String(++state.requestSeq);
  const msg = Object.assign({}, payload, { v: 2, type, id });
  return new Promise((resolve) => {
    let settled = false;
    const finish = (answer) => {
      if (settled) return;
      settled = true;
      state.pending.delete(id);
      clearTimeout(timer);
      if (type === "ping") {
        state.lastPingResult = answer && answer.ok === false
          ? String(answer.error || "error") : "ok";
        if (answer && answer.ok === false) state.lastPingError = String(answer.error || "");
      }
      if (answer && answer.type === "error") {
        // one message was refused (for example by an older app): an answer
        resolve(Object.assign({}, answer, { ok: false }));
        return;
      }
      resolve(answer && answer.ok !== undefined ? answer : { ok: true });
    };
    const timeout = type === "ping" ? PING_TIMEOUT_MS
      : (type === "size.request" ? SIZE_TIMEOUT_MS : REQUEST_TIMEOUT_MS);
    const timer = setTimeout(() => finish({ ok: false, error: "timeout" }), timeout);
    state.pending.set(id, finish);
    try {
      port.postMessage(msg);
    } catch (e) {
      finish({ ok: false, error: String(e && e.message || e) });
    }
  });
}
