/* The Chrome family under quickjs, against the whole background bundle with a
 * Chromium-shaped browser (Manifest V3 service worker):
 *   - header capture asks for extraHeaders (Chromium hides Cookie, Referer,
 *     Origin and Authorization without it); Firefox's list is unchanged
 *   - the form-download note listens without "blocking" (refused there)
 *   - requests carry no documentUrl or frameAncestors: a candidate's page is
 *     the tab's address that onUpdated keeps
 *   - cookies: the default store, no storeId, no firstPartyDomain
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
      connectNative() { globalThis.__connects = (globalThis.__connects || 0) + 1;
                        const p = makePort(); globalThis.__port = p; return p; },
      lastError: null,
      onMessage: { addListener: (fn) => { globalThis.__onMessage = fn; }, removeListener: () => {} },
      getManifest: () => ({ version: "0.8.0", manifest_version: 3,
                            permissions: ["webRequest", "nativeMessaging", "tabs", "contextMenus",
                                          "downloads", "cookies"] }),
      sendMessage: () => Promise.resolve({}),
      getURL: (p) => "chrome-extension://addon-id/" + (p || ""),
      onInstalled: { addListener: (fn) => { globalThis.__onInstalled = fn; } },
    },
    // where the answer to the one-time notice is kept
    storage: { local: {
      data: { consent: true },
      get(key) { return Promise.resolve(key in this.data ? { [key]: this.data[key] } : {}); },
      set(v) { Object.assign(this.data, v); globalThis.__stored = v; return Promise.resolve(); },
    } },
    webRequest: {
      // Chromium names the options; Firefox has no such object
      OnBeforeSendHeadersOptions: { REQUEST_HEADERS: "requestHeaders", EXTRA_HEADERS: "extraHeaders" },
      onBeforeSendHeaders: { addListener: (fn, filter, extra) => {
        globalThis.__h_send = fn; globalThis.__sendExtra = extra; } },
      onBeforeRequest: { addListener: (fn, filter, extra) => { globalThis.__noteExtra = extra; } },
      onHeadersReceived: { addListener: (fn) => { globalThis.__h_recv = fn; } },
      onCompleted: { addListener: () => {} },
      onErrorOccurred: { addListener: () => {} },
    },
    tabs: {
      get: (id) => Promise.resolve(TABS[id] || { id, url: "", title: "" }),
      query: () => Promise.resolve(Object.values(TABS)),
      sendMessage: () => Promise.resolve({ ok: true }),
      create: (o) => { (globalThis.__created = globalThis.__created || []).push(o); return Promise.resolve({}); },
      onRemoved: { addListener: () => {} },
      onUpdated: { addListener: (fn) => { globalThis.__onUpdated = fn; } },
    },
    // as Chrome does: the items outlive a stopped worker, a second create of
    // the same id reports lastError, and an unread one is logged as an error
    contextMenus: {
      create: (item, done) => {
        if (!globalThis.__menus.some((m) => m.id === item.id)) {
          globalThis.__menus.push(item);
          if (done) done();
          return item.id;
        }
        globalThis.__lastError = { message: "Cannot create item with duplicate id " + item.id };
        globalThis.__lastErrorRead = false;
        if (done) done();
        if (!globalThis.__lastErrorRead) (globalThis.__unchecked = globalThis.__unchecked || []).push(item.id);
        globalThis.__lastError = null;
        return item.id;
      },
      onClicked: { addListener: (fn) => {
        globalThis.__menuClick = fn; globalThis.__menuListeners = (globalThis.__menuListeners || 0) + 1; } },
    },
    downloads: { onCreated: { addListener: () => {} }, pause: () => Promise.resolve(),
                 resume: () => Promise.resolve(), search: () => Promise.resolve([]) },
    cookies: { getAll: (q) => { globalThis.__cookieQuery = q; return Promise.resolve([{ name: "a", value: "1" }]); } },
    // worker.js sets browserAction from action; quickjs runs main.js's list, not worker.js
    action: {
      setBadgeText: () => ({ catch: () => {} }),
      setBadgeBackgroundColor: () => ({ catch: () => {} }),
    },
    notifications: { create: () => {} },
  };
  globalThis.browser.browserAction = globalThis.browser.action;
  Object.defineProperty(globalThis.browser.runtime, "lastError", {
    get() { globalThis.__lastErrorRead = true; return globalThis.__lastError || null; } });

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
    check("D5: an add-on already allowed connects at start", globalThis.__connects === 1 && state.active === true,
          globalThis.__connects + " " + state.active);
    check("header capture asks for extraHeaders",
          JSON.stringify(globalThis.__sendExtra) === JSON.stringify(["requestHeaders", "extraHeaders"]),
          JSON.stringify(globalThis.__sendExtra));
    check("the form-download note listens without blocking",
          Array.isArray(globalThis.__noteExtra) && globalThis.__noteExtra.indexOf("blocking") < 0,
          JSON.stringify(globalThis.__noteExtra));

    const page = "https://page.example.invalid/watch?v=1";
    globalThis.__onUpdated(7, { url: page + "#t=3" });
    const xhr = (url, extra) => response(url, { "Content-Type": "text/plain" },
                                         Object.assign({ type: "xmlhttprequest", method: "GET",
                                                         initiator: "https://page.example.invalid" }, extra || {}));
    await globalThis.__h_recv(xhr("https://media.example.invalid/p/top/"));
    await globalThis.__h_recv(xhr("https://media.example.invalid/p/frame/", { frameId: 3, parentFrameId: 0 }));
    await flush();
    const kept = candidatesForTab(7);
    check("a candidate without documentUrl belongs to the tab's page",
          kept.length === 2 && kept.every((c) => c.tabUrlAtCapture === page),
          JSON.stringify(kept.map((c) => c.tabUrlAtCapture)));

    const cookie = await cookieHeader({ id: 1, url: "https://files.example.invalid/a.bin" });
    const q = globalThis.__cookieQuery || {};
    check("cookies come from the default store", cookie === "a=1" && !("storeId" in q) &&
          !("firstPartyDomain" in q), JSON.stringify(q));

    // a woken worker runs the scripts again while the menu item is still there
    const listenersBefore = globalThis.__menuListeners;
    registerFileMenu();
    check("a second menu create leaves no unchecked lastError",
          !(globalThis.__unchecked || []).length, JSON.stringify(globalThis.__unchecked));
    check("the woken worker still listens for menu clicks",
          globalThis.__menuListeners === listenersBefore + 1 && globalThis.__menus.length === 1,
          globalThis.__menuListeners + " " + JSON.stringify(globalThis.__menus));
    return results;
  };
})();
/* ===================== ASSERTIONS ===================== */
/* (evaluated after the background scripts load; see tests/test_extension_background.py) */
