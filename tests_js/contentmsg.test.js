/* Extension 0.4.0 under quickjs, against the whole
 * background bundle: a content script (a sender with a tab) gets only
 * {ok, active} - never a stream, a playlist URL, diagnostics or media
 * facts. The popup (no tab) still gets the streams. Hosts are invented.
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
      onMessage: { addListener: (fn) => { globalThis.__onRuntimeMessage = fn; }, removeListener: () => {} },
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
    const PAGE = "https://page.example.invalid/watch";
    globalThis.__h_recv(response("https://cdn.example.invalid/v/index.m3u8?sig=secret",
                                 "application/vnd.apple.mpegurl"));
    await ticks(8);
    const fromTab = { tab: { id: 7, url: PAGE } };
    for (const type of ["sg:uiState", "sg:getStreams"]) {
      const res = await globalThis.__onRuntimeMessage({ type }, fromTab);
      check(`${type} to a content script is only {ok, active}`,
            res && JSON.stringify(Object.keys(res).sort()) === '["active","ok"]',
            JSON.stringify(res));
      check(`${type} to a content script carries no URL`,
            JSON.stringify(res || {}).indexOf("example.invalid") < 0, JSON.stringify(res));
      check(`${type} to a content script says active`, res && res.active === true);
    }
    const popup = await globalThis.__onRuntimeMessage(
      { type: "sg:getStreams", tabId: 7, tabUrl: PAGE }, {});
    check("the popup still gets the stream",
          popup && popup.streams && popup.streams.length === 1
          && popup.streams[0].playlistUrl.indexOf("sig=secret") >= 0,
          JSON.stringify(popup && popup.streams));
    return results;
  };
})();
/* ===================== ASSERTIONS ===================== */
/* (evaluated after the background scripts load; see tests/test_extension_background.py) */
