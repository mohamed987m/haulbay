/* Issue 2 + 3 tests for extension/background.js.
 *
 * The Python runner evaluates this file around the real background script:
 *   stubs + background.js + assertions   (split on the marker below)
 *
 * Assertions:
 *   - playlists recognised ONLY by response content-type keep the request
 *     headers captured by onBeforeSendHeaders (headers are captured for every
 *     request, not just ones whose URL looks like HLS)
 *   - page URL/title always come from the top-level tab (browser.tabs.get),
 *     never from a cross-origin iframe's document
 *   - the detect payload sent to the app carries the tab identity and the
 *     current playback position
 *   - the per-request header cache is dropped once the request finishes
 */

/* ===================== STUBS ===================== */
(function start() {
  const TABS = {
    7: { id: 7, url: "https://page.test/watch/42", title: "Real Page Title" },
  };
  const tabUpdates = [];
  const tabCreates = [];
  const hintMessages = [];
  globalThis.__tabUpdates = tabUpdates;
  globalThis.__tabCreates = tabCreates;
  globalThis.__hintMessages = hintMessages;
  const IFRAME_DOC = "https://iframe.third-party.test/embed/player";

  const makePort = function () {
    const listeners = [];
    const port = {
      _out: [],
      _push: null,
      onMessage: {
        addListener: (fn) => listeners.push(fn),
        removeListener: (fn) => {
          const i = listeners.indexOf(fn);
          if (i >= 0) listeners.splice(i, 1);
        },
      },
      onDisconnect: { addListener: (fn) => { globalThis.__onDisconnect = fn; } },
      postMessage(msg) {
        this._out.push(msg);
        // the reply arrives later (microtask) so a test can interleave a push
        if (globalThis.__hostError) {
          const err = { ok: false, error: globalThis.__hostError };
          setTimeout(() => listeners.slice().forEach((fn) => fn(err)));
          return;
        }
        let reply;
        if (msg && msg.type === "hello") {
          reply = globalThis.__helloReply || {
            v: 2, type: "welcome", re: msg.id,
            config: { detect_streams: true } };
        } else if (msg && msg.type === "ping") {
          reply = { v: 2, type: "pong", ok: true, re: msg.id };
        } else if (msg && msg.type === "stream.detected") {
          reply = { v: 2, type: "stream.ack", ok: true, requestId: "r", re: msg.id };
        } else if (msg && msg.type === "redetect.result") {
          reply = { v: 2, type: "ack", ok: true, re: msg.id };
        } else {
          reply = { v: 2, type: "ack", ok: true, re: msg.id };
        }
        setTimeout(() => listeners.slice().forEach((fn) => fn(reply)));
      },
      // simulate an unrelated push message arriving between request & reply
      inject(msg) {
        listeners.slice().forEach((fn) => fn(msg));
      },
    };
    return port;
  };

  globalThis.browser = {
    runtime: {
      connectNative(name) {
        const p = makePort();
        globalThis.__port = p;
        return p;
      },
      lastError: null,
      onMessage: { addListener: () => {}, removeListener: () => {} },
      getURL: (p) => p,
      getManifest: () => ({ version: "0.3.0" }),
      getPlatformInfo: () => Promise.resolve({ os: "win" }),
      sendMessage: () => Promise.resolve({}),
    },
    webRequest: {
      onBeforeSendHeaders: { addListener: (fn, filter, extra) => {
        globalThis.__h_send = fn; globalThis.__sendExtra = extra; } },
      onHeadersReceived: { addListener: (fn) => { globalThis.__h_recv = fn; } },
      onCompleted: { addListener: (fn) => { globalThis.__h_done = fn; } },
      onErrorOccurred: { addListener: (fn) => { globalThis.__h_err = fn; } },
    },
    tabs: {
      get: (id) => Promise.resolve(TABS[id] || { id, url: "", title: "" }),
      query: () => Promise.resolve(Object.values(TABS).slice()),
      create: (opts) => {
        tabCreates.push(opts);
        const id = 100 + tabCreates.length;
        TABS[id] = { id, url: opts.url || "", title: "opened" };
        return Promise.resolve(TABS[id]);
      },
      update: (id, opts) => {
        tabUpdates.push({ id, opts });
        return Promise.resolve(TABS[id] || { id });
      },
      sendMessage: (id, msg) => {
        hintMessages.push({ id, msg });
        return Promise.resolve({ ok: true });
      },
      onRemoved: { addListener: (fn) => { globalThis.__onRemoved = fn; } },
      onUpdated: { addListener: () => {} },
    },
    windows: {
      update: (id, opts) => Promise.resolve({ id, opts }),
    },
    browserAction: {
      setBadgeText: () => ({ catch: () => {} }),
      setBadgeBackgroundColor: () => ({ catch: () => {} }),
    },
    notifications: { create: () => {} },
  };

  // A tiny, faithful timer queue: replies are scheduled at 0 ms, request
  // timeouts at 8000 ms, so ordering follows the delays, not arrival order.
  const timers = [];
  let timerId = 0;
  globalThis.setTimeout = (fn, ms) => {
    const id = ++timerId;
    timers.push({ id, fn, ms: ms || 0 });
    return id;
  };
  globalThis.clearTimeout = (id) => {
    const i = timers.findIndex((t) => t.id === id);
    if (i >= 0) timers.splice(i, 1);
  };
  globalThis.__runTimers = (budgetMs) => {
    const ready = timers.filter((t) => t.ms <= budgetMs);
    for (const t of ready) {
      timers.splice(timers.indexOf(t), 1);
      try {
        t.fn();
      } catch (e) {
        globalThis.__lastTimerError = String(e && e.stack || e);
      }
    }
  };
  globalThis.__pendingTimers = () => timers.map((t) => t.ms);
  const intervals = [];
  globalThis.__intervals = intervals;
  globalThis.setInterval = (fn, ms) => {
    intervals.push({ fn, ms });
    return ++timerId;
  };
  globalThis.clearInterval = () => {};

  // A strictly increasing clock: every captured playlist gets a distinct,
  // comparable load time, so "the most recently loaded one" is testable.
  let __now = 1000000;
  Date.now = () => (__now += 1);

  const ticks = async (n) => { for (let i = 0; i < n; i++) await null; };
  const results = [];
  const check = (name, cond, detail) =>
    results.push({ name, ok: !!cond, detail: detail ? String(detail) : "" });

  const send = {
    requestId: "r1", tabId: 7, frameId: 3,
    url: "https://cdn.example.com/player/api/manifest",
    method: "GET", type: "xmlhttprequest",
    requestHeaders: [
      { name: "Cookie", value: "session=secret-cookie" },
      { name: "Referer", value: "https://page.test/watch/42" },
      { name: "User-Agent", value: "Firefox/1.0" },
    ],
  };

  // helper: the tab loads one more playlist (request headers first,
  // then the playlist response), like a player fetching it
  const loadPlaylist = async (requestId, url) => {
    globalThis.__h_send({
      requestId, tabId: 7, frameId: 0, url, method: "GET", type: "media",
      requestHeaders: [
        { name: "Cookie", value: "session=secret-cookie" },
        { name: "Referer", value: "https://page.test/watch/42" },
        { name: "User-Agent", value: "Firefox/1.0" },
      ],
    });
    await globalThis.__h_recv({
      requestId, tabId: 7, url, type: "media", frameId: 0,
      responseHeaders: [{ name: "Content-Type", value: "application/vnd.apple.mpegurl" }],
      documentUrl: "https://page.test/watch/42",
    });
    await ticks(6);
  };

  globalThis.__results = null;
  globalThis.__run = async () => {
    // a Chromium worker gets only the listeners added at
    // its start, so they are attached at load, before the app answers
    check("the listeners are attached at load, before the app answered",
          state.active === false && typeof globalThis.__h_send === "function" &&
          typeof globalThis.__h_recv === "function",
          state.active + " " + typeof globalThis.__h_send);
    // Firefox (Manifest V2) never asks; it connected at once
    // Firefox's alone (the Chromium run has its own checks)
    if (!globalThis.__asChromium) check("D5: Firefox never needs the notice", consentNeeded() === false && !!state.port,
          consentNeeded() + " " + !!state.port);
    // Firefox has no extraHeaders word; its list is unchanged
    // Firefox's alone (the Chromium run has its own checks)
    if (!globalThis.__asChromium) check("Firefox's header capture asks for requestHeaders only",
          JSON.stringify(globalThis.__sendExtra) === JSON.stringify(["requestHeaders"]),
          JSON.stringify(globalThis.__sendExtra));
    if (globalThis.__asChromium) check("C8: the Chromium run asks for extraHeaders",
          (globalThis.__sendExtra || []).indexOf("extraHeaders") >= 0, JSON.stringify(globalThis.__sendExtra));
    globalThis.__runTimers(0);
    await ticks(8);
    check("active after welcome", state.active === true, JSON.stringify(diagnostics()));
    // 1) headers are stored for every request, before the response arrives
    globalThis.__h_send(send);
    check("request headers stored without URL match",
          state.requestHeaders.has("r1"));

    // 2) a playlist whose URL has no HLS signature, detected by content-type
    await globalThis.__h_recv({
      requestId: "r1", tabId: 7, url: send.url, type: "xmlhttprequest",
      frameId: 3,
      responseHeaders: [{ name: "Content-Type", value: "application/vnd.apple.mpegurl" }],
      documentUrl: IFRAME_DOC,
    });
    await ticks(6);

    const perTab = state.streams.get(7);
    const entry = perTab && perTab.get(send.url);
    check("content-type stream captured", !!entry);
    check("captured headers kept for content-type stream",
          entry && entry.capture && entry.capture.headers.Cookie === "session=secret-cookie",
          entry && JSON.stringify(entry.capture && entry.capture.headers));

    // 3) page identity comes from the tab, not the iframe document
    check("page url taken from the tab",
          entry && entry.pageUrl === "https://page.test/watch/42",
          entry && entry.pageUrl);
    check("page title taken from the tab",
          entry && entry.pageTitle === "Real Page Title", entry && entry.pageTitle);

    // 4) the per-request header cache is pruned when the request finishes
    globalThis.__h_done({ requestId: "r1" });
    check("request cache pruned after completion", !state.requestHeaders.has("r1"));

    // 5) the app payload carries the tab identity, ignoring iframe values
    await openDownloadForTab(7, send.url, 12.5, 300, IFRAME_DOC, "Iframe Title");
    await ticks(6);
    const out = (globalThis.__port && globalThis.__port._out) || [];
    const payload = out.find((m) => m.type === "stream.detected");
    check("detect payload sent to the app", !!payload,
          out.map((m) => m.type).join(","));
    check("payload page title from the tab",
          payload && payload.page && payload.page.title === "Real Page Title",
          payload && payload.page && payload.page.title);
    check("payload page url from the tab",
          payload && payload.page && payload.page.url === "https://page.test/watch/42",
          payload && payload.page && payload.page.url);
    check("payload keeps the playback position",
          payload && payload.position === 12.5, payload && payload.position);
    const stream = payload && payload.streams && payload.streams[0];
    check("payload stream keeps its capture",
          stream && stream.capture && stream.capture.headers.Cookie === "session=secret-cookie",
          stream && stream.capture && JSON.stringify(stream.capture));

    // 6) a request resolves only on its own reply, not on unrelated pushes
    const pingPromise = sendToApp({ type: "ping" });
    const injected = { action: "redetect.request", nonce: "unrelated",
                       playlistUrl: "https://cdn.example.com/x.m3u8" };
    globalThis.__port.inject(injected);   // arrives BEFORE the reply
    const pingResult = await pingPromise;
    check("unrelated push does not resolve the request",
          pingResult && pingResult.ok === true,
          JSON.stringify(pingResult));
    check("every request carries an id",
          out.filter((m) => m.type === "ping" || m.type === "stream.detected")
             .every((m) => typeof m.id === "string"),
          JSON.stringify(out.map((m) => [m.type, m.id])));
    check("requests use distinct ids",
          new Set(out.map((m) => m.id).filter((v) => v != null)).size ===
          out.filter((m) => m.id != null).length,
          JSON.stringify(out.map((m) => [m.type, m.id])));
    check("pending map drains after the reply", state.pending.size === 0,
          String(state.pending.size));

    // Windows: the long-lived host cannot bring Haulbay to the
    // front; a message that opens a window first goes as one ping through a
    // host the browser starts at this click, then the message itself
    check("A2: the platform is read once at start", state.windows === true &&
          isWindows({ os: "win" }) && !isWindows({ os: "linux" }) && !isWindows(null),
          String(state.windows));
    const fresh = [];
    browser.runtime.sendNativeMessage = (name, msg) => {
      fresh.push([name, msg && msg.type, out.length]);
      return Promise.resolve({ v: 2, type: "pong", ok: true });
    };
    state.windows = true;
    const frontBefore = out.length;
    const opened = await sendToApp({ type: "page.open", page: { url: "https://page.test/p", title: "P" } });
    check("A2: a window message goes through a fresh host first, then the port",
          fresh.length === 1 && fresh[0][0] === "haulbay" && fresh[0][1] === "ping" &&
          fresh[0][2] === frontBefore && out.slice(frontBefore).some((m) => m.type === "page.open") &&
          opened && opened.ok === true,
          JSON.stringify(fresh) + " " + JSON.stringify(out.slice(frontBefore).map((m) => m.type)));
    await sendToApp({ type: "ping" });
    await sendToApp({ type: "stream.detected", for_job: 9, streams: [] });
    await sendToApp({ type: "download.offer", offer_id: "o" });
    check("A2: a heartbeat, a re-detect or a takeover offer starts no fresh host",
          fresh.length === 1, JSON.stringify(fresh));
    await sendToApp({ type: "file.request", url: "https://files.test/a.bin" });
    check("A2: a file the user picked goes through a fresh host", fresh.length === 2,
          JSON.stringify(fresh));
    for (const broken of [() => Promise.reject(new Error("no host")),
                          () => { throw new Error("no host"); }]) {
      browser.runtime.sendNativeMessage = broken;
      const brokenBefore = out.length;
      const res = await sendToApp({ type: "page.open", page: { url: "https://page.test/b", title: "B" } });
      check("A2: a fresh host that fails never stops the message",
            out.slice(brokenBefore).some((m) => m.type === "page.open") && res && res.ok === true,
            JSON.stringify(out.slice(brokenBefore).map((m) => m.type)));
    }
    browser.runtime.sendNativeMessage = (name, msg) => {
      fresh.push([name, msg && msg.type, out.length]);
      return Promise.resolve({ v: 2, type: "pong", ok: true });
    };
    browser.runtime.sendNativeMessage = (name, msg) => {
      fresh.push([name, msg && msg.type, out.length]);
      return new Promise(() => {});             // a host that never answers
    };
    const stuckBefore = out.length;
    const late = sendToApp({ type: "stream.detected", streams: [] });
    await ticks(4);
    check("A2: the message waits for the fresh host's answer",
          !out.slice(stuckBefore).some((m) => m.type === "stream.detected"),
          JSON.stringify(out.slice(stuckBefore).map((m) => m.type)));
    globalThis.__runTimers(typeof FRONT_WAIT_MS === "number" ? FRONT_WAIT_MS : 0);
    await late;
    check("A2: ... but never longer than FRONT_WAIT_MS",
          out.slice(stuckBefore).some((m) => m.type === "stream.detected"),
          JSON.stringify(out.slice(stuckBefore).map((m) => m.type)));
    state.active = false;
    const downBefore = fresh.length;
    await sendToApp({ type: "page.open", page: { url: "https://page.test/r", title: "R" } });
    state.active = true;
    check("A2: no link, no fresh host (it would start the app by itself)",
          fresh.length === downBefore, JSON.stringify(fresh));
    state.windows = false;
    const offBefore = fresh.length;
    await sendToApp({ type: "page.open", page: { url: "https://page.test/q", title: "Q" } });
    check("A2: off Windows nothing more is sent", fresh.length === offBefore,
          JSON.stringify(fresh));
    delete browser.runtime.sendNativeMessage;

    // 7) the tab's media playlists all reach the app, in load order: the
    //    master, the Spanish dub, then - the user switched audio mid-play -
    //    the English original. The app needs every one to follow the browser.
    const MASTER_URL = "https://cdn.example.com/hls/master_1.m3u8";
    const ES_URL = "https://cdn.example.com/hls/audio_es_2.m3u8";
    const EN_URL = "https://cdn.example.com/hls/audio_en_3.m3u8";
    await loadPlaylist("r-master", MASTER_URL);
    await loadPlaylist("r-es", ES_URL);
    await loadPlaylist("r-en", EN_URL);
    await openDownloadForTab(7, "", null, 300, "", "");
    await ticks(6);
    const detect2 = (globalThis.__port._out || []).filter((m) => m.type === "stream.detected").pop();
    const got = (detect2 && detect2.streams) || [];
    const urls = got.map((s) => s.playlistUrl);
    check("every playlist the tab loaded reaches the app",
          urls.includes(MASTER_URL) && urls.includes(ES_URL) && urls.includes(EN_URL),
          JSON.stringify(urls));
    check("each one keeps its capture",
          got.length >= 3 && got.every((s) => s.capture &&
            s.capture.headers && s.capture.headers.Cookie === "session=secret-cookie"),
          JSON.stringify(got.map((s) => s.capture)));
    const byUrl = {};
    got.forEach((s) => { byUrl[s.playlistUrl] = s; });
    check("each entry carries when it was loaded",
          got.every((s) => typeof s.at === "number"),
          JSON.stringify(got.map((s) => s.at)));
    check("the switched-to track is the most recently loaded one",
          byUrl[EN_URL] && byUrl[ES_URL] && byUrl[MASTER_URL] &&
          byUrl[EN_URL].at > byUrl[ES_URL].at && byUrl[ES_URL].at > byUrl[MASTER_URL].at,
          JSON.stringify(got.map((s) => [s.playlistUrl, s.at])));
    const livePage = "https://page.test/watch/42";
    check("a navigated tab hides its stale streams",
          streamsForTab(7, "https://page.test/elsewhere").length === 0,
          JSON.stringify(streamsForTab(7, "https://page.test/elsewhere")));
    check("the same tab URL still lists its streams",
          streamsForTab(7, livePage).length > 0,
          String(streamsForTab(7, livePage).length));

    // 8) caps: at most 8 entries per tab, at most 8 streams in the payload
    for (let i = 0; i < 10; i++) {
      await loadPlaylist("r-flood-" + i, "https://cdn.example.com/hls/flood_" + i + ".m3u8");
    }
    const cappedTab = state.streams.get(7);
    check("per-tab list capped at 8 entries", cappedTab && cappedTab.size === 8,
          String(cappedTab && cappedTab.size));
    check("oldest entries evicted first",
          cappedTab && !cappedTab.has("https://cdn.example.com/hls/flood_0.m3u8") &&
          cappedTab.has("https://cdn.example.com/hls/flood_9.m3u8"),
          JSON.stringify(Array.from(cappedTab ? cappedTab.keys() : [])));
    await openDownloadForTab(7, "", null, 300, "", "");
    await ticks(6);
    const detect3 = (globalThis.__port._out || []).filter((m) => m.type === "stream.detected").pop();
    check("payload carries at most 8 streams",
          detect3 && detect3.streams && detect3.streams.length <= 8,
          String(detect3 && detect3.streams && detect3.streams.length));

    // 10) HLS detection by path and type only
    const loadWith = async (requestId, url, ctype) => {
      globalThis.__h_send({
        requestId, tabId: 7, frameId: 0, url, method: "GET", type: "media",
        requestHeaders: [{ name: "Referer", value: "https://page.test/watch/42" }],
      });
      await globalThis.__h_recv({
        requestId, tabId: 7, url, type: "media", frameId: 0,
        responseHeaders: ctype ? [{ name: "Content-Type", value: ctype }] : [],
        documentUrl: "https://page.test/watch/42",
      });
      await ticks(6);
    };
    state.streams.delete(7);
    for (let i = 0; i < 50; i++) {
      await loadWith("r-seg-" + i, "https://cdn.example.com/hls/v1/seg_" + i + ".ts",
                     "video/mp2t");
    }
    const MASTER_HLS = "https://cdn.example.com/hls/v1/master.m3u8";
    await loadWith("r-master-after-flood", MASTER_HLS, "text/plain");
    const floodTab = state.streams.get(7) || new Map();
    check("a segment flood under /hls/ records no segment",
          Array.from(floodTab.keys()).every((u) => !/\.ts$/.test(u)),
          JSON.stringify(Array.from(floodTab.keys())));
    check("the master after a segment flood is recorded", floodTab.has(MASTER_HLS),
          JSON.stringify(Array.from(floodTab.keys())));

    state.streams.delete(7);
    const TS_WITH_QUERY = "https://cdn.example.com/seg/a.ts?next=b.m3u8";
    await loadWith("r-ts-query", TS_WITH_QUERY, "video/mp2t");
    check("a .ts path whose query mentions m3u8 is rejected",
          !(state.streams.get(7) || new Map()).has(TS_WITH_QUERY));
    for (const ext of ["m4s", "mp4", "m4a", "aac", "jpeg", "jpg", "png", "webp", "vtt"]) {
      const u = "https://cdn.example.com/hls/x/part." + ext + "?type=m3u8";
      await loadWith("r-media-" + ext, u, "application/vnd.apple.mpegurl");
      check("a ." + ext + " path is rejected even with an HLS content-type",
            !(state.streams.get(7) || new Map()).has(u));
    }
    const M3U8_QUERY = "https://cdn.example.com/v/index.m3u8?token=abc";
    await loadWith("r-m3u8-query", M3U8_QUERY, "text/plain");
    check("a path ending in .m3u8 with a query is accepted",
          (state.streams.get(7) || new Map()).has(M3U8_QUERY));
    const M3U = "https://cdn.example.com/v/list.m3u";
    await loadWith("r-m3u", M3U, "");
    check("a path ending in .m3u is accepted", (state.streams.get(7) || new Map()).has(M3U));
    const NO_EXT = "https://cdn.example.com/api/stream/9";
    await loadWith("r-ctype-only", NO_EXT, "application/x-mpegURL");
    check("content-type mpegurl without an extension is accepted",
          (state.streams.get(7) || new Map()).has(NO_EXT));
    const HLS_DIR_ONLY = "https://cdn.example.com/hls/playlist";
    await loadWith("r-hls-dir", HLS_DIR_ONLY, "text/html");
    check("a /hls/ path without .m3u8 or an HLS type is rejected",
          !(state.streams.get(7) || new Map()).has(HLS_DIR_ONLY));

    // a master is kept while non-master entries can be evicted instead
    state.streams.delete(7);
    const KEEP_MASTER = "https://cdn.example.com/v/Master_Playlist.m3u8";
    await loadWith("r-keep-master", KEEP_MASTER, "");
    for (let i = 0; i < 12; i++) {
      await loadWith("r-variant-" + i, "https://cdn.example.com/v/variant_" + i + ".m3u8", "");
    }
    const keptTab = state.streams.get(7) || new Map();
    check("the per-tab cap still holds with a master", keptTab.size === 8,
          String(keptTab.size));
    check("the master survives eviction while non-master entries exist",
          keptTab.has(KEEP_MASTER), JSON.stringify(Array.from(keptTab.keys())));
    check("the oldest non-master entry is evicted first",
          !keptTab.has("https://cdn.example.com/v/variant_0.m3u8") &&
          keptTab.has("https://cdn.example.com/v/variant_11.m3u8"),
          JSON.stringify(Array.from(keptTab.keys())));

    // 9) sendToApp times out when the app never answers
    const realPost = globalThis.__port.postMessage;
    globalThis.__port.postMessage = () => {};   // the reply never comes
    const hanging = sendToApp({ type: "ping" });
    globalThis.__runTimers(8000);
    const timedOut = await hanging;
    globalThis.__port.postMessage = realPost;
    check("a request with no reply times out",
          timedOut && timedOut.ok === false && timedOut.error === "timeout",
          JSON.stringify(timedOut));

    // 10) the port dying mid-request resolves the request, never hangs it
    globalThis.__port.postMessage = () => { throw new Error("gone"); };
    const dead = await sendToApp({ type: "ping" });
    globalThis.__port.postMessage = realPost;
    check("a dead port resolves the request",
          dead && dead.ok === false && typeof dead.error === "string",
          JSON.stringify(dead));
    check("nothing stays pending after a dead port",
          state.pending.size === 0, String(state.pending.size));

    // 11) the tab closed before the click: page identity falls back cleanly
    delete TABS[7];
    const closedRes = await openDownloadForTab(7, "", null, null, "", "");
    TABS[7] = { id: 7, url: "https://page.test/watch/42", title: "Real Page Title" };
    check("a closed tab resolves without crashing",
          closedRes !== undefined, JSON.stringify(closedRes));

    // 12) several videos on one page: every playlist reaches the payload
    await loadPlaylist("r-vid-a", "https://cdn.example.com/hls/vid_a.m3u8");
    await loadPlaylist("r-vid-b", "https://cdn.example.com/hls/vid_b.m3u8");
    await loadPlaylist("r-vid-c", "https://cdn.example.com/hls/vid_c.m3u8");
    await openDownloadForTab(7, "", null, 300, "", "");
    await ticks(6);
    const detect4 = (globalThis.__port._out || []).filter((m) => m.type === "stream.detected").pop();
    const urls4 = ((detect4 && detect4.streams) || []).map((s) => s.playlistUrl);
    check("every video on the page reaches the payload",
          urls4.includes("https://cdn.example.com/hls/vid_a.m3u8") &&
          urls4.includes("https://cdn.example.com/hls/vid_b.m3u8") &&
          urls4.includes("https://cdn.example.com/hls/vid_c.m3u8"),
          JSON.stringify(urls4));

    // 12b) every stream filtered out (the tab moved to
    //      another page) is "no-streams", so the player's own file is tried;
    //      an empty list was sent and the app said "No stream found"
    const sentBefore = (globalThis.__port._out || []).filter((m) => m.type === "stream.detected").length;
    TABS[7].url = "https://page.test/elsewhere";
    const emptyRes = await openDownloadForTab(7, "", null, 300, "", "");
    TABS[7].url = "https://page.test/watch/42";
    await ticks(6);
    const sentAfter = (globalThis.__port._out || []).filter((m) => m.type === "stream.detected").length;
    check("no stream left after the filters is no-streams",
          emptyRes && emptyRes.ok === false && emptyRes.error === "no-streams",
          JSON.stringify(emptyRes));
    check("and nothing is sent to the app", sentAfter === sentBefore,
          String(sentAfter - sentBefore));

    // ---- app-not-running / disconnect / silent host ----
    // a fake host that replies WITHOUT an id (like app/native_host.py) must
    // resolve the ping immediately, not after the timeout
    let idlessResult = null;
    globalThis.__port.postMessage = () => {
      globalThis.__port.inject({ ok: false, error: "app-not-running" });
    };
    sendToApp({ type: "ping" }).then((r) => { idlessResult = r; });
    await ticks(2);
    check("id-less app-not-running resolves the ping",
          idlessResult && idlessResult.ok === false &&
          idlessResult.error === "app-not-running",
          JSON.stringify(idlessResult));

    // a disconnect with requests pending resolves them
    let discResult = null;
    globalThis.__port.postMessage = () => {};   // never replies
    sendToApp({ type: "ping" }).then((r) => { discResult = r; });
    if (globalThis.__onDisconnect) globalThis.__onDisconnect();
    await ticks(2);
    check("disconnect resolves pending requests",
          discResult && discResult.ok === false &&
          discResult.error === "app-not-running",
          JSON.stringify(discResult));

    // a silent host (no reply, no disconnect) times out at 2500 ms
    let silentResult = null;
    connectApp();
    globalThis.__runTimers(0);
    await ticks(6);
    globalThis.__port.postMessage = () => {};
    sendToApp({ type: "ping" }).then((r) => { silentResult = r; });
    globalThis.__runTimers(2500);
    await ticks(2);
    check("silent host ping times out at 2500ms",
          silentResult && silentResult.ok === false &&
          silentResult.error === "timeout",
          JSON.stringify(silentResult));

    // ---- never claim online before the app replies ----
    // The native host spends up to 3 s retrying the socket before it says
    // app-not-running. The popup must keep saying "not running" throughout.
    globalThis.__hostError = "app-not-running";
    for (let i = 0; i < 10; i++) {
      state.port = null;
      connectApp();
      check(`offline immediately after poll ${i}`, state.active === false,
            String(state.active));
      globalThis.__runTimers(1000);
      await ticks(2);
      check(`offline after closed-app poll ${i}`, state.active === false,
            String(state.active));
    }
    // The app starts mid-way: active only after a real welcome.
    globalThis.__hostError = null;
    state.port = null;
    connectApp();
    check("not active before the welcome", state.active === false,
          String(state.active));
    globalThis.__runTimers(0);
    await ticks(6);
    check("active after a real welcome", state.active === true,
          String(state.active));

    // ---- connectNative throwing is offline, with diagnostics ----
    const realConnect = browser.runtime.connectNative;
    browser.runtime.connectNative = () => { throw new Error("no native host"); };
    state.port = null;
    connectApp();
    check("connectNative throw stays dormant", state.active === false,
          String(state.active));
    check("connectNative throw is reported",
          state.portState === "disconnected" &&
          state.lastPingResult === "connectNative-error",
          JSON.stringify(diagnostics()));
    check("diagnostics stay local and complete",
          diagnostics().version === "0.3.0" &&
          diagnostics().port === "disconnected" &&
          !/https?:\/\//.test(JSON.stringify(diagnostics())),
          JSON.stringify(diagnostics()));
    browser.runtime.connectNative = realConnect;

    // ---- dormant/active link machine ----
    globalThis.__hostError = null;
    state.port = null;
    connectApp();
    globalThis.__runTimers(0);
    await ticks(8);
    check("link is active again for lifecycle checks", state.active === true,
          JSON.stringify(diagnostics()));
    state.streams.set(7, new Map([["x", { at: 1 }]]));
    state.requestHeaders.set("r", { at: 1 });
    if (globalThis.__onDisconnect) globalThis.__onDisconnect();
    await ticks(2);
    check("disconnect makes the extension dormant", state.active === false,
          JSON.stringify(diagnostics()));
    check("dormant removes stream caches", state.streams.size === 0,
          String(state.streams.size));
    check("dormant removes header caches", state.requestHeaders.size === 0,
          String(state.requestHeaders.size));
    // changed on purpose: the listeners stay, idle
    check("dormant keeps the listeners attached",
          state.listenersRegistered === true,
          String(state.listenersRegistered));
    await globalThis.__h_recv({
      requestId: "rd", tabId: 7, url: "https://cdn.test/dormant/master.m3u8",
      type: "xmlhttprequest", frameId: 0,
      responseHeaders: [{ name: "Content-Type", value: "application/vnd.apple.mpegurl" }],
    });
    await ticks(6);
    check("a dormant add-on ignores a playlist", state.streams.size === 0,
          String(state.streams.size));
    // the app's switch off, the link up: nothing is caught, but a
    // closed tab is still forgotten
    state.active = true;
    state.config = { detect_streams: false };
    state.pageUrl.set(9, "https://page.test/closed");
    await globalThis.__h_recv({
      requestId: "rx", tabId: 7, url: "https://cdn.test/off/master.m3u8",
      type: "xmlhttprequest", frameId: 0,
      responseHeaders: [{ name: "Content-Type", value: "application/vnd.apple.mpegurl" }],
    });
    await ticks(6);
    check("detection switched off catches nothing", state.streams.size === 0,
          String(state.streams.size));
    globalThis.__onRemoved && globalThis.__onRemoved(9);
    check("a closed tab is forgotten even with detection off", !state.pageUrl.has(9),
          String(state.pageUrl.has(9)) + " " + typeof globalThis.__onRemoved);
    state.config = { detect_streams: true };
    state.active = false;
    check("first reconnect backoff is 1 s", state.reconnectDelay === 1,
          String(state.reconnectDelay));

    // six failed reconnects must follow 1,2,4,8,10,10 s
    globalThis.__hostError = "app-not-running";
    if (state.retryTimer) clearTimeout(state.retryTimer);
    state.retryTimer = null;
    state.reconnectAttempt = 0;
    const delays = [];
    for (let i = 0; i < 6; i++) {
      scheduleReconnect();
      delays.push(state.reconnectDelay);
      clearTimeout(state.retryTimer);
      state.retryTimer = null;
    }
    check("backoff schedule is 1,2,4,8,10,10",
          JSON.stringify(delays) === JSON.stringify([1, 2, 4, 8, 10, 10]),
          JSON.stringify(delays));

    // the app finally starts after the long dormant period: welcome wins
    globalThis.__hostError = null;
    state.retryTimer = null;
    state.port = null;
    state.reconnectAttempt = 0;
    connectApp();
    globalThis.__runTimers(0);
    await ticks(8);
    check("late app start reaches active after a welcome",
          state.active === true, JSON.stringify(diagnostics()));

    // heartbeat loss: 0.4.0 judges silence on the missed-ping scale
    // ((MAX_MISSED_PINGS + 1) heartbeats, 20 s; it was 10 s)
    state.lastTrafficAt = Date.now() - LINK_TIMEOUT_MS - 1;
    const hb = intervals.filter((x) => x.ms === 5000).pop();
    if (hb) hb.fn();
    await ticks(2);
    check("heartbeat silence makes the extension dormant",
          state.active === false, JSON.stringify(diagnostics()));
    check("heartbeat loss reason is recorded",
          /heartbeat/.test(state.dormantReason), state.dormantReason);
    globalThis.__hostError = null;

    // incompatible app leaves the extension dormant with a message
    state.retryTimer = null;
    state.port = null;
    globalThis.__helloReply = {
      v: 2, type: "incompatible", re: "x", min_version: 2,
      message: "Update the app.",
    };
    connectApp();
    globalThis.__runTimers(0);
    await ticks(6);
    check("incompatible app stays dormant", state.active === false,
          JSON.stringify(diagnostics()));
    check("incompatible app has a message",
          /Update/.test(state.dormantReason), state.dormantReason);
    delete globalThis.__helloReply;

    // redetect.request focuses the page (fragment ignored) and waits for a
    // genuinely fresh playlist instead of replaying the old captured link
    state.retryTimer = null;
    state.port = null;
    connectApp();
    globalThis.__runTimers(0);
    await ticks(8);
    state.streams.set(7, new Map([[
      "https://cdn.example.com/hls/live.m3u8",
      { streamId: "https://cdn.example.com/hls/live.m3u8",
        playlistUrl: "https://cdn.example.com/hls/live.m3u8",
        kind: "hls", pageUrl: "https://page.test/watch/42",
        pageTitle: "Real Page Title", capture: { headers: {} }, at: Date.now() },
    ]]));
    globalThis.__tabUpdates.length = 0;
    globalThis.__hintMessages.length = 0;
    const before = (globalThis.__port._out || []).length;
    globalThis.__port.inject({
      v: 2, type: "redetect.request", id: "rr1", job_id: 9,
      page_url: "https://page.test/watch/42#player",
      stream_key: "https://cdn.example.com/hls/live.m3u8",
    });
    await ticks(8);
    const replies = (globalThis.__port._out || []).slice(before);
    const ack = replies.find((m) => m.type === "redetect.ack");
    check("redetect request is acked within 3 s",
          !!ack && ack.re === "rr1" && ack.found === true,
          JSON.stringify(replies));
    check("focus uses the open tab and ignores the fragment",
          globalThis.__tabUpdates.some((u) => u.id === 7 && u.opts.active),
          JSON.stringify(globalThis.__tabUpdates));
    check("the old captured playlist is not sent as the fresh link",
          !replies.some((m) => m.type === "stream.detected" && m.for_job === 9),
          JSON.stringify(replies));
    check("the page shows the waiting hint",
          globalThis.__hintMessages.some((h) =>
            h.id === 7 && h.msg.type === "sg:redetect-hint"),
          JSON.stringify(globalThis.__hintMessages));

    await loadPlaylist("r-watch", "https://cdn.example.com/hls/fresh.m3u8");
    // 0.4.0: sent when the 3 s collection window ends
    globalThis.__runTimers(3000);
    await ticks(8);
    const afterWatch = (globalThis.__port._out || []).slice(before);
    const detected = afterWatch.filter(
      (m) => m.type === "stream.detected" && m.for_job === 9);
    check("the first fresh playlist is sent for the waiting job",
          detected.length === 1 && detected[0].stream &&
          detected[0].stream.playlistUrl === "https://cdn.example.com/hls/fresh.m3u8",
          JSON.stringify(afterWatch));
    check("the watch and its hint are cleared after delivery",
          redetectWatches.size === 0 &&
          globalThis.__hintMessages.some((h) =>
            h.id === 7 && h.msg.type === "sg:redetect-hint-clear"),
          JSON.stringify(globalThis.__hintMessages));

    // a missing page is opened in a fresh tab, without the fragment
    globalThis.__tabCreates.length = 0;
    globalThis.__port.inject({
      v: 2, type: "redetect.request", id: "rr-open", job_id: 10,
      page_url: "https://page.test/not-open#chapter", stream_key: "",
    });
    await ticks(8);
    check("a missing page is opened once, without the fragment",
          globalThis.__tabCreates.length === 1 &&
          globalThis.__tabCreates[0].url === "https://page.test/not-open",
          JSON.stringify(globalThis.__tabCreates));

    // three minutes without a playlist tells the app and clears the watch
    globalThis.__port._out.length = 0;
    globalThis.__runTimers(180000);
    await ticks(2);
    const timeout = (globalThis.__port._out || []).find(
      (m) => m.type === "redetect.timeout" && m.job_id === 10);
    check("the three-minute watch sends redetect.timeout",
          !!timeout && timeout.nonce === "rr-open" && redetectWatches.size === 0,
          JSON.stringify(globalThis.__port._out));

    // an app cancel clears the watch immediately
    globalThis.__tabCreates.length = 0;
    globalThis.__port.inject({
      v: 2, type: "redetect.request", id: "rr-cancel", job_id: 11,
      page_url: "https://page.test/cancel-me", stream_key: "",
    });
    await ticks(8);
    globalThis.__port.inject({
      v: 2, type: "redetect.cancel", job_id: 11, nonce: "rr-cancel",
    });
    await ticks(4);
    check("redetect.cancel clears the browser watch", redetectWatches.size === 0,
          JSON.stringify(Array.from(redetectWatches.keys())));

    // losing the app clears every watch and does not leave a timeout behind
    globalThis.__port.inject({
      v: 2, type: "redetect.request", id: "rr-dormant", job_id: 12,
      page_url: "https://page.test/dormant", stream_key: "",
    });
    await ticks(8);
    globalThis.__onDisconnect();
    await ticks(4);
    check("disconnect/dormant clears the browser watch", redetectWatches.size === 0,
          JSON.stringify(Array.from(redetectWatches.keys())));

    return results;
  };

})();
/* ===================== ASSERTIONS ===================== */
/* (evaluated after background.js loads; see tests/test_extension_background.py) */
