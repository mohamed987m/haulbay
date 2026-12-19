/* Active-only HLS detection. No listener exists while dormant. */

"use strict";

// 0.3.1: decide by the URL PATH (query ignored) and the content type only
const MEDIA_PATH_RE = /\.(ts|m4s|mp4|m4a|aac|jpe?g|png|webp|vtt)$/i;
const PLAYLIST_PATH_RE = /\.m3u8?$/i;
let streamListeners = null;

function headersToObject(list) {
  const out = {};
  for (const h of list || []) {
    if (h && h.name) out[h.name] = h.value;
  }
  return out;
}

function userAgentOf(headers) {
  for (const h of headers || []) {
    if (/^user-agent$/i.test(h.name)) return h.value;
  }
  return "";
}

function captureHeaders(details) {
  const list = (details.requestHeaders || []).filter(
    (h) => h.name && !/^(host|content-length|connection|accept-encoding)$/i.test(h.name));
  return { headers: headersToObject(list), userAgent: userAgentOf(list),
           capturedAt: Date.now() };
}

function remember(requestId, entry) {
  state.requestHeaders.set(requestId, entry);
  while (state.requestHeaders.size > state.maxRequestCache) {
    const oldest = state.requestHeaders.keys().next().value;
    state.requestHeaders.delete(oldest);
  }
}

