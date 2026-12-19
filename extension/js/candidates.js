/* Requests that may be a hidden playlist (no
 * .m3u8 path, a text or octet-stream type). Headers only, memory only, at
 * most 4 per tab. They are sent ONLY when the user asks for a download on a
 * tab where no stream was seen, and only to an app whose welcome lists
 * "sniff"; the app reads their first bytes and keeps only "#EXTM3U". */

"use strict";

const CANDIDATES_PER_TAB = 4;
const CANDIDATE_MAX_BYTES = 2 * 1024 * 1024;
const CANDIDATE_TYPES = /^(|text\/plain|application\/octet-stream|binary\/octet-stream)$/;
const STATIC_EXT_RE = /\.(js|mjs|css|png|jpe?g|gif|webp|svg|ico|woff2?|ttf|json|html?|map|xml|txt|wasm|m3u8|mpd|ts|m4s|mp4|aac|vtt)$/i;

function isCandidate(details) {
  if (details.type !== "xmlhttprequest" && details.type !== "other") return false;
  if ((details.method || "GET").toUpperCase() !== "GET") return false;
  if (details.statusCode !== 200 && details.statusCode !== 206) return false;
  if (classifyResponse(details)) return false;        // a playlist, a part or media
  if (classifyFile(details)) return false;
  if (!CANDIDATE_TYPES.test(contentTypeOf(details).split(";")[0].trim())) return false;
  const length = headerValue(details, "content-length").trim();
  if (length && (!/^\d+$/.test(length) || Number(length) <= 16 ||
                 Number(length) > CANDIDATE_MAX_BYTES)) return false;    // 16 bytes: a key
  return !STATIC_EXT_RE.test(pathOf(details.url || ""));
}

function noteCandidate(details) {
  const tabId = details.tabId;
  if (tabId == null || tabId < 0 || !isCandidate(details)) return;
  let perTab = state.candidates.get(tabId);
  if (!perTab) {
    perTab = new Map();
    state.candidates.set(tabId, perTab);
  }
  const key = String(details.url).split("?")[0];
  perTab.delete(key);                                  // the newest goes last
  const stored = state.requestHeaders.get(details.requestId) || {};
  perTab.set(key, { playlistUrl: details.url, capture: stored.capture || captureHeaders(details),
                    // the page it belongs to (never sent for another page);
                    // a frame's request belongs to the TOP page
                    tabUrlAtCapture: topDocument(details),
                    at: Date.now() });
  while (perTab.size > CANDIDATES_PER_TAB) perTab.delete(perTab.keys().next().value);
}

// the tab's top document of a request (the frame's own for frame 0); "" when
// a sub-frame request names no ancestors (then no page filter applies)
function topDocument(details) {
  // Chromium only: no documentUrl, originUrl or frameAncestors
  // at all; the tab's address, kept by onUpdated, is its top document.
  // shortcut: state.pageUrl is empty until the tab's next address change
  // (a restarted worker, a tab open before the app); "" then means no page
  // filter, as before C4. Seed it from tabs.query if that ever matters.
  if (details.documentUrl === undefined && details.originUrl === undefined &&
      details.frameAncestors === undefined) {
    return state.pageUrl.get(details.tabId) || "";
  }
  const ancestors = details.frameAncestors || [];
  if (ancestors.length) return ancestors[ancestors.length - 1].url || "";
  return details.frameId > 0 ? "" : (details.documentUrl || details.originUrl || "");
}

function candidatesForTab(tabId) {
  return Array.from((state.candidates.get(tabId) || new Map()).values());
}
