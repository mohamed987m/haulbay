/* Extension 0.5.0 under quickjs, against the whole
 * background bundle: hidden-playlist CANDIDATES.
 *   - a candidate is an xhr/other GET answered 200/206 with no type, a text or
 *     octet-stream type, no known static extension and a small or missing
 *     length; never a playlist, a part, a file, a frame, a script, a 16-byte key
 *   - at most 4 per tab, merged by address without query, memory only; the
 *     popup sees only their count
 *   - the Download path sends them only when the tab has no stream and only
 *     to an app whose welcome lists "sniff", marked candidate: true
 */

/* ===================== STUBS ===================== */
(function start() {
  const TABS = { 7: { id: 7, url: "https://page.example.invalid/watch?v=1", title: "Page" } };
  globalThis.__features = ["file", "sniff"];

  const makePort = function () {
    const listeners = [];
    return {
      _out: [],
      onMessage: { addListener: (fn) => listeners.push(fn), removeListener: () => {} },
      onDisconnect: { addListener: () => {} },
      postMessage(msg) {
        this._out.push(msg);
        let reply;
        if (msg.type === "hello") {
          const config = { detect_streams: true };
          if (globalThis.__features) config.features = globalThis.__features;
          reply = { v: 2, type: "welcome", re: msg.id, config };
        } else {
          reply = { v: 2, type: "ack", ok: true, re: msg.id };
        }
        setTimeout(() => listeners.slice().forEach((fn) => fn(reply)));
      },
    };
  };

  globalThis.__menus = [];
  globalThis.browser = {
    runtime: {
      connectNative() { const p = makePort(); globalThis.__port = p; return p; },
      lastError: null,
      onMessage: { addListener: (fn) => { globalThis.__onMessage = fn; }, removeListener: () => {} },
      getManifest: () => ({ version: "0.5.0" }),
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
      onUpdated: { addListener: (fn) => { globalThis.__onUpdated = fn; } },
    },
    contextMenus: {
      create: (item) => { globalThis.__menus.push(item); },
      onClicked: { addListener: (fn) => { globalThis.__menuClick = fn; } },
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
  globalThis.setInterval = () => ++timerId;
  globalThis.clearInterval = () => {};
  let now = 1000000;
  Date.now = () => (now += 1);

  const ticks = async (n) => { for (let i = 0; i < n; i++) await null; };
  const results = [];
  const check = (name, cond, detail) =>
    results.push({ name, ok: !!cond, detail: detail ? String(detail) : "" });

  const MIB = 1024 * 1024;
  const response = (url, headers, extra) => Object.assign({
    requestId: "r" + Math.random(), tabId: 7, frameId: 0, url, type: "media",
    statusCode: 200,
    responseHeaders: Object.entries(headers || {}).map(([name, value]) => ({ name, value })),
  }, extra || {});
  const flush = async () => {
    for (let i = 0; i < 4; i++) { globalThis.__runTimers(1000000); await ticks(8); }
  };

  globalThis.__results = null;
  globalThis.__run = async () => {
    await flush();
    check("the app lists sniff", appHasFeature("sniff"), JSON.stringify(state.config));
    const xhr = (url, headers, extra) => response(url, headers, Object.assign({ type: "xmlhttprequest", method: "GET" }, extra || {}));
    const cases = [
      [xhr("https://media.example.invalid/p/x/hls/", { "Content-Type": "text/plain", "Content-Length": "900" }), true],
      [xhr("https://media.example.invalid/p/x/list", { "Content-Type": "application/octet-stream" }), true],
      [xhr("https://media.example.invalid/p/x/list2", {}), true],
      [xhr("https://media.example.invalid/key", { "Content-Type": "application/octet-stream", "Content-Length": "16" }), false],
      [xhr("https://media.example.invalid/app.js", { "Content-Type": "text/plain" }), false],
      [xhr("https://media.example.invalid/api/data", { "Content-Type": "application/json" }), false],
      [xhr("https://media.example.invalid/p/0001.html", { "Content-Type": "application/octet-stream" }), false],
      [xhr("https://media.example.invalid/v.m3u8", { "Content-Type": "text/plain" }), false],
      [xhr("https://media.example.invalid/p/big", { "Content-Type": "text/plain", "Content-Length": String(5 * MIB) }), false],
      [xhr("https://media.example.invalid/p/post", { "Content-Type": "text/plain" }, { method: "POST" }), false],
      [xhr("https://media.example.invalid/p/err", { "Content-Type": "text/plain" }, { statusCode: 404 }), false],
      [response("https://media.example.invalid/", { "Content-Type": "text/plain" }, { type: "main_frame" }), false],
    ];
    for (const [details, want] of cases) {
      const got = isCandidate(details);
      check(`candidate ${details.url} ${details.method || ""} -> ${want}`, got === want, got);
    }
    for (let i = 0; i < 6; i++) {
      await globalThis.__h_recv(xhr(`https://media.example.invalid/c${i}/?sig=${i}`, { "Content-Type": "text/plain" }));
    }
    await globalThis.__h_recv(xhr("https://media.example.invalid/c5/?sig=again", { "Content-Type": "text/plain" }));
    await flush();
    const kept = candidatesForTab(7);
    check("at most 4 per tab, the newest, merged without the query", kept.length === 4 &&
          kept[kept.length - 1].playlistUrl.indexOf("sig=again") >= 0, JSON.stringify(kept.map((c) => c.playlistUrl)));
    const ui = await globalThis.__onMessage({ type: "sg:getStreams", tabId: 7, tabUrl: "" }, {});
    check("the popup sees only a count", ui && ui.candidates === 4 && JSON.stringify(ui).indexOf("media.example.invalid/c") < 0,
          JSON.stringify(ui));

    const port = globalThis.__port;
    let n = port._out.length;
    const res = await globalThis.__onMessage({ type: "sg:openStream", tabId: 7, streamId: "" }, {});
    await flush();
    const sent = port._out.slice(n).find((m) => m.type === "stream.detected");
    check("no stream: the candidates go to the app, marked", res && res.ok && sent && sent.streams.length === 4 &&
          sent.streams.every((s) => s.candidate === true && s.capture), JSON.stringify(sent));

    // a new page drops the old page's candidates (and their headers)
    globalThis.__onUpdated && globalThis.__onUpdated(7, { url: "https://page.example.invalid/other" });
    check("navigation clears the candidates", candidatesForTab(7).length === 0,
          JSON.stringify(candidatesForTab(7)));
    await globalThis.__h_recv(xhr("https://media.example.invalid/c9/", { "Content-Type": "text/plain" }));
    deactivateStreams();
    check("a dropped link clears the candidates and files", state.candidates.size === 0 && state.files.size === 0);
    registerStreamListeners();

    state.config = { detect_streams: true, features: ["file"] };
    n = port._out.length;
    const old = await globalThis.__onMessage({ type: "sg:openStream", tabId: 7, streamId: "" }, {});
    await flush();
    check("an app without sniff gets no candidates", old && old.ok === false &&
          !port._out.slice(n).some((m) => m.type === "stream.detected"), JSON.stringify(old));

    // a Firefox request naming only its origin keeps it
    state.pageUrl.set(7, "https://page.example.invalid/elsewhere");
    const top = topDocument({ tabId: 7, frameId: 0, originUrl: "https://page.example.invalid/watch?v=1" });
    check("C4: a request with only originUrl keeps it", top === "https://page.example.invalid/watch?v=1", top);
    return results;
  };
})();
/* ===================== ASSERTIONS ===================== */
/* (evaluated after the background scripts load; see tests/test_extension_background.py) */