function pathOf(url) {
  try {
    return new URL(url).pathname || "";
  } catch (e) {
    return String(url || "").split(/[?#]/)[0];
  }
}

function isHlsResponse(url, ctype) {
  const path = pathOf(url);
  if (MEDIA_PATH_RE.test(path)) return false;  // segments, images, subtitles
  return /mpegurl/.test(ctype) || PLAYLIST_PATH_RE.test(path);
}

// 0.5.0: a static DASH manifest
function isDashResponse(url, ctype) {
  return /dash\+xml/.test(ctype || "") || /\.mpd$/i.test(pathOf(url));
}

// ---- 0.4.0: a re-signed playlist is the same entry. The key uses the
// app's rules (app/hls/keys.stable_url_key, app/privacy/urlparts); a test
// keeps these three lists equal to the app's.
const VOLATILE_QUERY_PARAMS = new Set([
  "sig", "signature", "expire", "expires", "session", "sessionid",
  "sess", "token", "key", "nonce", "hdnts", "hdntl", "akamai_token",
  "policy", "st", "e", "id", "lm", "range", "ip", "client", "version",
]);
const PATH_VOLATILE_KEYS = new Set([
  "sig", "lsig", "signature", "sig2", "expire", "expires", "ei", "ip",
  "ipbits", "mt", "met", "lmt", "noclen", "keepalive", "minver", "smsreg",
  "cap", "vph", "vb", "sbp", "alr", "fstar", "sparams", "pcm2", "pcm2cms",
  "sum", "gir", "dur", "clen", "mm", "mn", "ms", "mv", "pl", "c", "cver",
  "cbr", "cbrver", "rn", "rbuf", "htx", "srfvp", "requiressl", "lm",
  "range", "ranges", "source",
]);
const PATH_KEEP_KEYS = new Set(["itag", "id", "xtags", "lang", "acont", "aitags", "mime"]);

function decodePart(text) {
  try {
    return decodeURIComponent(text);
  } catch (e) {
    return text;
  }
}

// the path without its rotating key/value pairs ("key:value" for kept pairs)
function stablePathSegments(path) {
  const segs = String(path || "").split("/").map(decodePart).filter((x) => x);
  const out = [];
  for (let i = 0; i < segs.length; i++) {
    const name = segs[i].toLowerCase();
    if (PATH_VOLATILE_KEYS.has(name) || PATH_KEEP_KEYS.has(name)) {
      const value = i + 1 < segs.length ? segs[i + 1] : "";
      i += 1;
      if (!PATH_VOLATILE_KEYS.has(name)) out.push(name + ":" + value);
      continue;
    }
    out.push(segs[i]);
  }
  return out;
}

function stableKeyOf(url) {
  const m = /^([a-z][a-z0-9+.-]*):\/\/([^/?#]*)([^?#]*)(?:\?([^#]*))?/i.exec(String(url || ""));
  if (!m) return String(url || "");
  const stable = [];
  for (const piece of (m[4] || "").split("&")) {
    const eq = piece.indexOf("=");
    if (eq < 0) continue;
    const name = decodePart(piece.slice(0, eq).replace(/\+/g, " ")).toLowerCase();
    const value = decodePart(piece.slice(eq + 1).replace(/\+/g, " "));
    if (!value || VOLATILE_QUERY_PARAMS.has(name)) continue;
    stable.push([name, value]);
  }
  stable.sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0));
  return JSON.stringify([m[1].toLowerCase(), m[2].toLowerCase(),
                         stablePathSegments(m[3]), stable]);
}

// ---- 0.4.0: what kind of response is this? (pure, tested under quickjs)
const SEGMENT_PATH_RE = /\.(ts|m4s|m4v|m4a|aac|cmfv|cmfa)$/i;
const SEGMENT_TYPE_RE = /^(video\/mp2t|video\/iso\.segment|audio\/iso\.segment)/;
const RECENT_MEDIA = 5;

// "hls" (a playlist, reported to the app), "segment" (a part of a stream,
// ignored), "media" (a video/audio request that is not a stream - a plain
// file, not reported) or "" (anything else)
function classifyResponse(details) {
  const url = details.url || "";
  const ctype = contentTypeOf(details);
  if (isHlsResponse(url, ctype)) return "hls";
  if (isDashResponse(url, ctype)) return "dash";
  const path = pathOf(url);
  if (SEGMENT_TYPE_RE.test(ctype) || SEGMENT_PATH_RE.test(path)) return "segment";
  const mediaType = /^(video|audio)\//.test(ctype);
  if (details.type === "media" || mediaType) return "media";
  return "";
}

function hostOf(url) {
  try {
    return new URL(url).host || "";
  } catch (e) {
    // no URL object (or a strange URL): the part between "//" and the path
    const m = /^[a-z][a-z0-9+.-]*:\/\/(?:[^@/?#]*@)?([^/?#]*)/i.exec(String(url || ""));
    return m ? m[1] : "";
  }
}

// counts per kind and the last few unreported media requests of a tab, in
// memory only (never written to disk or to a log): host, type and status -
// never a path, a query or a header
function noteResponse(tabId, kind, details) {
  if (!kind || tabId == null || tabId < 0) return;
  let m = state.media.get(tabId);
  if (!m) {
    m = { hls: 0, media: 0, segments: 0, recent: [] };
    state.media.set(tabId, m);
  }
  if (kind === "hls") m.hls += 1;
  else if (kind === "segment") m.segments += 1;
  else if (kind === "media") {
    m.media += 1;
    m.recent.push({ host: hostOf(details.url), type: contentTypeOf(details).split(";")[0],
                    status: details.statusCode || 0 });
    while (m.recent.length > RECENT_MEDIA) m.recent.shift();
  }
}

// what the popup shows about the tab's media requests
function mediaFacts(tabId) {
  const m = state.media.get(tabId) || { hls: 0, media: 0, segments: 0, recent: [] };
  const streams = (state.streams.get(tabId) || new Map()).size;
  return {
    hls: m.hls, media: m.media, segments: m.segments,
    recent: m.recent.slice(),
    plainFile: m.media > 0 && streams === 0,
    pieces: typeof piecesFacts === "function" ? piecesFacts(tabId) : [],
  };
}

// ---- 0.4.0: the size of a stream, asked from the app once per stream
// (the extension never computes one; the app samples the parts)
function sizeOf(streamId) {
  return state.sizes.get(streamId) || null;
}

function requestSizes(tabId, tabUrl) {
  if (!state.active) return;
  const wanted = streamsForTab(tabId, tabUrl).filter((s) => !state.sizes.has(s.streamId));
  if (!wanted.length) return;
  const perTab = state.streams.get(tabId) || new Map();
  for (const s of wanted) state.sizes.set(s.streamId, { state: "pending" });
  sendToApp({
    type: "size.request",
    streams: wanted.map((s) => {
      const entry = perTab.get(s.streamId) || {};
      return { streamId: s.streamId, playlistUrl: s.playlistUrl, capture: entry.capture };
    }),
  }).then((res) => {
    const answers = new Map();
    if (res && res.type === "size.result" && Array.isArray(res.sizes)) {
      for (const a of res.sizes) if (a && a.streamId) answers.set(a.streamId, a);
    }
    for (const s of wanted) {
      const a = answers.get(s.streamId);
      // no answer (an older app, a timeout, a refused link): show nothing
      state.sizes.set(s.streamId, a && a.total
        ? { state: "done", total: a.total, quality: a.quality || 0,
            // the quality measured; untrusted text, capped
            label: typeof a.label === "string" && /^(\d{2,5}p\d{0,3}|\d+k)$/.test(a.label)
              ? a.label : "" }
        : { state: "none" });
    }
  });
}

// a master and its qualities can share one key, so a merged
// entry keeps its earlier different addresses (MAX_EARLIER). namingValues
// (id=, /source/N/) only orders a re-detect: the job's own playlist first
const MAX_EARLIER = 4;

function namingValues(url) {
  const query = (/\?([^#]*)/.exec(String(url || "")) || [])[1] || "";
  const ids = query.split("&").filter((p) => /^id(=|$)/i.test(p)).map(decodePart);
  const segs = pathOf(url).split("/").map(decodePart);
  const sources = segs.filter((x, i) => i > 0 && segs[i - 1].toLowerCase() === "source");
  return ids.sort().join("&") + "|" + sources.join("/");
}

// the earlier addresses an entry keeps when `url` replaces it: newest first,
// each different address once, never `url` itself (third look: a token-only
// difference may be the master; an expired copy just fails in the app)
function earlierAddresses(prev, url) {
  if (!prev) return [];
  const seen = new Set([url]);
  const own = { playlistUrl: prev.playlistUrl, capture: prev.capture, at: prev.at,
                resourceType: prev.resourceType };
  return [own].concat(prev.older || [])
    .filter((o) => !seen.has(o.playlistUrl) && seen.add(o.playlistUrl)).slice(0, MAX_EARLIER);
}

// an entry, then its earlier addresses as entries of their own (same frame)
function withEarlier(s) {
  return [s].concat((s.older || []).map((o) => Object.assign({}, s, o)));
}

// what is older than `since` goes from an entry's earlier addresses too
function pruneEarlier(entry, since) {
  const kept = (entry.older || []).filter((o) => (o.at || 0) >= since);
  if (kept.length !== (entry.older || []).length) entry.seen = entry.different = kept.length + 1;
  entry.older = kept;      // the popup's counts say what is left
}

function isMasterEntry(streamId) {
  return /master/i.test(pathOf(streamId));
}

// Heuristic: a path that says "master" is probably the master playlist the
// app needs, so it is evicted last while a non-master entry can go instead.
function evictOldest(perTab) {
  let victim = null;
  for (const sid of perTab.keys()) {
    if (!isMasterEntry(sid)) {
      victim = sid;
      break;
    }
  }
  if (victim === null) victim = perTab.keys().next().value;
  perTab.delete(victim);
}

function contentTypeOf(details) {
  for (const h of details.responseHeaders || []) {
    if (/^content-type$/i.test(h.name || "")) return (h.value || "").toLowerCase();
  }
  return "";
}

async function tabInfo(tabId) {
  try {
    const tab = await browser.tabs.get(tabId);
    return { url: tab.url || "", title: tab.title || "" };
  } catch (e) {
    return null;
  }
}

function badgeForTab(tabId) {
  const n = (state.streams.get(tabId) || new Map()).size;
  try {
    if (n > 0) {
      browser.browserAction.setBadgeText({ text: String(n), tabId }).catch(() => {});
      browser.browserAction.setBadgeBackgroundColor({ color: "#c2410c", tabId }).catch(() => {});
    } else {
      browser.browserAction.setBadgeText({ text: "", tabId }).catch(() => {});
    }
  } catch (e) { /* optional */ }
}

async function maybeCapture(details) {
  if (!state.active) return;
  const url = details.url || "";
  const ctype = contentTypeOf(details);
  // DASH only toward an app that lists it (an older app would read it as HLS)
  const dash = !isHlsResponse(url, ctype) && isDashResponse(url, ctype) &&
    typeof appHasFeature === "function" && appHasFeature("dash");
  if (!dash && !isHlsResponse(url, ctype)) return;
  const tabId = details.tabId;
  if (tabId < 0) return;
  const stored = state.requestHeaders.get(details.requestId) || {};
  const capture = stored.capture || captureHeaders(details);
  const info = await tabInfo(tabId);
  const pageUrl = (info && info.url) || "";
  const pageTitle = (info && info.title) || "";
  let perTab = state.streams.get(tabId);
  if (!perTab) {
    perTab = new Map();
    state.streams.set(tabId, perTab);
  }
  // a re-signed link replaces its entry (the id the popup knows stays)
  const key = stableKeyOf(url);
  let streamId = url;
  for (const [sid, known] of perTab) {
    if (known.key === key) {
      streamId = sid;
      break;
    }
  }
  const isNew = !perTab.has(streamId);
  const prev = perTab.get(streamId);
  const older = earlierAddresses(prev, url);
  // what the popup row stands for (counts only, never an address)
  const again = prev && [prev].concat(prev.older || []).some((o) => o.playlistUrl === url);
  const entry = {
    streamId, key, playlistUrl: url, kind: dash ? "dash" : "hls",
    tabId, pageUrl, pageTitle, frameId: details.frameId || 0,   // 16G: the frame it came from
    frame: frameFacts(details, (info && info.url) || pageUrl),   // diag F1, no address kept
    tabUrlAtCapture: (info && info.url) || pageUrl,
    resourceType: details.type,
    capture, at: Date.now(), older,
    seen: ((prev && prev.seen) || 0) + 1,
    different: ((prev && prev.different) || 0) + (again ? 0 : 1),
  };
  perTab.set(streamId, entry);
  if (isNew) {
    while (perTab.size > state.maxStreamsPerTab) {
      evictOldest(perTab);
    }
    log("captured HLS stream in tab", tabId);
    badgeForTab(tabId);
  }
  if (typeof maybeRedetectCapture === "function") {
    maybeRedetectCapture(entry);
  }
}

// how deep a request's frame sits (0, 1, 2 = "2 or
// more") and whether its site differs from the tab's (null: unknown). Firefox
// names the ancestors; Chromium only the parent frame and the initiator.
function originOf(url) {
  const m = /^[a-z][a-z0-9+.-]*:\/\/[^/?#]*/i.exec(String(url || ""));
  return m ? m[0].toLowerCase() : "";
}

function frameFacts(details, tabUrl) {
  const ancestors = details.frameAncestors;
  const parent = details.parentFrameId;
  const depth = Array.isArray(ancestors) ? ancestors.length
    : !details.frameId ? 0 : (parent === 0 ? 1 : (parent > 0 ? 2 : null));
  const top = originOf(Array.isArray(ancestors) && ancestors.length
    ? ancestors[ancestors.length - 1].url : tabUrl);
  const own = originOf(details.frameId ? (details.documentUrl || details.initiator) : top);
  return { depth: depth == null ? null : Math.min(depth, 2), cross: own && top ? own !== top : null };
}

function onBeforeSend(details) {
  if (!state.active) return;
  // 0.6.0: a top-level POST is never taken over (it cannot be replayed)
  if (typeof noteRequestMethod === "function") noteRequestMethod(details);
  try {
    remember(details.requestId, {
      capture: captureHeaders(details),
      tabId: details.tabId,
      url: details.url,
      frameId: details.frameId,
      at: Date.now(),
    });
  } catch (e) { /* ignore */ }
}

function onCompleted(details) {
  state.requestHeaders.delete(details.requestId);
}

function onError(details) {
  state.requestHeaders.delete(details.requestId);
}

// a new top-level HTML document in the tab (a reload gives
// the same address, so onTabUpdated sees no change); a download answer
// (attachment, not HTML) is no new page
function isTopPageLoad(details) {
  if (details.type !== "main_frame" || details.frameId !== 0) return false;
  const status = details.statusCode || 0;
  if (status === 304) return true;     // the cached page revalidated: never a download
  if (status < 200 || status > 299) return false;
  if (!/^(text\/html|application\/xhtml)/.test(contentTypeOf(details))) return false;
  return !(details.responseHeaders || []).some((h) =>
    /^content-disposition$/i.test(h.name || "") && /^\s*attachment/i.test(h.value || ""));
}

function onHeaders(details) {
  if (!state.active) return;
  if (isTopPageLoad(details)) forgetPage(details.tabId, Date.now());
  // a frame that loads another page forgets its own subtitle files
  if (details.type === "sub_frame" && typeof forgetSubtitles === "function") {
    forgetSubtitles(details.tabId, Date.now(), details.frameId || 0);
  }
  noteResponse(details.tabId, classifyResponse(details), details);
  maybeCapture(details).catch(() => {});
  if (typeof noteFile === "function") noteFile(details).catch(() => {});   // 0.5.0
  if (typeof noteCandidate === "function") noteCandidate(details);          // 0.5.0, E34
  if (typeof noteSubtitle === "function") noteSubtitle(details);
}

function onTabUpdated(tabId, changeInfo) {
  if (!state.active) return;
  if (typeof onRedetectTabUpdated === "function") {
    onRedetectTabUpdated(tabId, changeInfo);
  }
  if (!changeInfo.url) return;
  // a #fragment never makes another page (as openDownloadForTab says)
  const page = noFragment(changeInfo.url);
  const samePage = state.pageUrl.get(tabId) === page;
  state.pageUrl.set(tabId, page);
  if (samePage) return;
  forgetPage(tabId, Date.now());
}

// a new page in the tab: forget what was caught more than 2 s before it
// (the new page's first requests may come just before the event)
function forgetPage(tabId, navAt) {
  const perTab = state.streams.get(tabId);
  if (perTab) {
    for (const [sid, entry] of perTab) {
      if ((entry.at || 0) < navAt - 2000) perTab.delete(sid);
      else pruneEarlier(entry, navAt - 2000);
    }
    badgeForTab(tabId);           // the toolbar count follows
  }
  state.media.delete(tabId);      // a new page: new counts
  state.candidates.delete(tabId); // never the old page's requests
  state.files.delete(tabId);
  state.pieces.delete(tabId);
  if (typeof forgetSubtitles === "function") forgetSubtitles(tabId, navAt);
  for (const [rid, entry] of state.requestHeaders) {
    // only this tab's: another tab's request may still wait for its answer
    if (entry && entry.capture && entry.tabId === tabId && (entry.at || 0) < navAt - 2000) {
      state.requestHeaders.delete(rid);
    }
  }
}

function onTabRemoved(tabId) {
  state.streams.delete(tabId);
  state.media.delete(tabId);
  state.files.delete(tabId);
  state.pieces.delete(tabId);
  state.candidates.delete(tabId);
  state.subtitles.delete(tabId);
  state.pageUrl.delete(tabId);
}

// attached once, when the script loads (a Chromium worker
// gets only the listeners added at its start); idle while dormant or when
// the app turned detection off
function registerStreamListeners() {
  if (state.listenersRegistered) return;
  const live = (fn) => (...args) =>
    (state.active && state.config.detect_streams ? fn(...args) : undefined);
  streamListeners = {
    before: live(onBeforeSend),
    headers: live(onHeaders),
    done: live(onCompleted),
    error: live(onError),
    updated: live(onTabUpdated),
    removed: onTabRemoved,            // cleanup never waits on a switch
  };
  // Chromium only: Cookie, Referer, Origin and Authorization stay hidden
  // without "extraHeaders", a word Firefox does not have
  const sendOpts = ["requestHeaders"];
  const names = browser.webRequest.OnBeforeSendHeadersOptions;
  if (names && names.EXTRA_HEADERS) sendOpts.push(names.EXTRA_HEADERS);
  browser.webRequest.onBeforeSendHeaders.addListener(
    streamListeners.before, { urls: ["<all_urls>"] }, sendOpts);
  browser.webRequest.onCompleted.addListener(
    streamListeners.done, { urls: ["<all_urls>"] });
  browser.webRequest.onErrorOccurred.addListener(
    streamListeners.error, { urls: ["<all_urls>"] });
  browser.webRequest.onHeadersReceived.addListener(
    streamListeners.headers,
    { urls: ["<all_urls>"],
      types: ["main_frame", "sub_frame", "xmlhttprequest", "media", "object", "other"] },
    ["responseHeaders"]);
  browser.tabs.onUpdated.addListener(streamListeners.updated);
  browser.tabs.onRemoved.addListener(streamListeners.removed);
  state.listenersRegistered = true;
}

// the app gone: every cache goes; the listeners stay attached, idle
function deactivateStreams() {
  // each tab's own count goes (a call without a tab never cleared one)
  for (const tabId of state.streams.keys()) {
    try { browser.browserAction.setBadgeText({ text: "", tabId }).catch(() => {}); } catch (e) {}
  }
  state.streams.clear();
  state.requestHeaders.clear();
  state.pageUrl.clear();
  state.media.clear();
  state.sizes.clear();
  state.files.clear();            // no captured headers kept
  state.candidates.clear();
  state.subtitles.clear();
}

function streamsForTab(tabId, tabUrl) {
  const perTab = state.streams.get(tabId);
  if (!perTab) return [];
  const currentUrl = tabUrl || "";
  return Array.from(perTab.values())
    .filter((s) => !currentUrl || !s.tabUrlAtCapture ||
            noFragment(s.tabUrlAtCapture) === noFragment(currentUrl))
    .map((s) => ({
      streamId: s.streamId,
      playlistUrl: s.playlistUrl,
      kind: s.kind,
      pageUrl: s.pageUrl,
      pageTitle: s.pageTitle,
      at: s.at,
      tabUrlAtCapture: s.tabUrlAtCapture,
      size: sizeOf(s.streamId),
      seen: s.seen || 1, different: s.different || 1,
    }));
}

// only the streams of the frame whose video changed (an ad
// frame's video never clears the player frame's stream)
// `since` = how long ago the new video began loading; what
// was caught from then on (its master) stays, the 2 s margin as before
function clearForVideoChanged(tabId, frameId, since) {
  const navAt = Date.now() - (since || 0);
  const perTab = state.streams.get(tabId);
  if (perTab) {
    for (const [sid, entry] of perTab) {
      if ((entry.frameId || 0) !== (frameId || 0)) continue;
      if ((entry.at || 0) < navAt - 2000) perTab.delete(sid);
      else pruneEarlier(entry, navAt - 2000);
    }
  }
  if (typeof forgetSubtitles === "function") forgetSubtitles(tabId, navAt, frameId || 0);
  badgeForTab(tabId);      // the toolbar count follows
}

function noFragment(url) {
  return String(url || "").split("#")[0];
}

// nothing was caught on the tab; the app reads the
// page itself. The tab's own address and title only, never a cookie or header.
// shortcut: the tab's page, not an embedded player's frame; send the frame's
// address too if a page that needs it is seen
async function openPageInApp(tabId, pageTitle) {
  const info = await tabInfo(tabId);
  const url = (info && info.url) || "";
  if (!/^https?:\/\//i.test(url)) return { ok: false, error: "no-streams" };
  const res = await sendToApp({ type: "page.open",
    page: { url, title: (info && info.title) || pageTitle || "" }, diag: titleFacts(info, pageTitle) });
  // the app is still reading the page, so the button says so
  return res && res.ok ? Object.assign({}, res, { reading: true }) : res;
}

// where the title came from (yes/no and fixed words only)
function titleFacts(info, pageTitle) {
  const tab = !!(info && info.title);
  return { titleFrom: tab ? "tab" : (pageTitle ? "frame" : "none"), tabTitle: tab,
           frameTitle: !!pageTitle };
}

async function openDownloadForTab(tabId, streamId, position, duration, pageUrl, pageTitle,
                                  click) {
  if (!state.active) {
    if (typeof notify === "function") notify("Haulbay app not connected", "Start the Haulbay app first.");
    return { ok: false, error: "app-not-running" };
  }
  const perTab = state.streams.get(tabId);
  let entries = perTab ? Array.from(perTab.values()) : [];
  if (!entries.length && typeof appHasFeature === "function" && appHasFeature("sniff")) {
    // no stream was seen; the app checks the candidates' first bytes
    entries = candidatesForTab(tabId).map((c, n) => Object.assign(
      { streamId: `candidate-${n}`, kind: "hls", candidate: true, resourceType: "xmlhttprequest" }, c));
  }
  if (!entries.length) return { ok: false, error: "no-streams" };
  const info = await tabInfo(tabId);
  const chosen = streamId && perTab && perTab.has(streamId) ? perTab.get(streamId) : null;
  const tabUrl = (info && info.url) || pageUrl || "";
  const picked = chosen ? [chosen] : entries;
  // after every entry, their earlier addresses (a master)
  const streams = picked.concat(picked.flatMap(withEarlier).filter((s) => !picked.includes(s)))
    .filter((s) => s.playlistUrl)
    // DASH only while the app lists it (it may have changed)
    .filter((s) => s.kind !== "dash" || appHasFeature("dash"))
    // a fragment (#...) never makes another page
    .filter((s) => !tabUrl || !s.tabUrlAtCapture || noFragment(s.tabUrlAtCapture) === noFragment(tabUrl))
    .slice(0, 8)
    .map((s) => ({
      streamId: s.streamId,
      playlistUrl: s.playlistUrl,
      kind: s.kind,
      capture: s.capture,
      resourceType: s.resourceType,
      at: s.at,
      candidate: s.candidate === true ? true : undefined,
      diag: s.frame ? {     // the add-on's facts for the log
        depth: s.frame.depth, cross: s.frame.cross,
        clickFrame: click ? s.frameId === click.frameId : null,
        ageS: Math.min(9999, Math.max(0, Math.round((Date.now() - s.at) / 1000))),
        loads: Math.min(99, s.seen || 1),
      } : undefined,
    }));
  // nothing left after the filters is "no streams" too,
  // so the player's own file is tried instead of an empty Download window
  if (!streams.length) return { ok: false, error: "no-streams" };
  const title = (info && info.title) || pageTitle || "video";
  const page = (info && info.url) || pageUrl || "";
  const res = await sendToApp({
    type: "stream.detected",
    tabId,
    position: position == null ? null : position,
    streamId: chosen ? chosen.streamId : "",
    page: { url: page, title },
    video: { duration: duration || null },
    streams,
    diag: Object.assign(titleFacts(info, pageTitle),    // never a title or address
                        click ? { depth: click.depth, cross: click.cross } : {}),
    // the subtitle files the page loaded (an older app ignores them)
    subtitles: typeof subtitlesForTab === "function" ? subtitlesForTab(tabId) : [],
  });
  if (!res.ok && (res.error === "app-not-running" || res.error === "timeout")) {
    if (typeof notify === "function") notify("Haulbay app not connected", "Start the Haulbay app first.");
  }
  return res;
}

registerStreamListeners();
