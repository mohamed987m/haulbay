/* Extension 0.4.0 under quickjs, against the whole
 * background bundle: the same playlist seen again with a changed signature
 * (a re-signed link) is ONE entry that keeps the newest link. The key uses
 * the app's rules (app/hls/keys.stable_url_key). Hosts are invented.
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
    const urls = () => streamsForTab(7, "").map((s) => s.playlistUrl);

    globalThis.__h_recv(hls(CDN + "/v/index.m3u8?sig=aaa&expire=1&q=720"));
    await ticks(8);
    globalThis.__h_recv(hls(CDN + "/v/index.m3u8?q=720&expire=2&sig=bbb"));
    await ticks(8);
    check("a re-signed query is one entry", urls().length === 1, urls().join(" "));
    check("the entry keeps the newest link", (urls()[0] || "").indexOf("sig=bbb") >= 0,
          urls().join(" "));

    globalThis.__h_recv(hls(CDN + "/v/index.m3u8?sig=ccc&expire=3&q=480"));
    await ticks(8);
    check("another rendition is its own entry", urls().length === 2, urls().join(" "));

    globalThis.__h_recv(hls(CDN + "/p/id/9/sig/r1/index.m3u8"));
    await ticks(8);
    globalThis.__h_recv(hls(CDN + "/p/id/9/sig/r2/index.m3u8"));
    await ticks(8);
    check("a re-signed path is one entry", urls().length === 3, urls().join(" "));
    check("the path entry keeps the newest link",
          urls().some((u) => u.indexOf("/sig/r2/") >= 0)
          && !urls().some((u) => u.indexOf("/sig/r1/") >= 0), urls().join(" "));

    globalThis.__h_recv(hls("https://other.example.invalid/v/index.m3u8?sig=ddd&q=720"));
    await ticks(8);
    check("another host is its own entry", urls().length === 4, urls().join(" "));

    // the popup's stream id still works and sends the newest link
    const first = streamsForTab(7, "")[0];
    globalThis.__port._out.length = 0;
    await openDownloadForTab(7, first.streamId, null, null, "", "");
    const sent = globalThis.__port._out.find((m) => m.type === "stream.detected");
    // the newest first, then the older address
    check("download sends the newest link first, then the older one",
          sent && sent.streams.length === 2
          && sent.streams[0].playlistUrl.indexOf("sig=bbb") >= 0
          && sent.streams[1].playlistUrl.indexOf("sig=aaa") >= 0,
          JSON.stringify(sent && sent.streams));
    check("the detect message has no old action field", sent && !("action" in sent));

    // a master whose qualities differ from it only in a value
    // that may NAME a playlist (id=, /source/N/) shares their key. The popup
    // shows one row; the click sends the newest address AND the earlier ones,
    // so the app still gets the master (it groups them by the key)
    const clickSends = async (tabId) => {
      globalThis.__port._out.length = 0;
      await openDownloadForTab(tabId, null, null, null, "", "");
      const det = globalThis.__port._out.find((m) => m.type === "stream.detected");
      return det ? det.streams.map((s) => s.playlistUrl.replace(CDN, "")) : [];
    };
    const at = (tabId) => ({ tabId });
    for (const [tabId, form] of [[8, (n) => "/hls/playlist.m3u8?id=" + n],
                                 [9, (n) => "/hls/source/" + n + "/index.m3u8"]]) {
      for (const n of ["m1", "v720", "v480"]) {
        globalThis.__h_recv(response(CDN + form(n), "application/vnd.apple.mpegurl", at(tabId)));
        await ticks(8);
      }
      const sends = await clickSends(tabId);
      check("17B: one row in the popup (" + form("N") + ")",
            streamsForTab(tabId, "").length === 1, JSON.stringify(streamsForTab(tabId, "")));
      check("17B: the click sends the master too, newest first (" + form("N") + ")",
            JSON.stringify(sends) === JSON.stringify([form("v480"), form("v720"), form("m1")]),
            JSON.stringify(sends));
    }
    for (const n of [1, 2, 3, 4, 5, 6]) {
      globalThis.__h_recv(response(CDN + "/hls/p.m3u8?id=" + n, "application/vnd.apple.mpegurl", at(10)));
      await ticks(8);
    }
    const capped = await clickSends(10);
    check("17B: at most 4 earlier addresses are kept",
          capped.length === 5 && capped[0] === "/hls/p.m3u8?id=6" && capped[4] === "/hls/p.m3u8?id=2",
          JSON.stringify(capped));
    // review: the 8 sent addresses take every entry first, then earlier ones
    for (const u of ["/hls/q.m3u8?id=1", "/hls/q.m3u8?id=2", "/hls/q.m3u8?id=3",
                     "/d1/i.m3u8", "/d2/i.m3u8", "/d3/i.m3u8", "/d4/i.m3u8", "/d5/i.m3u8"]) {
      globalThis.__h_recv(response(CDN + u, "application/vnd.apple.mpegurl", at(12)));
      await ticks(8);
    }
    const many = await clickSends(12);
    check("17B: every entry is sent before the earlier addresses",
          JSON.stringify(many.slice(0, 6)) === JSON.stringify(["/hls/q.m3u8?id=3", "/d1/i.m3u8",
            "/d2/i.m3u8", "/d3/i.m3u8", "/d4/i.m3u8", "/d5/i.m3u8"]) && many.length === 8,
          JSON.stringify(many));
    // third look: ANY difference keeps the earlier address (a master may
    // differ from its qualities only in a token); the same address once
    for (const [tabId, form] of [[13, (n) => "/hls/index.m3u8?token=" + n],
                                 [14, (n) => "/hls/c/" + n + "/index.m3u8"],
                                 [15, (n) => "/hls/i.m3u8?e=" + n + "&st=x" + n]]) {
      for (const n of ["m1", "v720", "v480"]) {
        globalThis.__h_recv(response(CDN + form(n), "application/vnd.apple.mpegurl", at(tabId)));
        await ticks(8);
      }
      const sends = await clickSends(tabId);
      check("17B: every different address is sent (" + form("N") + ")",
            JSON.stringify(sends) === JSON.stringify([form("v480"), form("v720"), form("m1")]),
            JSON.stringify(sends));
      const row = streamsForTab(tabId, "")[0] || {};
      check("17B: the row counts 3 addresses seen, 3 different (" + form("N") + ")",
            row.seen === 3 && row.different === 3, JSON.stringify(row));
    }
    for (let i = 0; i < 3; i++) {
      globalThis.__h_recv(response(CDN + "/hls/same.m3u8", "application/vnd.apple.mpegurl", at(16)));
      await ticks(8);
    }
    const same = await clickSends(16);
    const row16 = streamsForTab(16, "")[0] || {};
    check("17B: the same address 3 times is sent once, counted 3 seen, 1 different",
          JSON.stringify(same) === JSON.stringify(["/hls/same.m3u8"]) &&
          row16.seen === 3 && row16.different === 1, JSON.stringify({ same, row16 }));
    return results;
  };
})();
/* ===================== ASSERTIONS ===================== */
/* (evaluated after the background scripts load; see tests/test_extension_background.py) */
