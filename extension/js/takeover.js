/* Every download the user
 * starts in Firefox goes to Haulbay - all types, all sizes, no bypass (the
 * user switches the add-on off to let Firefox keep downloads). FAIL OPEN:
 * nothing is ever lost.
 *
 *   downloads.onCreated (every item of the list)
 *     -> skip: not linked, the app lists no "takeover", a private window,
 *        made by an extension (another one or ours: byExtensionId), not
 *        http(s) (blob:, data:, file:), a POST (or any non-GET) seen for
 *        this address, not in progress
 *     -> pause at once (F2-R9), then `download.offer` with cookies of the
 *        item's own cookie store (F2-R12..R14), answered within OFFER_MS
 *     -> no / no answer / error: resume Firefox's copy (or, when it cannot
 *        resume, download it again in Firefox)
 *     -> yes: the item stays paused while the user answers the app's
 *        "Download this file?" window; the app then sends
 *        `download.taken` (its own first request worked: Firefox's copy is
 *        cancelled and erased, F2-R8) or `download.release` (the user said
 *        no, or the site refused the app: Firefox resumes its copy, F2-R19).
 *
 * Memory only; no address, cookie or header is logged.
 */

"use strict";

const OFFER_MS = 2000;           // the app answers in milliseconds
const SETTLE_MS = 300;           // 0.6.1: lets a late POST note arrive first
const NON_GET_MS = 60000;        // how long a non-GET request is remembered
const NON_GET_MAX = 64;
const OFFERS_MAX = 32;

state.offers = new Map();        // offer id -> {id, url} of Firefox's paused item
state.nonGet = new Map();        // address -> time a non-GET request went out
state.ownDownloads = new Set();  // ids of downloads this extension started
state.ownUrls = new Map();       // address -> time it is downloaded again by us
const OWN_URL_MS = 30000;

function noteRequestMethod(details) {
  if (consentNeeded()) return;       // nothing before Allow
  if (!details || !details.method || details.method === "GET") return;
  if (details.type !== "main_frame" && details.type !== "sub_frame") return;
  state.nonGet.set(String(details.url || ""), Date.now());
  while (state.nonGet.size > NON_GET_MAX) state.nonGet.delete(state.nonGet.keys().next().value);
}

function seenAsNonGet(url) {
  const at = state.nonGet.get(String(url || ""));
  return at != null && Date.now() - at < NON_GET_MS;
}

// why Firefox keeps this download ("" = Haulbay asks for it)
function keepReason(item) {
  if (!item) return "none";
  if (!state.active) return "offline";
  if (!appHasFeature("takeover")) return "old-app";
  if (item.incognito) return "private";
  const ownAt = state.ownUrls.get(String(item.url || ""));
  if (ownAt != null) {
    state.ownUrls.delete(String(item.url || ""));
    if (Date.now() - ownAt < OWN_URL_MS) return "extension";
  }
  if (item.byExtensionId || state.ownDownloads.has(item.id)) return "extension";
  if (!webUrl(item.url)) return "not-web";
  if (seenAsNonGet(item.url)) return "not-get";
  if (item.state && item.state !== "in_progress") return "not-running";
  return "";
}

