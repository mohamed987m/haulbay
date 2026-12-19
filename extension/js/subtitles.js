/* Subtitle FILES the page loads (a player that fetches its
 * own .vtt / .srt; the stream's playlist lists none). Seen in the responses
 * the add-on already watches, from their headers only: a GET answered
 * 200/206 whose path ends in .vtt/.srt or whose type is a subtitle type,
 * under 5 MiB. Memory only: address, frame and time, at most 6 per tab (the
 * newest, one per address without its query). Sent with the click's
 * stream.detected as `subtitles`; forgotten on a new page (of the tab or of
 * their frame) and a video change, 2 s after it as the playlists are. No
 * new permission. */

"use strict";

const SUBTITLE_PATH_RE = /\.(vtt|srt)$/i;
const SUBTITLE_TYPE_RE = /^(text\/vtt|application\/x-subrip|text\/srt|application\/srt)$/;
const SUBTITLES_PER_TAB = 6;
const SUBTITLE_MAX_BYTES = 5 * 1024 * 1024;

function isSubtitleFile(details) {
  if (details.type === "main_frame" || details.type === "sub_frame") return false;
  if ((details.method || "GET").toUpperCase() !== "GET") return false;
  if (details.statusCode !== 200 && details.statusCode !== 206) return false;
  const ctype = contentTypeOf(details).split(";")[0].trim().toLowerCase();
  if (!SUBTITLE_PATH_RE.test(pathOf(details.url || "")) && !SUBTITLE_TYPE_RE.test(ctype)) return false;
  if (/^(text\/html|video\/|audio\/|image\/)/.test(ctype)) return false;
  const length = headerValue(details, "content-length").trim();
  return !(length && (!/^\d+$/.test(length) || Number(length) > SUBTITLE_MAX_BYTES));
}

function noteSubtitle(details) {
  const tabId = details.tabId;
  if (tabId == null || tabId < 0 || !isSubtitleFile(details)) return;
  const path = String(details.url).split("?")[0];
  const list = (state.subtitles.get(tabId) || [])
    .filter((s) => String(s.url).split("?")[0] !== path);
  list.push({ url: details.url, frameId: details.frameId || 0, at: Date.now() });
  state.subtitles.set(tabId, list.slice(-SUBTITLES_PER_TAB));
}

function subtitlesForTab(tabId) {
  return (state.subtitles.get(tabId) || []).map((s) => ({ url: s.url, at: s.at }));
}

// a new page (every frame), or a video change or a new page in one frame:
// the files seen more than 2 s before it go, as the playlists do
function forgetSubtitles(tabId, navAt, frameId) {
  const list = state.subtitles.get(tabId);
  if (!list) return;
  const keep = list.filter((s) => (s.at || 0) >= navAt - 2000 ||
    (frameId !== undefined && (s.frameId || 0) !== (frameId || 0)));
  if (keep.length) state.subtitles.set(tabId, keep);
  else state.subtitles.delete(tabId);
}
