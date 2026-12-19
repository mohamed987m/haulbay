/* Extension 0.4.0 under quickjs, against the whole
 * background bundle (state.js, streams.js, commands.js, main.js):
 *   - classifyResponse: HLS playlist / stream segment / other media / other
 *   - per-tab counts and the last unreported media requests: host, type and
 *     status only - never a path, a query or a header
 *   - the plain-file message flag (media requests, no stream)
 *   - a negative ack or an older app's "unknown-type" error
 *     keeps the link; only the host's own error drops it; two missed pings
 *     are tolerated, the third drops the link
 *   - sizes: asked from the app once per stream, cached; no answer (an older
 *     app) shows nothing and keeps the link
 */

/* ===================== STUBS ===================== */
(function start() {
  const TABS = { 7: { id: 7, url: "https://page.example.invalid/watch", title: "Page" } };
  globalThis.__replies = {};      // message type -> reply builder (or null: silence)

  const makePort = function () {
    const listeners = [];
    return {
      _out: [],
      onMessage: { addListener: (fn) => listeners.push(fn), removeListener: () => {} },
      onDisconnect: { addListener: (fn) => { globalThis.__onDisconnect = fn; } },
      postMessage(msg) {
        this._out.push(msg);
        let reply;
        if (msg.type === "hello") {
          reply = { v: 2, type: "welcome", re: msg.id, config: { detect_streams: true } };
        } else if (msg.type in globalThis.__replies) {
          const build = globalThis.__replies[msg.type];
          if (build === null) return;          // the app stays silent
          reply = Object.assign({ re: msg.id }, build(msg));
        } else if (msg.type === "ping") {
          reply = { v: 2, type: "pong", ok: true, re: msg.id };
        } else {
          reply = { v: 2, type: "ack", ok: true, re: msg.id };
        }
        setTimeout(() => listeners.slice().forEach((fn) => fn(reply)));
      },
      inject(msg) { listeners.slice().forEach((fn) => fn(msg)); },
    };
  };

  globalThis.browser = {
    runtime: {
      connectNative() { const p = makePort(); globalThis.__port = p; return p; },
      lastError: null,
      onMessage: { addListener: () => {}, removeListener: () => {} },
      getManifest: () => ({ version: "0.4.0" }),
      sendMessage: () => Promise.resolve({}),
    },
    webRequest: {
      onBeforeSendHeaders: { addListener: (fn) => { globalThis.__h_send = fn; } },
      onHeadersReceived: { addListener: (fn) => { globalThis.__h_recv = fn; } },
      onCompleted: { addListener: () => {} },
      onErrorOccurred: { addListener: () => {} },
    },
    tabs: {
      get: (id) => Promise.resolve(TABS[id] || { id, url: "", title: "" }),
      query: () => Promise.resolve(Object.values(TABS)),
      sendMessage: () => Promise.resolve({ ok: true }),
      onRemoved: { addListener: () => {} },
      onUpdated: { addListener: () => {} },
    },
    browserAction: {
      setBadgeText: () => ({ catch: () => {} }),
      setBadgeBackgroundColor: () => ({ catch: () => {} }),
    },
    notifications: { create: () => {} },
  };

  const timers = [];
  let timerId = 0;
  globalThis.setTimeout = (fn, ms) => { timers.push({ id: ++timerId, fn, ms: ms || 0 }); return timerId; };
  globalThis.clearTimeout = (id) => {
    const i = timers.findIndex((t) => t.id === id);
    if (i >= 0) timers.splice(i, 1);
  };
  globalThis.__runTimers = (budgetMs) => {
    for (const t of timers.filter((x) => x.ms <= budgetMs)) {
      timers.splice(timers.indexOf(t), 1);
      t.fn();
    }
  };
  const intervals = [];
  globalThis.setInterval = (fn, ms) => { intervals.push({ fn, ms }); return ++timerId; };
  globalThis.clearInterval = () => {};
  let now = 1000000;
  Date.now = () => (now += 1);

  const ticks = async (n) => { for (let i = 0; i < n; i++) await null; };
  const results = [];
  const check = (name, cond, detail) =>
    results.push({ name, ok: !!cond, detail: detail ? String(detail) : "" });

  const response = (url, ctype, extra) => Object.assign({
    requestId: "x" + Math.random(), tabId: 7, frameId: 0, url, type: "xmlhttprequest",
    statusCode: 200, responseHeaders: ctype ? [{ name: "Content-Type", value: ctype }] : [],
  }, extra || {});

  globalThis.__results = null;
  globalThis.__run = async () => {
    globalThis.__runTimers(0);
    await ticks(8);
    check("the link is active after the welcome", state.active === true, state.dormantReason);

    // ---- the classifier
    const kinds = [
      [response("https://cdn.example.invalid/v/index.m3u8?sig=1", ""), "hls"],
      [response("https://cdn.example.invalid/api/manifest", "application/vnd.apple.mpegurl"), "hls"],
      [response("https://cdn.example.invalid/v/seg12.ts?sig=2", "video/mp2t"), "segment"],
      [response("https://cdn.example.invalid/v/part3.m4s", "video/iso.segment"), "segment"],
      [response("https://files.example.invalid/movie.mp4?t=9", "video/mp4",
                { type: "media", statusCode: 206 }), "media"],
      [response("https://files.example.invalid/sound", "audio/mpeg"), "media"],
      [response("https://files.example.invalid/clip", "", { type: "media" }), "media"],
      [response("https://www.example.invalid/style.css", "text/css"), ""],
      [response("https://www.example.invalid/logo.png", "image/png", { type: "image" }), ""],
    ];
    for (const [details, want] of kinds) {
      const got = classifyResponse(details);
      check(`classify ${details.url} -> ${want || "other"}`, got === want, got);
    }

    // ---- counts, the recent list and the plain-file flag
    globalThis.__h_recv(response("https://files.example.invalid/private/movie.mp4?token=secret",
                                 "video/mp4; codecs=avc1", { type: "media", statusCode: 206 }));
    globalThis.__h_recv(response("https://cdn.example.invalid/v/seg1.ts", "video/mp2t"));
    await ticks(8);
    let facts = mediaFacts(7);
    check("a media request is counted", facts.media === 1, JSON.stringify(facts));
    check("a segment is counted as ignored", facts.segments === 1, JSON.stringify(facts));
    check("media and no stream: the plain-file message", facts.plainFile === true);
    const recent = JSON.stringify(facts.recent);
    check("the recent list has host, type and status",
          facts.recent.length === 1 && facts.recent[0].host === "files.example.invalid" &&
          facts.recent[0].type === "video/mp4" && facts.recent[0].status === 206, recent);
    check("no path, query or token in the recent list",
          !/private|movie|token|secret|\?/.test(recent), recent);

    globalThis.__h_send({ requestId: "p1", tabId: 7, frameId: 0, type: "xmlhttprequest",
                          url: "https://cdn.example.invalid/v/index.m3u8",
                          requestHeaders: [{ name: "Referer", value: "https://page.example.invalid/" }] });
    await globalThis.__h_recv(Object.assign(
      response("https://cdn.example.invalid/v/index.m3u8", "application/vnd.apple.mpegurl"),
      { requestId: "p1" }));
    await ticks(8);
    facts = mediaFacts(7);
    check("an HLS playlist is counted as reported", facts.hls === 1, JSON.stringify(facts));
    check("a stream was found: no plain-file message", facts.plainFile === false);

    // ---- sizes: asked once, cached
    let sizeAsks = 0;
    globalThis.__replies["size.request"] = (msg) => {
      sizeAsks += 1;
      return { v: 2, type: "size.result", ok: true, sizes: msg.streams.map(
        (s) => ({ streamId: s.streamId, total: 21 * 1024 * 1024, quality: 2 })) };
    };
    requestSizes(7, TABS[7].url);
    let listed = streamsForTab(7, TABS[7].url);
    check("a size question is pending first", listed[0].size && listed[0].size.state === "pending",
          JSON.stringify(listed[0].size));
    globalThis.__runTimers(0);
    await ticks(12);
    listed = streamsForTab(7, TABS[7].url);
    check("the answer is kept with the stream",
          listed[0].size.state === "done" && listed[0].size.total === 21 * 1024 * 1024 &&
          listed[0].size.quality === 2, JSON.stringify(listed[0].size));
    requestSizes(7, TABS[7].url);
    globalThis.__runTimers(0);
    await ticks(8);
    check("a stream is asked about once", sizeAsks === 1, sizeAsks);
    const asked = globalThis.__port._out.find((m) => m.type === "size.request");
    check("the question carries the stream and its capture",
          asked && asked.streams[0].playlistUrl.indexOf("index.m3u8") >= 0 &&
          asked.streams[0].capture, JSON.stringify(asked && asked.streams[0]));

    // ---- an older app answers "unknown-type": no size, the link stays
    state.sizes.clear();
    globalThis.__replies["size.request"] = () =>
      ({ v: 2, type: "error", code: "unknown-type", message: "Unknown message type." });
    requestSizes(7, TABS[7].url);
    globalThis.__runTimers(0);
    await ticks(12);
    listed = streamsForTab(7, TABS[7].url);
    check("an older app: no size shown", listed[0].size.state === "none",
          JSON.stringify(listed[0].size));
    check("an older app's error keeps the link", state.active === true, state.dormantReason);

    // ---- a negative ack keeps the link
    globalThis.__port.inject({ v: 2, type: "ack", ok: false, re: "nothing" });
    await ticks(4);
    check("a negative ack keeps the link", state.active === true, state.dormantReason);

    // ---- two missed pings are tolerated, the third drops the link
    globalThis.__replies.ping = null;
    const beat = intervals.find((i) => i.ms === HEARTBEAT_MS);
    for (let n = 1; n <= 3; n++) {
      state.lastTrafficAt = Date.now();     // only the pings go unanswered
      beat.fn();
      await ticks(4);
      globalThis.__runTimers(PING_TIMEOUT_MS);
      await ticks(8);
      check(`after ${n} missed ping(s) the link is ${n < 3 ? "kept" : "dropped"}`,
            state.active === (n < 3), `${state.missedPings} ${state.dormantReason}`);
    }

    // ---- the host's own error drops the link
    delete globalThis.__replies.ping;
    globalThis.__runTimers(60000);           // the reconnect
    await ticks(12);
    check("reconnected after the drop", state.active === true, state.dormantReason);
    globalThis.__port.inject({ ok: false, error: "app-not-running" });
    await ticks(4);
    check("the host's error drops the link", state.active === false);

    return results;
  };
})();
/* ===================== ASSERTIONS ===================== */
/* (evaluated after the background scripts load; see tests/test_extension_background.py) */