// shortcut: the last two labels of the host stand in for its site (no
// public-suffix list); used only after Firefox asked for a first-party domain
function siteOf(url) {
  const m = /^https?:\/\/(?:[^@/?#]*@)?([^/:?#]+)/i.exec(String(url || ""));
  const host = m ? m[1].toLowerCase() : "";
  return /^[\d.]+$/.test(host) ? host : host.split(".").slice(-2).join(".");
}

async function cookieHeader(item) {
  if (!browser.cookies) return "";
  const query = { url: item.url };
  if (item.cookieStoreId) query.storeId = item.cookieStoreId;
  let list = [];
  try {
    list = await browser.cookies.getAll(query);
  } catch (e) {
    // first-party isolation (F2-R12): ask again with the first-party domain
    if (!/firstPartyDomain/.test(String(e && e.message || e))) return "";
    try {
      list = await browser.cookies.getAll(Object.assign({}, query,
                                                        { firstPartyDomain: siteOf(item.url) }));
    } catch (e2) {
      return "";
    }
  }
  return (list || []).filter((c) => c && c.name)
    .map((c) => `${c.name}=${c.value || ""}`).join("; ").slice(0, 8192);
}

function baseName(path) {
  return String(path || "").split(/[\\/]/).pop().slice(0, 200);
}

async function giveBack(downloadId, url) {
  try {
    await browser.downloads.resume(downloadId);
    return;
  } catch (e) { /* not resumable (F2-R6), or already running again */ }
  let item = null;
  try {
    item = ((await browser.downloads.search({ id: downloadId })) || [])[0] || null;
  } catch (e) { /* gone */ }
  // gone, resumed or finished by the user, or cancelled by the user (not
  // paused by us): never a second copy
  if (!item || item.state === "complete" || (item.state === "in_progress" && !item.paused) ||
      (item.error === "USER_CANCELED" && !item.paused)) return;
  state.ownUrls.set(String(url), Date.now());   // its onCreated may come before the id
  try {
    const id = await browser.downloads.download({ url });
    state.ownDownloads.add(id);
    await browser.downloads.erase({ id: downloadId });   // the dead copy's entry
  } catch (e) { /* nothing more an extension can do: the item stays listed */ }
}

async function takeOver(downloadId) {
  try { await browser.downloads.cancel(downloadId); } catch (e) { /* already ended */ }
  try { await browser.downloads.erase({ id: downloadId }); } catch (e) { /* gone */ }
}

async function onDownloadCreated(item) {
  if (keepReason(item)) return;
  try {
    await browser.downloads.pause(item.id);
  } catch (e) {
    return;                      // cannot pause: Firefox keeps it untouched
  }
  // 0.6.1: webRequest events are not ordered with onCreated, so a POST may be
  // noted just after; paused, nothing is lost while it settles
  await new Promise((resolve) => setTimeout(resolve, SETTLE_MS));
  if (seenAsNonGet(item.url)) {
    // resume only: a GET of a POST-only address would be a second, wrong request
    try { await browser.downloads.resume(item.id); } catch (e) { /* stays paused in Firefox */ }
    return;
  }
  // 0.6.1: the size is often known only now (0 or -1 at onCreated)
  let totalBytes = item.totalBytes;
  try {
    const now = ((await browser.downloads.search({ id: item.id })) || [])[0];
    if (now && now.totalBytes > 0) totalBytes = now.totalBytes;
  } catch (e) { /* keep what onCreated said */ }
  const offerId = `${Date.now().toString(36)}-${item.id}`;
  // known before the app is asked, so an answer that overtakes
  // the ack (or comes after the deadline) still finds its download
  state.offers.set(offerId, { id: item.id, url: item.url });
  while (state.offers.size > OFFERS_MAX) state.offers.delete(state.offers.keys().next().value);
  const asked = (async () => {
    const cookie = await cookieHeader(item);
    const page = item.referrer || "";
    const headers = {};
    if (cookie) headers.Cookie = cookie;
    if (page) headers.Referer = page;
    return sendToApp({
      type: "download.offer", offer_id: offerId, url: item.url, page, referrer: page,
      capture: { headers, capturedAt: Date.now(),
                 userAgent: (typeof navigator !== "undefined" && navigator.userAgent) || "" },
      suggestedName: baseName(item.filename), mime: String(item.mime || "").slice(0, 100),
      totalBytes: totalBytes > 0 ? totalBytes : 0,
    });
  })();
  // the whole offer (cookies too) has OFFER_MS
  const late = new Promise((resolve) => setTimeout(() => resolve({ ok: false, late: true }),
                                                   OFFER_MS));
  let answer = null;
  try {
    answer = await Promise.race([asked, late]);
  } catch (e) {
    answer = null;
  }
  if (answer && answer.ok === true) return;       // the app answers when the user decided
  if (!state.offers.has(offerId)) return;          // already answered meanwhile
  // a refusal is final; after the deadline a late `download.taken` may still
  // cancel Firefox's (resumed) copy, and a late release changes nothing
  if (!(answer && answer.late)) state.offers.delete(offerId);
  await giveBack(item.id, item.url);
}

// the app's answer once the user decided (commands.js routes it here)
function handleOfferAnswer(msg) {
  const offerId = String(msg.offer_id || "");
  if (!state.offers.has(offerId)) return false;
  const offer = state.offers.get(offerId);
  state.offers.delete(offerId);
  if (msg.type === "download.taken") takeOver(offer.id);
  else giveBack(offer.id, offer.url);
  return true;
}

// the link dropped (the app quit or crashed): Firefox resumes every
// download it was still waiting on - nothing is ever lost
function releaseOffers() {
  const waiting = Array.from(state.offers.values());
  state.offers.clear();
  for (const offer of waiting) giveBack(offer.id, offer.url);
}

function registerTakeover() {
  if (!browser.downloads || !browser.downloads.onCreated) return;
  browser.downloads.onCreated.addListener(onDownloadCreated);
  // 0.6.1: blocking, so Firefox waits for this note before the request
  // goes out: a POST is known before its download can be listed. It only
  // notes the method and never changes or holds the request.
  // Chromium only: no webRequestBlocking there, so it just
  // observes; the download already waits, paused, before anything is decided
  if (browser.webRequest && browser.webRequest.onBeforeRequest) {
    const held = typeof browser.runtime.getManifest === "function"
      ? (browser.runtime.getManifest() || {}).permissions : null;
    const extra = !held || held.indexOf("webRequestBlocking") >= 0 ? ["blocking"] : [];
    browser.webRequest.onBeforeRequest.addListener((details) => {
      noteRequestMethod(details);
      return {};
    }, { urls: ["<all_urls>"], types: ["main_frame", "sub_frame"] }, extra);
  }
}

registerTakeover();
