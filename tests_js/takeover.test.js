/* Extension 0.6.0 under quickjs, against
 * the whole background bundle, with a fake Firefox downloads/cookies API:
 *   - accept: the item is paused, `download.offer` carries the cookies of
 *     the item's own cookie store; nothing resumes; `download.taken` later
 *     cancels and erases Firefox's copy
 *   - refuse, app down, deadline passed: Firefox keeps (resumes) its copy
 *   - blob:, data:, a POST, a private window, another extension's download,
 *     Haulbay's own download, an older app without "takeover": never paused
 *   - first-party isolation: the cookie question is asked again with the
 *     first-party domain
 *   - the one-time link: the app's `download.release` resumes Firefox's copy;
 *     a copy that cannot resume is downloaded again in Firefox
 */

/* ===================== STUBS ===================== */
(function start() {
  const TABS = { 7: { id: 7, url: "https://page.example.invalid/files", title: "Page" } };
  globalThis.__features = ["file", "takeover"];
  globalThis.__offerReply = "ok";      // "ok" | "no" | "none"

  const makePort = function () {
    const listeners = [];
    return {
      _out: [],
      _emit(msg) { listeners.slice().forEach((fn) => fn(msg)); },
      onMessage: { addListener: (fn) => listeners.push(fn), removeListener: () => {} },
      onDisconnect: { addListener: () => {} },
      postMessage(msg) {
        this._out.push(msg);
        let reply;
        if (msg.type === "hello") {
          reply = { v: 2, type: "welcome", re: msg.id,
                    config: { detect_streams: true, features: globalThis.__features } };
        } else if (msg.type === "download.offer") {
          if (globalThis.__offerReply === "none") return;
          if (globalThis.__offerReply === "late") {      // after the 2 s deadline
            reply = { v: 2, type: "ack", ok: true, re: msg.id };
            setTimeout(() => listeners.slice().forEach((fn) => fn(reply)), 3000);
            return;
          }
          reply = { v: 2, type: "ack", ok: globalThis.__offerReply === "ok", re: msg.id };
        } else {
          reply = { v: 2, type: "ack", ok: true, re: msg.id };
        }
        setTimeout(() => listeners.slice().forEach((fn) => fn(reply)));
      },
    };
  };

  globalThis.__calls = [];
  globalThis.__cookieQueries = [];
  globalThis.__fpi = false;
  globalThis.__cannotResume = new Set();
  let nextDownload = 500;
  const call = (name, arg) => globalThis.__calls.push([name, arg]);
  globalThis.browser = {
    runtime: {
      id: "{97935a21-4dc9-4e83-9e7f-26c071b52467}",
      connectNative() { const p = makePort(); globalThis.__port = p; return p; },
      lastError: null,
      onMessage: { addListener: (fn) => { globalThis.__onMessage = fn; }, removeListener: () => {} },
      getManifest: () => ({ version: "0.6.0",   // Firefox's list holds webRequestBlocking
                            permissions: ["webRequest", "webRequestBlocking", "downloads"] }),
      sendMessage: () => Promise.resolve({}),
    },
    webRequest: {
      onBeforeSendHeaders: { addListener: (fn) => { globalThis.__h_send = fn; } },
      onBeforeRequest: { addListener: (fn, filter, extra) => {
        globalThis.__h_before = fn; globalThis.__h_before_extra = extra || []; } },
      onHeadersReceived: { addListener: (fn) => { globalThis.__h_recv = fn; } },
      onCompleted: { addListener: () => {} },
      onErrorOccurred: { addListener: () => {} },
    },
    downloads: {
      onCreated: { addListener: (fn) => { globalThis.__onCreated = fn; } },
      pause: (id) => { call("pause", id); return Promise.resolve(); },
      resume: (id) => {
        call("resume", id);
        return globalThis.__cannotResume.has(id) ? Promise.reject(new Error("cannot resume"))
          : Promise.resolve();
      },
      cancel: (id) => { call("cancel", id); return Promise.resolve(); },
      erase: (q) => { call("erase", q.id); return Promise.resolve([q.id]); },
      download: (o) => {
        // as Firefox: the new item is listed (onCreated) before the id returns
        call("download", o.url);
        const id = ++nextDownload;
        globalThis.__onCreated({ id, url: o.url, state: "in_progress", incognito: false,
                                 byExtensionId: globalThis.browser.runtime.id });
        return Promise.resolve(id);
      },
      search: (q) => Promise.resolve([Object.assign(
        { id: q.id, url: globalThis.__urls[q.id] || "", state: "interrupted", paused: true },
        globalThis.__searchExtra[q.id] || {})]),
    },
    cookies: {
      getAll: (q) => {
        globalThis.__cookieQueries.push(q);
        if (globalThis.__fpi && !("firstPartyDomain" in q)) {
          return Promise.reject(new Error("First-Party Isolation is enabled, but the required " +
                                          "'firstPartyDomain' attribute was not set."));
        }
        return Promise.resolve([{ name: "session", value: "invented" + (q.storeId || "") }]);
      },
    },
    tabs: {
      get: (id) => Promise.resolve(TABS[id] || { id, url: "", title: "" }),
      query: () => Promise.resolve(Object.values(TABS)),
      sendMessage: () => Promise.resolve({ ok: true }),
      onRemoved: { addListener: () => {} },
      onUpdated: { addListener: () => {} },
    },
    contextMenus: { create: () => {}, onClicked: { addListener: () => {} } },
    browserAction: {
      setBadgeText: () => ({ catch: () => {} }),
      setBadgeBackgroundColor: () => ({ catch: () => {} }),
    },
    notifications: { create: () => {} },
  };
  globalThis.__urls = {};
  globalThis.__searchExtra = {};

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
  const step = async (ms) => { globalThis.__runTimers(ms); await ticks(30); };
  const results = [];
  const check = (name, cond, detail) =>
    results.push({ name, ok: !!cond, detail: detail ? String(detail) : "" });

  let ids = 100;
  const item = (extra) => {
    const it = Object.assign({ id: ++ids, url: "https://files.example.invalid/a/tool.zip",
                               state: "in_progress", incognito: false, filename: "/x/tool.zip",
                               mime: "application/zip", totalBytes: 3000000,
                               referrer: TABS[7].url, cookieStoreId: "firefox-default" },
                             extra || {});
    globalThis.__urls[it.id] = it.url;
    return it;
  };
  const callsFor = (id) => globalThis.__calls.filter((c) => c[1] === id).map((c) => c[0]);
  const created = async (it) => {
    const done = globalThis.__onCreated(it);
    await ticks(30);
    await step(300);        // 0.6.1: the settle wait before the offer
    await step(1);          // the app's reply (timer 0)
    await done;
    await ticks(10);
  };

  globalThis.__results = null;
  globalThis.__run = async () => {
    for (let i = 0; i < 4; i++) await step(1000000);
    check("the link is active", state.active === true, state.dormantReason);
    check("the app lists takeover", appHasFeature("takeover"), JSON.stringify(state.config));
    const port = globalThis.__port;

    // ---- accept, with the item's own cookie store
    const a = item({ cookieStoreId: "firefox-container-2" });
    const before = port._out.length;
    await created(a);
    const offer = port._out.slice(before).find((m) => m.type === "download.offer");
    check("accept: paused at once", callsFor(a.id)[0] === "pause", JSON.stringify(callsFor(a.id)));
    check("accept: the offer carries url, name, size and the page",
          offer && offer.url === a.url && offer.suggestedName === "tool.zip" &&
          offer.totalBytes === 3000000 && offer.referrer === TABS[7].url, JSON.stringify(offer));
    check("accept: cookies of the item's cookie store",
          globalThis.__cookieQueries.some((q) => q.storeId === "firefox-container-2") &&
          offer && offer.capture.headers.Cookie === "session=inventedfirefox-container-2",
          JSON.stringify(globalThis.__cookieQueries));
    check("accept: Firefox's copy is not resumed", callsFor(a.id).indexOf("resume") < 0,
          JSON.stringify(callsFor(a.id)));
    port._emit({ v: 2, type: "download.taken", offer_id: offer.offer_id });
    await ticks(30);
    check("taken: Firefox's copy is cancelled, then erased",
          callsFor(a.id).join() === "pause,cancel,erase", JSON.stringify(callsFor(a.id)));

    // ---- refuse
    globalThis.__offerReply = "no";
    const r = item();
    await created(r);
    check("refused: Firefox resumes its copy", callsFor(r.id).join() === "pause,resume",
          JSON.stringify(callsFor(r.id)));

    // ---- deadline passed (the app never answers)
    globalThis.__offerReply = "none";
    const d = item();
    const pending = globalThis.__onCreated(d);
    await ticks(30);
    await step(1);
    await step(300);
    check("deadline: still waiting before 2 s", callsFor(d.id).join() === "pause",
          JSON.stringify(callsFor(d.id)));
    await step(2000);
    await pending;
    await ticks(10);
    check("deadline: Firefox resumes its copy", callsFor(d.id).join() === "pause,resume",
          JSON.stringify(callsFor(d.id)));
    globalThis.__offerReply = "ok";

    // ---- left to Firefox, never paused
    globalThis.__h_send({ requestId: "p1", tabId: 7, url: "https://files.example.invalid/post/out",
                          method: "POST", type: "main_frame", requestHeaders: [] });
    const skipped = [
      ["blob:", item({ url: "blob:https://page.example.invalid/1234" })],
      ["data:", item({ url: "data:application/octet-stream;base64,AAAA" })],
      ["POST", item({ url: "https://files.example.invalid/post/out" })],
      ["private window", item({ incognito: true })],
      ["another extension", item({ byExtensionId: "other@example.invalid" })],
      ["Haulbay's own", item({ byExtensionId: browser.runtime.id })],
      ["not running", item({ state: "complete" })],
    ];
    for (const [why, it] of skipped) {
      const n = port._out.length;
      await created(it);
      check(`${why}: left to Firefox`, callsFor(it.id).length === 0 &&
            !port._out.slice(n).some((m) => m.type === "download.offer"),
            JSON.stringify(callsFor(it.id)));
    }

    // ---- 0.6.1: a BLOCKING listener notes the method before the request
    // goes out, so a POST is known before Firefox can list its download
    // Firefox's alone (the Chromium run has its own checks)
    if (!globalThis.__asChromium) check("the method is noted by a blocking listener",
          typeof globalThis.__h_before === "function" &&
          globalThis.__h_before_extra.indexOf("blocking") >= 0,
          JSON.stringify(globalThis.__h_before_extra));
    if (globalThis.__asChromium) check("C8: the Chromium run notes the method without blocking",
          globalThis.__h_before_extra.indexOf("blocking") < 0, JSON.stringify(globalThis.__h_before_extra));
    const bp = item({ url: "https://files.example.invalid/post/blocking" });
    const answerBp = globalThis.__h_before &&
      globalThis.__h_before({ requestId: "b1", url: bp.url, method: "POST", type: "main_frame" });
    check("the blocking listener answers at once and lets the request go",
          answerBp && typeof answerBp.then !== "function" && !answerBp.cancel,
          JSON.stringify(answerBp));
    await created(bp);
    check("a POST seen by the blocking listener is never paused", callsFor(bp.id).length === 0,
          JSON.stringify(callsFor(bp.id)));

    // ---- 0.6.1: a POST noted only after Firefox listed its download (the
    // webRequest event and onCreated are not ordered): never offered
    const lp = item({ url: "https://files.example.invalid/post/late" });
    const nlp = port._out.length;
    const plp = globalThis.__onCreated(lp);
    await ticks(3);
    globalThis.__h_send({ requestId: "p2", tabId: 7, url: lp.url, method: "POST",
                          type: "main_frame", requestHeaders: [] });
    await step(300);
    await step(1);
    await plp;
    await ticks(10);
    check("a POST noted after the download was listed: never offered, Firefox resumes",
          !port._out.slice(nlp).some((m) => m.type === "download.offer") &&
          callsFor(lp.id).join() === "pause,resume", JSON.stringify(callsFor(lp.id)));

    // ---- review 0.6.1: such a POST that cannot resume is never fetched again
    // (a GET of a POST-only address would be a second, wrong request)
    const lq = item({ url: "https://files.example.invalid/post/stuck" });
    globalThis.__cannotResume.add(lq.id);
    const plq = globalThis.__onCreated(lq);
    await ticks(3);
    globalThis.__h_send({ requestId: "p3", tabId: 7, url: lq.url, method: "POST",
                          type: "main_frame", requestHeaders: [] });
    await step(300);
    await step(1);
    await plq;
    await ticks(20);
    check("a late POST that cannot resume is left paused, never downloaded again",
          !globalThis.__calls.some((c) => c[0] === "download" && c[1] === lq.url),
          JSON.stringify(globalThis.__calls.slice(-3)));

    // ---- 0.6.1: the size Firefox learns after it listed the download
    const z = item({ totalBytes: -1 });
    globalThis.__searchExtra[z.id] = { totalBytes: 16777216 };
    const nz = port._out.length;
    await created(z);
    const zOffer = port._out.slice(nz).find((m) => m.type === "download.offer");
    check("the offer carries the size Firefox knows after the pause",
          zOffer && zOffer.totalBytes === 16777216, JSON.stringify(zOffer && zOffer.totalBytes));

    // ---- first-party isolation
    globalThis.__fpi = true;
    globalThis.__cookieQueries = [];
    const f = item({ url: "https://dl.files.example.invalid/b/x.iso" });
    const nf = port._out.length;
    await created(f);
    const fOffer = port._out.slice(nf).find((m) => m.type === "download.offer");
    check("first-party isolation: asked again with the first-party domain",
          globalThis.__cookieQueries.some((q) => q.firstPartyDomain === "example.invalid") &&
          fOffer && fOffer.capture.headers.Cookie, JSON.stringify(globalThis.__cookieQueries));
    globalThis.__fpi = false;

    // ---- the one-time link: the app's own request was refused
    const o = item();
    const no = port._out.length;
    await created(o);
    const oOffer = port._out.slice(no).find((m) => m.type === "download.offer");
    port._emit({ v: 2, type: "download.release", offer_id: oOffer.offer_id });
    await ticks(40);
    check("released: Firefox resumes its own copy", callsFor(o.id).join() === "pause,resume",
          JSON.stringify(callsFor(o.id)));
    const u = item();
    globalThis.__cannotResume.add(u.id);
    globalThis.__offerReply = "no";
    await created(u);
    await ticks(20);
    check("a copy that cannot resume is downloaded again in Firefox",
          globalThis.__calls.some((c) => c[0] === "download" && c[1] === u.url),
          JSON.stringify(globalThis.__calls.slice(-3)));
    globalThis.__offerReply = "ok";
    port._emit({ v: 2, type: "download.taken", offer_id: "unknown-offer" });
    await ticks(10);
    check("an unknown offer id changes nothing", !globalThis.__calls.some((c) => c[1] === undefined));

    // ---- the app's answer overtakes its ack
    globalThis.__offerReply = "none";
    const fast = item();
    const nfast = port._out.length;
    const pf = globalThis.__onCreated(fast);
    await ticks(30);
    await step(300);
    const fastOffer = port._out.slice(nfast).find((m) => m.type === "download.offer");
    port._emit({ v: 2, type: "download.taken", offer_id: fastOffer && fastOffer.offer_id });
    await ticks(30);
    await step(2000);
    await pf;
    await ticks(10);
    check("an answer before the ack is kept: taken, never resumed",
          callsFor(fast.id).join() === "pause,cancel,erase", JSON.stringify(callsFor(fast.id)));

    // ---- the ack comes after the deadline, then the user says yes
    globalThis.__offerReply = "late";
    const slow = item();
    const nslow = port._out.length;
    const ps = globalThis.__onCreated(slow);
    await ticks(30);
    await step(300);
    await step(2000);
    await ps;
    await ticks(10);
    check("late ack: Firefox resumed at the deadline", callsFor(slow.id).join() === "pause,resume",
          JSON.stringify(callsFor(slow.id)));
    await step(3000);
    const slowOffer = port._out.slice(nslow).find((m) => m.type === "download.offer");
    port._emit({ v: 2, type: "download.taken", offer_id: slowOffer.offer_id });
    await ticks(30);
    check("late ack then taken: Firefox's running copy is cancelled (no second copy kept)",
          callsFor(slow.id).join() === "pause,resume,cancel,erase", JSON.stringify(callsFor(slow.id)));
    globalThis.__offerReply = "ok";

    // ---- a download the user cancelled is never fetched again
    const gone = item();
    globalThis.__cannotResume.add(gone.id);
    globalThis.__searchExtra[gone.id] = { paused: false, error: "USER_CANCELED" };
    globalThis.__offerReply = "no";
    const before2 = globalThis.__calls.length;
    await created(gone);
    await ticks(20);
    check("a download the user cancelled is not downloaded again",
          !globalThis.__calls.slice(before2).some((c) => c[0] === "download"),
          JSON.stringify(globalThis.__calls.slice(before2)));
    globalThis.__offerReply = "ok";

    // ---- the link drops while the user still decides: Firefox resumes it
    const w = item();
    const nw = port._out.length;
    await created(w);
    check("waiting: offered and still paused",
          port._out.slice(nw).some((m) => m.type === "download.offer") &&
          callsFor(w.id).join() === "pause", JSON.stringify(callsFor(w.id)));
    dropLink("test", "app-not-running");
    await ticks(40);
    check("the link dropped: Firefox resumes the waiting download",
          callsFor(w.id).join() === "pause,resume", JSON.stringify(callsFor(w.id)));
    for (let i = 0; i < 4; i++) await step(1000000);     // reconnect

    // ---- an older app (no "takeover"), and the app not running
    state.config = { detect_streams: true, features: ["file"] };
    const old = item();
    await created(old);
    check("an older app: never paused, never offered", callsFor(old.id).length === 0,
          JSON.stringify(callsFor(old.id)));
    state.config = { detect_streams: true, features: ["file", "takeover"] };
    state.active = false;
    const down = item();
    await created(down);
    check("the app is not running: never paused", callsFor(down.id).length === 0,
          JSON.stringify(callsFor(down.id)));
    return results;
  };
})();
/* ===================== ASSERTIONS ===================== */
/* (evaluated after the background scripts load; see tests/test_extension_background.py) */
