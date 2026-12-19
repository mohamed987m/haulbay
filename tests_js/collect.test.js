/* Extension 0.4.0 under quickjs, against the whole background
 * bundle: for a job that waits for a fresh link, every playlist seen within
 * 3 s after the first one is sent in ONE stream.detected{for_job, streams}
 * message (re-signed duplicates once, newest link). The first playlist stays
 * in the old `stream` field so an older app still works. Hosts are invented.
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
    const CDN = "https://cdn.example.invalid";
    const hls = (url) => response(url, "application/vnd.apple.mpegurl");
    const detected = () => globalThis.__port._out.filter(
      (m) => m.type === "stream.detected" && m.for_job === 5);

    globalThis.__port.inject({ v: 2, type: "redetect.request", id: "n1", job_id: 5,
                               page_url: "https://page.example.invalid/watch" });
    await ticks(12);
    check("the watch started", redetectWatches.has("5"));

    globalThis.__h_recv(hls(CDN + "/v/master.m3u8?sig=a1"));
    await ticks(8);
    globalThis.__h_recv(hls(CDN + "/v/720.m3u8?sig=b1"));
    await ticks(8);
    globalThis.__h_recv(hls(CDN + "/v/master.m3u8?sig=a2"));
    await ticks(8);
    check("nothing is sent before the 3 s window ends", detected().length === 0,
          JSON.stringify(detected()));

    globalThis.__runTimers(3000);
    await ticks(8);
    globalThis.__h_recv(hls(CDN + "/v/480.m3u8?sig=c1"));
    await ticks(8);
    globalThis.__runTimers(3000);
    await ticks(8);
    const msgs = detected();
    check("one message for the waiting job", msgs.length === 1, JSON.stringify(msgs));
    const m = msgs[0] || {};
    const list = (m.streams || []).map((s) => s.playlistUrl);
    // an older address of an entry follows it
    check("every playlist of the window is sent", list.length === 3, list.join(" "));
    check("a re-signed playlist is sent with the newest link first",
          list[0] && list[0].indexOf("sig=a2") >= 0 && list.indexOf(CDN + "/v/master.m3u8?sig=a1") > 0,
          list.join(" "));
    check("a playlist after the window is not sent",
          !list.some((u) => u.indexOf("480") >= 0), list.join(" "));
    check("every entry carries its capture",
          (m.streams || []).every((s) => s.capture && s.capture.headers));
    check("the first playlist stays in the old stream field (older apps)",
          m.stream && m.stream.playlistUrl === list[0], JSON.stringify(m.stream));
    check("the watch ended", !redetectWatches.has("5"));

    // a job whose master shares its key with its
    // qualities gets its master back first, even when a quality came last
    globalThis.__port.inject({ v: 2, type: "redetect.request", id: "n2", job_id: 6,
                               page_url: "https://page.example.invalid/watch",
                               stream_key: CDN + "/hls/p.m3u8?id=m1&sig=old" });
    await ticks(12);
    globalThis.__h_recv(hls(CDN + "/hls/p.m3u8?id=m1&sig=new"));
    await ticks(8);
    globalThis.__h_recv(hls(CDN + "/hls/p.m3u8?id=v720&sig=new"));
    await ticks(8);
    globalThis.__runTimers(3000);
    await ticks(8);
    const m6 = globalThis.__port._out.find((x) => x.type === "stream.detected" && x.for_job === 6) || {};
    const list6 = (m6.streams || []).map((s) => s.playlistUrl.replace(CDN, ""));
    check("17B: re-detect sends the job's own master first",
          list6[0] === "/hls/p.m3u8?id=m1&sig=new" && list6.indexOf("/hls/p.m3u8?id=v720&sig=new") > 0,
          JSON.stringify(list6));
    return results;
  };
})();
/* ===================== ASSERTIONS ===================== */
/* (evaluated after the background scripts load; see tests/test_extension_background.py) */
