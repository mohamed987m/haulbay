/* Plain files, by the user's own action only.
 *
 * - The tab's responses are classified from their HEADERS only (never a
 *   body): video/audio, an attachment, or octet-stream with a known file
 *   extension; never a playlist, a stream part, a frame or a web page.
 * - One entry per origin + path + total (+ ETag); at most 16 per tab; under
 *   1 MiB a file is not offered on its own, only counted.
 * - The popup lists them (names and sizes, never a query or a header); its
 *   "Download file" and the right-click entry "Download with Haulbay"
 *   send `file.request`, only to an app whose welcome lists "file"
 *  . Memory only.
 */

"use strict";

const FILE_MIN_BYTES = 1024 * 1024;
const FILES_PER_TAB = 16;
const FILE_MENU_ID = "haulbay-download-link";
const FILE_EXT_RE = /\.(mp4|m4v|mkv|webm|mov|avi|mp3|m4a|flac|wav|ogg|opus|zip|rar|7z|gz|tgz|xz|bz2|zst|iso|exe|msi|deb|rpm|apk|dmg|appimage|pdf|epub)$/i;

function headerValue(details, name) {
  const want = name.toLowerCase();
  for (const h of details.responseHeaders || []) {
    if ((h.name || "").toLowerCase() === want) return String(h.value || "");
  }
  return "";
}

function fileTotal(details) {
  if (details.statusCode === 206) {
    const m = /\/(\d+)\s*$/.exec(headerValue(details, "content-range"));
    return m ? Number(m[1]) : 0;
  }
  const n = headerValue(details, "content-length").trim();
  return /^\d+$/.test(n) ? Number(n) : 0;
}

function classifyFile(details) {
  const status = details.statusCode || 0;
  if (status !== 200 && status !== 206) return null;
  if (details.type === "main_frame" || details.type === "sub_frame") return null;
  const kind = classifyResponse(details);
  const ctype = contentTypeOf(details).split(";")[0].trim();
  // a .m4v / .m4a typed as plain video or audio may be a real
  // file; noteFile drops it when its frame plays a stream
  const maybeFile = /\.(m4v|m4a)$/i.test(pathOf(details.url || "")) &&
    !SEGMENT_TYPE_RE.test(ctype);
  if (kind === "hls" || (kind === "segment" && !maybeFile)) return null;
  const attachment = /^\s*attachment/i.test(headerValue(details, "content-disposition"));
  const media = /^(video|audio)\//.test(ctype);
  const octet = /^(application|binary)\/octet-stream$/.test(ctype) &&
    FILE_EXT_RE.test(pathOf(details.url || ""));
  if (!(media || attachment || octet)) return null;
  return { url: details.url, total: fileTotal(details),
           etag: headerValue(details, "etag").slice(0, 200), mime: ctype.slice(0, 100) };
}

function fileKey(url, total, etag) {
  try {
    const u = new URL(url);
    return `${u.origin}${u.pathname}|${total}|${etag}`;
  } catch (e) {
    return `${String(url).split("?")[0]}|${total}|${etag}`;
  }
}

function fileName(url) {
  const last = pathOf(url).split("/").pop() || "";
  try {
    return decodeURIComponent(last).slice(0, 200);
  } catch (e) {
    return last.slice(0, 200);
  }
}

// answers whose address carries their byte range ("<a>-<b>" as the
// last path part or a query value): a player that fetches ONE file in
// pieces. Memory only; the popup's diagnostics show their shape, never an
// address (the download of the whole file comes later).
const PIECE_RE = /^(?:bytes(?:=|%3[dD]))?(\d+)-(\d+)$/;   // app/files/piece_address.py
const PIECE_GROUPS_PER_TAB = 4;
const PIECE_MIN = 64 * 1024, PIECE_MAX = 64 * 1024 * 1024;   // what the app accepts
let pieceIds = 0;

