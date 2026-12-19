/* The page's button where nothing was caught, under quickjs, against the whole background
 * bundle: the page's button on a page where nothing was caught hands the
 * page (its address and title, never a cookie) to an app that lists
 * "pagereader"; an older app keeps today's "no-streams" answer.
 */

/* ===================== STUBS ===================== */
(function start() {
  const TOP = "https://top.invented-a.test/show/1";
  const TABS = {};
  for (const id of [7, 8, 9, 10, 11]) TABS[id] = { id, url: TOP, title: "Show" };
  globalThis.__features = ["file", "sniff", "pagereader"];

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
    // Chrome's site access: <all_urls> is held unless the user chose less
    permissions: { contains: async (p) => { globalThis.__askedAll = p; return globalThis.__allUrls !== false; } },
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
      setBadgeText: (o) => { (globalThis.__badges = globalThis.__badges || []).push(o);
                             return { catch: () => {} }; },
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
  const advance = (ms) => { now += ms; };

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
    const port = globalThis.__port;
    const click = async (tabId, frameId, url) => {
      const n = port._out.length;
      const res = await globalThis.__onMessage({ type: "sg:playerDownload", tabId: null, position: 3,
        duration: 744, pageUrl: url, title: "Player", src: "" }, { tab: TABS[tabId], frameId, url });
      await flush();
      return { res, out: port._out.slice(n) };
    };

    let r = await click(7, 0, TOP);
    const sent = r.out.find((m) => m.type === "page.open");
    check("nothing caught: the page goes to an app that reads pages",
          sent && sent.page && sent.page.url === TOP && sent.page.title === "Show", JSON.stringify(r.out));
    check("the answer is the app's (ok)", r.res && r.res.ok === true, JSON.stringify(r.res));
    // the button says Haulbay is reading, not "Sent to app"
    check("a page sent to be read is marked as reading", r.res && r.res.reading === true,
          JSON.stringify(r.res));
    check("no stream message and no cookie are sent", sent && !("streams" in sent) &&
          !JSON.stringify(sent).toLowerCase().includes("cookie"), JSON.stringify(sent));

    // a frame's button: the tab's top page is sent (the address the reader knows)
    r = await click(8, 5, "https://player.invented-b.test/embed/7");
    const fromFrame = r.out.find((m) => m.type === "page.open");
    check("a frame's button sends the tab's page", fromFrame && fromFrame.page.url === TOP,
          JSON.stringify(r.out));

    // an older app without "pagereader": today's answer, nothing new sent
    state.config.features = ["file", "sniff"];
    r = await click(9, 0, TOP);
    check("an older app gets no page.open", !r.out.some((m) => m.type === "page.open"),
          JSON.stringify(r.out));
    check("an older app keeps the no-streams answer", r.res && r.res.error === "no-streams",
          JSON.stringify(r.res));

    // Windows test 6: Chrome's Site access "On click" holds the clicked site
    // only, so a player's playlist on another site is never seen; the page
    // is not handed to the app, the button says why and what to do
    state.config.features = ["file", "sniff", "pagereader"];
    globalThis.__askedAll = undefined;
    globalThis.__allUrls = false;
    r = await click(10, 0, TOP);
    if (globalThis.__asChromium) {
      check("limited access: the page is not sent to the app", !r.out.some((m) => m.type === "page.open"),
            JSON.stringify(r.out));
      check("limited access: the button says why and what to do",
            r.res && r.res.ok === false && r.res.error === "limited-access" &&
            /only see this site/.test(r.res.message || "") && /Allow on all sites/.test(r.res.message || "") &&
            r.res.message.length <= 200, JSON.stringify(r.res));
      check("limited access: all sites are asked about",
            JSON.stringify(globalThis.__askedAll) === JSON.stringify({ origins: ["<all_urls>"] }),
            JSON.stringify(globalThis.__askedAll));
    } else {
      check("Firefox never asks and still sends the page",
            globalThis.__askedAll === undefined && r.out.some((m) => m.type === "page.open"),
            JSON.stringify({ asked: globalThis.__askedAll, out: r.out }));
    }
    globalThis.__allUrls = true;
    r = await click(11, 0, TOP);
    check("all sites held: the page goes to the app", r.out.some((m) => m.type === "page.open"),
          JSON.stringify(r.out));
    return results;
  };
})();
/* ===================== ASSERTIONS ===================== */
