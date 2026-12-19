/* Extension 0.5.0 under quickjs, against the whole
 * background bundle: DASH manifests (.mpd, application/dash+xml) are listed
 * as kind "dash" only for an app whose welcome lists "dash"; for an older
 * app they are not reported at all (it would read them as HLS). */

/* ===================== STUBS ===================== */
(function start() {
  const TABS = { 7: { id: 7, url: "https://page.example.invalid/watch?v=1", title: "Page" } };
  globalThis.__features = ["file", "sniff", "dash"];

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
      onUpdated: { addListener: () => {} },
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
    const mpd = (url, ctype) => response(url, ctype ? { "Content-Type": ctype } : {}, { type: "xmlhttprequest" });
    check("a .mpd path is a DASH manifest", isDashResponse("https://media.example.invalid/v/manifest.mpd?t=1", ""));
    check("the DASH type is a DASH manifest", isDashResponse("https://media.example.invalid/v/m", "application/dash+xml"));
    check("an HLS playlist is not DASH", !isDashResponse("https://media.example.invalid/v/i.m3u8", ""));
    await globalThis.__h_recv(mpd("https://media.example.invalid/v/manifest.mpd?t=1", "application/dash+xml"));
    await flush();
    const listed = streamsForTab(7, "");
    check("listed as kind dash", listed.length === 1 && listed[0].kind === "dash", JSON.stringify(listed));
    const n = globalThis.__port._out.length;
    await globalThis.__onMessage({ type: "sg:openStream", tabId: 7, streamId: "" }, {});
    await flush();
    const sent = globalThis.__port._out.slice(n).find((m) => m.type === "stream.detected");
    check("sent with its kind", sent && sent.streams[0].kind === "dash", JSON.stringify(sent));

    state.config = { detect_streams: true, features: ["file"] };
    const m2 = globalThis.__port._out.length;
    await globalThis.__onMessage({ type: "sg:openStream", tabId: 7, streamId: "" }, {});
    await flush();
    const late = globalThis.__port._out.slice(m2).find((m) => m.type === "stream.detected");
    check("a DASH entry is not sent once the app stops listing dash",
          !late || late.streams.every((s) => s.kind !== "dash"), JSON.stringify(late));
    state.streams.clear();
    await globalThis.__h_recv(mpd("https://media.example.invalid/w/manifest.mpd", "application/dash+xml"));
    await flush();
    check("an app without dash never hears of it", streamsForTab(7, "").length === 0,
          JSON.stringify(streamsForTab(7, "")));
    return results;
  };
})();
/* ===================== ASSERTIONS ===================== */
/* (evaluated after the background scripts load; see tests/test_extension_background.py) */