function pieceOf(url) {
  // no URL object here (it is missing under some engines): the parts by hand
  const m0 = /^([a-z][a-z0-9+.-]*:\/\/[^/?#]+)([^?#]*)(\?[^#]*)?/i.exec(String(url || ""));
  if (!m0) return null;
  const origin = m0[1].toLowerCase();
  const search = m0[3] || "";
  const parts = m0[2].split("/");
  let m = PIECE_RE.exec(parts[parts.length - 1]);
  if (m) {
    parts[parts.length - 1] = "*";
    const key = origin + parts.join("/");
    return { start: Number(m[1]), end: Number(m[2]), where: "path", key, rest: key + search };
  }
  const pairs = search.slice(1).split("&");
  for (let i = 0; i < pairs.length; i++) {
    const eq = pairs[i].indexOf("=");
    if (eq < 0) continue;
    m = PIECE_RE.exec(pairs[i].slice(eq + 1));     // as written, never decoded (as the app)
    if (m) {
      const name = pairs[i].slice(0, eq);
      const rest = pairs.slice();
      rest[i] = name + "=*";
      return { start: Number(m[1]), end: Number(m[2]), where: "query",
               key: `${origin}${m0[2]}?${name}`, rest: `${origin}${m0[2]}?${rest.join("&")}` };
    }
  }
  return null;
}

function typeKind(details) {
  const ctype = contentTypeOf(details).split(";")[0].trim();
  if (/^video\//.test(ctype)) return "video";
  if (/^audio\//.test(ctype)) return "audio";
  if (/^(application|binary)\/octet-stream$/.test(ctype)) return "generic";
  return ctype ? "other" : "none";
}

// the piece's group (one file), or null when the answer is no piece
function notePiece(details) {
  const tabId = details.tabId;
  const status = details.statusCode || 0;
  if (tabId == null || tabId < 0 || (status !== 200 && status !== 206)) return null;
  const p = pieceOf(details.url || "");
  const length = headerValue(details, "content-length").trim();
  if (!p || p.end < p.start || !/^\d+$/.test(length)) return null;
  const asked = p.end - p.start + 1;
  const got = Number(length);
  if (got < 1 || got > asked) return null;      // "2019-2020" with a body is a name
  let groups = state.pieces.get(tabId);
  if (!groups) {
    groups = new Map();
    state.pieces.set(tabId, groups);
  }
  let g = groups.get(p.key);
  if (!g) {
    g = { id: "p" + (++pieceIds), where: p.where, rest: p.rest, pieces: 0, size: 0,
          statuses: [], kinds: [], attachment: false, fromZero: false, lastSeen: false,
          restSame: true, rangeHeader: false, upTo: -1, parts: p.key.split("/") };
  }
  groups.delete(p.key);         // the newest goes last; the oldest goes past the cap
  groups.set(p.key, g);
  while (groups.size > PIECE_GROUPS_PER_TAB) groups.delete(groups.keys().next().value);
  const stored = state.requestHeaders.get(details.requestId) || {};
  const sent = (stored.capture && stored.capture.headers) || {};
  const add = (list, v) => { if (list.indexOf(v) < 0 && list.length < 4) list.push(v); };
  g.pieces += 1;
  if (got === asked) g.size = Math.max(g.size, asked);
  else g.lastSeen = true;
  add(g.statuses, status);
  add(g.kinds, typeKind(details));
  g.attachment = g.attachment || /^\s*attachment/i.test(headerValue(details, "content-disposition"));
  g.fromZero = g.fromZero || p.start === 0;
  g.restSame = g.restSame && g.rest === p.rest;
  g.rangeHeader = g.rangeHeader || Object.keys(sent).some((k) => /^range$/i.test(k));
  // what a download of the whole file needs (the newest piece's request)
  g.upTo = Math.max(g.upTo, p.start + got - 1);
  g.url = details.url;
  g.capture = stored.capture || captureHeaders(details);
  g.referrer = details.documentUrl || "";
  g.frameId = details.frameId || 0;
  g.mime = contentTypeOf(details).split(";")[0].trim().slice(0, 100);
  g.at = Date.now();
  return g;
}

function newestPieces(tabId) {
  return Array.from((state.pieces.get(tabId) || new Map()).values()).reverse();
}

// a pieced file in the shape sendFileRequest takes (the app finds the end)
function piecedFile(g) {
  return { url: g.url, pageUrl: g.pageUrl || "", referrer: g.referrer, capture: g.capture,
           name: "", mime: g.mime, total: 0, etag: "", pageTitle: g.pageTitle || "",
           pieceSize: g.size, frameId: g.frameId };
}

// the files the popup may offer: a whole piece seen, the app's bounds, 1 MiB seen in all
function offeredPieces(tabId) {
  return newestPieces(tabId).filter((g) => g.size >= PIECE_MIN && g.size <= PIECE_MAX &&
                                           g.upTo + 1 >= FILE_MIN_BYTES);
}

// what the popup's diagnostics show: shapes only (no key, no address)
function piecesFacts(tabId) {
  const all = Array.from((state.pieces.get(tabId) || new Map()).values());
  const newest = all.length ? all[all.length - 1].parts : [];
  const differs = (parts) => parts.length !== newest.length ? Math.max(parts.length, newest.length)
    : parts.filter((x, i) => x !== newest[i]).length;
  return all.map((g) => ({
    where: g.where, pieces: g.pieces, size: g.size, statuses: g.statuses.slice(),
    kinds: g.kinds.slice(), attachment: g.attachment, fromZero: g.fromZero,
    lastSeen: g.lastSeen, restSame: g.restSame, rangeHeader: g.rangeHeader,
    upTo: g.upTo, diffParts: differs(g.parts),
  }));
}

async function noteFile(details) {
  const tabId = details.tabId;
  if (tabId == null || tabId < 0) return;
  const g = notePiece(details);
  if (g) {                      // a piece is part of one file, never a file of its own
    const info = await tabInfo(tabId);
    g.pageUrl = (info && info.url) || "";
    g.pageTitle = (info && info.title) || "";
    return;
  }
  const f = classifyFile(details);
  if (!f) return;
  // an .mp4/.m4v/.m4a next to a playlist its frame loaded is a part
  if (/\.(mp4|m4v|m4a)$/i.test(pathOf(f.url)) && streamPartOf(tabId, details.frameId, f.url)) return;
  if (f.total < FILE_MIN_BYTES) {
    state.filesHidden = (state.filesHidden || 0) + 1;
    return;
  }
  const stored = state.requestHeaders.get(details.requestId) || {};
  const info = await tabInfo(tabId);
  let perTab = state.files.get(tabId);
  if (!perTab) {
    perTab = new Map();
    state.files.set(tabId, perTab);
  }
  const fileId = fileKey(f.url, f.total, f.etag);
  perTab.delete(fileId);      // review 16H: a file asked for again is the newest
  perTab.set(fileId, Object.assign(f, {
    fileId, name: fileName(f.url), pageUrl: (info && info.url) || "",
    pageTitle: (info && info.title) || "",   // names a token file
    // the document that asked (a player frame), never the top page
    referrer: details.documentUrl || "", frameId: details.frameId || 0,
    capture: stored.capture || captureHeaders(details), at: Date.now(),
  }));
  while (perTab.size > FILES_PER_TAB) perTab.delete(perTab.keys().next().value);
}

// what the popup shows: never a query string or a header
function filesForTab(tabId) {
  return offeredPieces(tabId).map((g) => ({
    fileId: g.id, name: g.pageTitle || "Video in pieces", total: g.upTo + 1, mime: g.mime,
    pieced: true, atLeast: true,
  })).concat(Array.from((state.files.get(tabId) || new Map()).values()).map((f) => ({
    fileId: f.fileId, name: f.name, total: f.total, mime: f.mime,
  })));
}

function appHasFeature(name) {
  const list = state.config && state.config.features;
  return Array.isArray(list) && list.indexOf(name) >= 0;
}

function webUrl(url) {
  return /^https?:\/\//i.test(String(url || ""));
}

async function sendFileRequest(f) {
  if (!state.active) return { ok: false, reason: "offline" };
  if (!appHasFeature("file") || (f.pieceSize && !appHasFeature("pieces"))) {
    return { ok: false, reason: "update" };
  }
  if (!webUrl(f.url)) return { ok: false, reason: "not-web" };
  const answer = await sendToApp(Object.assign({
    type: "file.request", url: f.url, page: f.pageUrl || "", referrer: f.referrer || f.pageUrl || "",
    capture: f.capture || { headers: {}, userAgent: "", capturedAt: Date.now() },
    suggestedName: f.name || "", mime: f.mime || "", totalBytes: f.total || 0, etag: f.etag || "",
    title: String(f.pageTitle || "").slice(0, 1024),
    diag: { titleFrom: f.pageTitle ? "tab" : "none", tabTitle: !!f.pageTitle },
  }, f.pieceSize ? { pieceSize: f.pieceSize } : {}));
  return answer && answer.ok ? { ok: true } : { ok: false, reason: "refused" };
}

// the popup's "Download file" (a sender with a tab is a content script: no)
function downloadFileFromPopup(msg, sender) {
  if (sender && sender.tab) return Promise.resolve({ ok: false, reason: "not-allowed" });
  const id = String(msg.fileId || "");
  const g = newestPieces(msg.tabId).find((x) => x.id === id);
  const f = g ? piecedFile(g) : (state.files.get(msg.tabId) || new Map()).get(id);
  if (!f) return Promise.resolve({ ok: false, reason: "unknown" });
  return sendFileRequest(f);
}

// the in-page button of a player that plays a plain file.
// With `src`: only the file of the video's own address (the page's address
// only SELECTS among files Firefox fetched). Without: the
// newest video/audio file of the clicking frame, else of the tab, else the
// tab's only file: what the toolbar popup lists (a redirected address is
// noted under its final address, so it never matches `src`).
function playerFile(tabId, frameId, src) {
  const where = (u) => String(u || "").split(/[?#]/)[0];
  const files = Array.from((state.files.get(tabId) || new Map()).values()).reverse();
  if (src) {
    const want = webUrl(src) ? where(src) : "";
    return files.find((f) => want && where(f.url) === want) || null;
  }
  const media = files.filter((f) => /^(video|audio)\//.test(f.mime));
  const pieced = offeredPieces(tabId);   // then the newest pieced file
  const g = pieced.find((x) => x.frameId === (frameId || 0)) || pieced[0];
  return media.find((f) => (f.frameId || 0) === (frameId || 0)) || media[0] ||
    (files.length === 1 ? files[0] : null) || (g ? piecedFile(g) : null);
}

function folderOf(url) {
  const m = /^([a-z][a-z0-9+.-]*:\/\/[^/?#]+)([^?#]*)/i.exec(String(url || ""));
  return m ? m[1].toLowerCase() + m[2].slice(0, m[2].lastIndexOf("/") + 1) : "";
}

function streamPartOf(tabId, frameId, url) {
  const perTab = state.streams.get(tabId);
  const here = folderOf(url);
  return !!here && !!perTab && Array.from(perTab.values()).some((s) => {
    const dir = s.playlistUrl ? folderOf(s.playlistUrl) : "";
    // a playlist at the site's root is no folder of parts (review)
    return (s.frameId || 0) === (frameId || 0) && dir && !/:\/\/[^/]+\/$/.test(dir) &&
      here.startsWith(dir);
  });
}

function frameHasStream(tabId, frameId) {
  const perTab = state.streams.get(tabId);
  return !!perTab && Array.from(perTab.values()).some((s) => (s.frameId || 0) === (frameId || 0));
}

// the clicking frame's one video/audio file, when
// that frame plays no stream: it goes before the tab's streams (an ad's)
function frameOwnFile(tabId, frameId) {
  if (frameHasStream(tabId, frameId)) return null;
  const mine = Array.from((state.files.get(tabId) || new Map()).values())
    .filter((f) => /^(video|audio)\//.test(f.mime) && (f.frameId || 0) === (frameId || 0));
  return mine.length === 1 ? mine[0] : null;
}

async function downloadPlayerFile(f) {
  const r = await sendFileRequest(f);
  return r.ok ? { ok: true } : { ok: false, error: r.reason === "update" ? "update-app" : "file-" + r.reason };
}

// the right-click entry on links: the link the user picked
function onFileMenu(info, tab) {
  if (!info || info.menuItemId !== FILE_MENU_ID) return Promise.resolve({ ok: false });
  const page = (tab && tab.url) || "";
  return sendFileRequest({
    url: info.linkUrl || "", pageUrl: page, referrer: page, name: fileName(info.linkUrl || ""),
    pageTitle: (tab && tab.title) || "",
    capture: { headers: page ? { Referer: page } : {}, userAgent: "", capturedAt: Date.now() },
  });
}

function registerFileMenu() {
  if (!browser.contextMenus) return;
  try {
    // a woken Chrome worker runs this again while its item still exists: the
    // duplicate-id error is read here, so it is harmless (Firefox runs it once)
    browser.contextMenus.create({ id: FILE_MENU_ID, title: "Download with Haulbay",
                                  contexts: ["link"] }, () => void browser.runtime.lastError);
    browser.contextMenus.onClicked.addListener(onFileMenu);
  } catch (e) { /* an older Firefox without menus: the popup still works */ }
}

registerFileMenu();
