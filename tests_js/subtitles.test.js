/* Subtitle files under quickjs, against the whole background bundle:
 * subtitle FILES the page loads (a .vtt / .srt, or a subtitle type) are
 * noted per tab (address, frame, time; memory only, at most 6, the newest)
 * and sent with the click's stream.detected as `subtitles`; never a part,
 * an image, a big file, a POST or an error; forgotten on a new page, a
 * video change in their frame and a dropped link. No new permission.
 */

/* ===================== STUBS ===================== */
(function start() {
  const TABS = { 7: { id: 7, url: "https://page.example.invalid/watch?v=1", title: "Page" } };
  globalThis.__features = ["file"];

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
    const xhr = (url, headers, extra) => response(url, headers, Object.assign({ type: "xmlhttprequest", method: "GET" }, extra || {}));
    // the player's playlist, so the click has a stream
    await globalThis.__h_recv(xhr("https://media.example.invalid/v/master.m3u8",
                                  { "Content-Type": "application/vnd.apple.mpegurl" }));
    const cases = [
      // first: a top-level page load (it starts a new page, which forgets the files)
      [response("https://subs.example.invalid/t/page.vtt", { "Content-Type": "text/html" }, { type: "main_frame" }), false],
      [xhr("https://subs.example.invalid/t/ep-en.vtt?sig=1", { "Content-Type": "text/vtt", "Content-Length": "4000" }), true],
      [response("https://subs.example.invalid/t/ep-ar.srt", { "Content-Type": "application/octet-stream" }, { method: "GET" }), true],
      [xhr("https://subs.example.invalid/t/track", { "Content-Type": "application/x-subrip; charset=utf-8" }), true],
      [xhr("https://subs.example.invalid/t/big.vtt", { "Content-Type": "text/vtt", "Content-Length": String(10 * MIB) }), false],
      [xhr("https://subs.example.invalid/t/p.vtt", { "Content-Type": "text/vtt" }, { method: "POST" }), false],
      [xhr("https://subs.example.invalid/t/gone.vtt", { "Content-Type": "text/vtt" }, { statusCode: 404 }), false],
      [xhr("https://media.example.invalid/v/seg-1.ts", { "Content-Type": "video/mp2t" }), false],
      [xhr("https://media.example.invalid/v/poster.png", { "Content-Type": "image/png" }), false],
    ];
    for (const [details, want] of cases) {
      const got = isSubtitleFile(details);
      check(`subtitle ${details.url} ${details.method || ""} -> ${want}`, got === want, got);
      await globalThis.__h_recv(details);
    }
    await flush();
    const port = globalThis.__port;
    let n = port._out.length;
    const res = await globalThis.__onMessage({ type: "sg:openStream", tabId: 7, streamId: "" }, {});
    await flush();
    const sent = port._out.slice(n).find((m) => m.type === "stream.detected");
    const urls = (sent && sent.subtitles || []).map((s) => s.url);
    check("the click sends the page's subtitle files with the stream", res && res.ok && sent &&
          sent.streams.length === 1 && urls.length === 3 &&
          urls.some((u) => u.indexOf("ep-en.vtt") >= 0) && urls.some((u) => u.indexOf("ep-ar.srt") >= 0) &&
          (sent.subtitles || []).every((s) => typeof s.at === "number"), JSON.stringify(sent && sent.subtitles));
    const ui = await globalThis.__onMessage({ type: "sg:getStreams", tabId: 7, tabUrl: "" }, {});
    check("the popup never sees a subtitle file's path", JSON.stringify(ui).indexOf("ep-en.vtt") < 0 &&
          JSON.stringify(ui).indexOf("ep-ar.srt") < 0 && JSON.stringify(ui).indexOf("/t/track") < 0,
          JSON.stringify(ui));

    for (let i = 0; i < 9; i++) {
      await globalThis.__h_recv(xhr(`https://subs.example.invalid/m/${i}.vtt`, { "Content-Type": "text/vtt" }));
    }
    await globalThis.__h_recv(xhr("https://subs.example.invalid/m/8.vtt", { "Content-Type": "text/vtt" }));
    const kept = subtitlesForTab(7);
    check("at most 6 per tab, the newest, each address once", kept.length === 6 &&
          kept[kept.length - 1].url.indexOf("/m/8.vtt") >= 0 &&
          new Set(kept.map((s) => s.url)).size === 6, JSON.stringify(kept.map((s) => s.url)));

    for (let i = 0; i < 5000; i++) Date.now();     // seen more than 2 s before the new page
    await globalThis.__h_recv(xhr("https://subs.example.invalid/q/just-before.vtt", { "Content-Type": "text/vtt" }));
    globalThis.__onUpdated && globalThis.__onUpdated(7, { url: "https://page.example.invalid/other" });
    const left = subtitlesForTab(7).map((s) => s.url);
    check("a new page forgets them, but not a file fetched just before it", left.length === 1 &&
          left[0].indexOf("just-before.vtt") >= 0, JSON.stringify(left));
    for (let i = 0; i < 5000; i++) Date.now();
    await globalThis.__h_recv(xhr("https://subs.example.invalid/f/in-player.vtt", { "Content-Type": "text/vtt" }, { frameId: 5 }));
    await globalThis.__h_recv(xhr("https://subs.example.invalid/f/in-top.vtt", { "Content-Type": "text/vtt" }, { frameId: 0 }));
    for (let i = 0; i < 5000; i++) Date.now();
    await globalThis.__h_recv(response("https://player.example.invalid/embed/2", { "Content-Type": "text/html" },
                                       { type: "sub_frame", frameId: 5 }));
    const after = subtitlesForTab(7).map((s) => s.url);
    check("a frame that loads another page forgets its own files only", after.length === 2 &&
          after.some((u) => u.indexOf("in-top.vtt") >= 0) && !after.some((u) => u.indexOf("in-player") >= 0),
          JSON.stringify(after));
    for (let i = 0; i < 5000; i++) Date.now();
    globalThis.__onUpdated && globalThis.__onUpdated(7, { url: "https://page.example.invalid/third" });

    await globalThis.__h_recv(xhr("https://subs.example.invalid/n/a.vtt", { "Content-Type": "text/vtt" }));
    Date.now();                       // the clock moves on
    for (let i = 0; i < 5000; i++) Date.now();
    await globalThis.__onMessage({ type: "sg:video-changed" }, { tab: { id: 7 }, frameId: 0 });
    check("a video change in its frame forgets them", subtitlesForTab(7).length === 0,
          JSON.stringify(subtitlesForTab(7)));

    await globalThis.__h_recv(xhr("https://subs.example.invalid/n/b.vtt", { "Content-Type": "text/vtt" }));
    deactivateStreams();
    check("a dropped link forgets them", state.subtitles.size === 0);
    registerStreamListeners();
    return results;
  };
})();
/* ===================== ASSERTIONS ===================== */
/* (evaluated after the background scripts load; see tests/test_extension_background.py) */
