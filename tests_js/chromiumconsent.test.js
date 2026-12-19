/* The Chrome family's one-time notice under quickjs, against the whole background bundle with a
 * Chromium-shaped browser and NO answer stored yet:
 *   - nothing connects and nothing is caught until the user allows it
 *   - the notice opens once, on install (never on an update)
 *   - the popup is told; a content script cannot answer for the user
 *   - Allow from the add-on's own page is kept and connects the app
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
      id: "addon-id",
      getURL: (p) => "chrome-extension://addon-id/" + (p || ""),
      onInstalled: { addListener: (fn) => { globalThis.__onInstalled = fn; } },
    },
    // where the answer to the one-time notice is kept
    storage: { local: {
      data: {},
      get(key) { return Promise.resolve(key in this.data ? { [key]: this.data[key] } : {}); },
      set(v) {
        if (globalThis.__storeFails) return Promise.reject(new Error("full"));
        Object.assign(this.data, v); globalThis.__stored = v; return Promise.resolve(); },
    } },
    webRequest: {
      // Chromium names the options; Firefox has no such object
      OnBeforeSendHeadersOptions: { REQUEST_HEADERS: "requestHeaders", EXTRA_HEADERS: "extraHeaders" },
      onBeforeSendHeaders: { addListener: (fn, filter, extra) => {
        globalThis.__h_send = fn; globalThis.__sendExtra = extra; } },
      onBeforeRequest: { addListener: (fn, filter, extra) => {
        globalThis.__noteExtra = extra; globalThis.__h_before = fn; } },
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
    contextMenus: {
      create: (item) => { globalThis.__menus.push(item); },
      onClicked: { addListener: (fn) => { globalThis.__menuClick = fn; } },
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
    check("D5: no answer yet -> the app is not connected", !globalThis.__connects && state.active === false,
          globalThis.__connects + " " + state.active);
    globalThis.__onUpdated(7, { url: "https://page.example.invalid/watch?v=1" });
    await globalThis.__h_recv(response("https://media.example.invalid/v.m3u8",
                                       { "Content-Type": "application/vnd.apple.mpegurl" }, { type: "xmlhttprequest" }));
    await flush();
    check("D5: no answer yet -> a playlist is ignored", state.streams.size === 0 && candidatesForTab(7).length === 0,
          state.streams.size);

    if (globalThis.__onInstalled) globalThis.__onInstalled({ reason: "update" });
    await flush();
    check("D5: an update opens no notice", !globalThis.__created, JSON.stringify(globalThis.__created));
    if (globalThis.__onInstalled) globalThis.__onInstalled({ reason: "install" });
    await flush();
    check("D5: the install opens the notice once", (globalThis.__created || []).length === 1 &&
          globalThis.__created[0].url === "chrome-extension://addon-id/consent/consent.html",
          JSON.stringify(globalThis.__created));

    const ui = await globalThis.__onMessage({ type: "sg:getStreams", tabId: 7, tabUrl: "" },
                                            { url: "chrome-extension://addon-id/popup/popup.html" });
    check("D5: the popup is told it waits for the answer", ui && ui.consentNeeded === true, JSON.stringify(ui));

    const page = await globalThis.__onMessage({ type: "sg:consent" },
                                              { tab: { id: 7 }, frameId: 0, url: "https://page.example.invalid/watch?v=1" });
    await flush();
    check("D5: a web page cannot answer for the user", page && page.ok === false && !globalThis.__stored &&
          !globalThis.__connects, JSON.stringify({ page, stored: globalThis.__stored }));
    const sly = await globalThis.__onMessage({ type: "sg:consent" },
      { tab: { id: 7 }, frameId: 0, id: "addon-id", url: "https://x.example.invalid/?chrome-extension://addon-id/" });
    check("D5: a page address that only mentions the add-on is refused", sly && sly.ok === false &&
          !globalThis.__stored, JSON.stringify(sly));
    globalThis.__h_before && globalThis.__h_before({ method: "POST", url: "https://page.example.invalid/form?x=1",
                                                     type: "main_frame", tabId: 7 });
    check("D5 review: no form request is noted before Allow", state.nonGet.size === 0, state.nonGet.size);
    globalThis.__storeFails = true;
    const lost = await globalThis.__onMessage({ type: "sg:consent" },
      { tab: { id: 9 }, frameId: 0, id: "addon-id", url: "chrome-extension://addon-id/consent/consent.html" });
    await flush();
    check("D5 review: an answer that cannot be kept says so and connects nothing",
          lost && lost.ok === false && !globalThis.__connects && consentNeeded(), JSON.stringify(lost));
    globalThis.__storeFails = false;

    const yes = await globalThis.__onMessage({ type: "sg:consent" },
                                             { tab: { id: 9 }, frameId: 0, id: "addon-id", url: "chrome-extension://addon-id/consent/consent.html" });
    await flush();
    check("D5: Allow on the notice is kept and connects the app", yes && yes.ok === true &&
          globalThis.__stored && globalThis.__stored.consent === true && globalThis.__connects === 1 &&
          state.active === true, JSON.stringify({ yes, stored: globalThis.__stored, n: globalThis.__connects }));
    const after = await globalThis.__onMessage({ type: "sg:getStreams", tabId: 7, tabUrl: "" },
                                               { url: "chrome-extension://addon-id/popup/popup.html" });
    check("D5: afterwards the popup is not asked again", after && !after.consentNeeded, JSON.stringify(after));
    if (globalThis.__onInstalled) globalThis.__onInstalled({ reason: "install" });
    await flush();
    check("D5: once allowed, no notice opens", (globalThis.__created || []).length === 1, JSON.stringify(globalThis.__created));
    return results;
  };
})();
/* ===================== ASSERTIONS ===================== */
/* (evaluated after the background scripts load; see tests/test_extension_background.py) */
