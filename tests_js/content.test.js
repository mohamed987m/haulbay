/* Item 8 tests for extension/content.js.
 *
 * A minimal DOM/window/browser stub is installed before the script loads
 * (split on the marker), then the assertions drive the timers.
 *
 * Assertion: after the video goes away and the overlay button is removed,
 * the per-button interval must be cleared - it must not keep ticking in
 * the page forever (one leaked interval per video over a session).
 */

/* ===================== STUBS ===================== */
(function start() {
  const registry = new Map();

  function makeEl(tag) {
    const el = {
      tagName: tag,
      style: {},
      cssText: "",
      textContent: "",
      title: "",
      children: [],
      listeners: {},
      _id: "",
      _connected: true,
      type: "",
    };
    Object.defineProperty(el, "id", {
      get() { return el._id; },
      set(v) {
        if (el._id) registry.delete(el._id);
        el._id = v;
        if (v) registry.set(v, el);
      },
    });
    el.appendChild = (c) => { el.children.push(c); return c; };
    el.addEventListener = (t, fn) => {
      (el.listeners[t] = el.listeners[t] || []).push(fn);
    };
    el.removeEventListener = (t, fn) => {
      const list = el.listeners[t] || [];
      const i = list.indexOf(fn);
      if (i >= 0) list.splice(i, 1);
    };
    el.remove = () => {
      el._connected = false;
      registry.delete(el._id);
      if (el.parent && el.parent.removeChild) el.parent.removeChild(el);
    };
    el.getBoundingClientRect = () =>
      ({ left: 0, top: 0, width: 100, height: 50 });
    el.attachShadow = () => {
      const shadow = makeEl("shadow");
      el.shadowRoot = shadow;
      return shadow;
    };
    Object.defineProperty(el, "isConnected", {
      get() { return el._connected; },
    });
    return el;
  }

  const documentElement = makeEl("html");
  registry.set("__doc__", documentElement);

  const video = makeEl("video");
  video.readyState = 1;
  video.duration = 100;
  video.videoWidth = 320;
  video.videoHeight = 240;
  video.currentTime = 5;

  globalThis.document = {
    documentElement,
    title: "Page title",
    querySelectorAll: (sel) => (sel === "video" ? [video] : []),
    createElement: (tag) => makeEl(tag),
    createTextNode: (t) => { const n = makeEl("text"); n.textContent = t; return n; },
    getElementById: (id) => registry.get(id) || null,
  };

  const windowListeners = { scroll: [], resize: [] };
  globalThis.window = {
    __sgInjected: undefined,
    addEventListener: (t, fn) => {
      (windowListeners[t] = windowListeners[t] || []).push(fn);
    },
    removeEventListener: (t, fn) => {
      const list = windowListeners[t] || [];
      const i = list.indexOf(fn);
      if (i >= 0) list.splice(i, 1);
    },
  };
  globalThis.location = { href: "https://page.test/watch/42" };
  globalThis.browser = {
    runtime: {
      id: "addon-id",
      sendMessage: () => Promise.resolve({ ok: true, active: true }),
      onMessage: { addListener: (fn) => { globalThis.__onMessage = fn; } },
      lastError: null,
    },
  };

  // Timer model: timers carry their delay; __runTimers(budget) advances a
  // virtual clock, running each timer floor(budget / delay) times in order.
  const timers = [];
  let timerId = 0;
  globalThis.setInterval = (fn, ms) => {
    const t = { id: ++timerId, fn, ms: ms || 0 };
    timers.push(t);
    return t.id;
  };
  globalThis.clearInterval = (id) => {
    const i = timers.findIndex((t) => t.id === id);
    if (i >= 0) timers.splice(i, 1);
  };
  globalThis.setTimeout = (fn, ms) => {
    const t = { id: ++timerId, fn, ms: ms || 0, once: true };
    timers.push(t);
    return t.id;
  };
  globalThis.clearTimeout = globalThis.clearInterval;
  globalThis.__liveTimers = () => timers.length;
  globalThis.__timerMs = () => timers.map((t) => t.ms);
  globalThis.__runTimersExact = (ms, times) => {
    // run only timers scheduled with exactly this delay
    for (const t of timers.filter((t) => t.ms === ms)) {
      const n = times == null ? 1 : times;
      for (let i = 0; i < n; i++) {
        t.fn();
        if (t.once) {
          timers.splice(timers.indexOf(t), 1);
          break;
        }
      }
    }
  };
  globalThis.__runTimers = (budgetMs) => {
    for (const t of timers.slice()) {
      const n = Math.max(0, Math.floor(budgetMs / Math.max(1, t.ms)));
      for (let i = 0; i < n; i++) {
        t.fn();
        if (t.once) {
          timers.splice(timers.indexOf(t), 1);
          break;
        }
      }
    }
  };
  globalThis.__video = video;

  globalThis.__results = null;
  globalThis.__run = async () => {
    const results = [];
    const check = (name, cond, detail) =>
      results.push({ name, ok: !!cond, detail: detail ? String(detail) : "" });

    // the startup poll creates the overlay within its first ticks
    await null; await null;
    globalThis.__runTimers(600);   // 500 ms startup poll
    check("overlay button injected", !!document.getElementById("haulbay-wrap"));
    const timersAfterInject = globalThis.__liveTimers();
    check("button interval scheduled", timersAfterInject === 2,
          "live timers: " + timersAfterInject);

    // the video leaves the page: button must go and its interval must stop
    globalThis.__video._connected = false;
    globalThis.__runTimersExact(1500);   // the per-button interval
    check("overlay button removed with the video",
          !document.getElementById("haulbay-wrap"));
    const timersAfterRemoval = globalThis.__liveTimers();
    check("no per-button interval left running",
          timersAfterRemoval === 1,
          `live timers after removal: ${timersAfterRemoval} (expected only the watcher)`);
    // a video whose button went away sends no change (its
    // load time is old: it would keep stale links for up to 60 s)
    const goneChanges = [];
    const sendBefore = globalThis.browser.runtime.sendMessage;
    globalThis.browser.runtime.sendMessage = (m) => {
      if (m.type === "sg:video-changed") goneChanges.push(m);
      return Promise.resolve({ ok: true, active: true });
    };
    (globalThis.__video.listeners.loadstart || []).forEach((fn) => fn({}));
    globalThis.__video.duration = 777;
    (globalThis.__video.listeners.loadedmetadata || []).forEach((fn) => fn({}));
    globalThis.browser.runtime.sendMessage = sendBefore;
    check("17B: a detached video sends no video change", goneChanges.length === 0,
          JSON.stringify(goneChanges));

    // further ticks must not resurrect the button for a vanished video
    globalThis.__runTimersExact(1500, 5);
    check("no button resurrected for a removed video",
          !document.getElementById("haulbay-wrap"));
    check("timer count stable afterwards",
          globalThis.__liveTimers() === timersAfterRemoval,
          "live timers: " + globalThis.__liveTimers());

    // ---- the button sits ABOVE the video, its right edge on
    // the video's right edge, outside the frame; no room above -> just inside
    // the frame's top-right corner (a player's own Back button covers the left)
    document.documentElement.clientWidth = 1280;
    const at = (rect, height) => {
      const w = { style: {}, offsetHeight: height };
      place(w, { getBoundingClientRect: () => rect });
      return w.style;
    };
    let st = at({ left: 260, top: 200, right: 900, width: 640, height: 360 }, 26);
    check("B1: above the video, right edge on the video's right edge",
          st.right === "380px" && st.top === "170px" && st.left === "auto",
          JSON.stringify(st));
    // no room above -> below, outside the frame;
    // neither -> the last resort, inside the frame's top-right corner
    document.documentElement.clientHeight = 800;
    st = at({ left: 260, top: 0, right: 900, width: 640, height: 360 }, 26);
    check("40: no room above -> just below the video, outside the frame",
          st.right === "380px" && st.top === "364px" && st.left === "auto", JSON.stringify(st));
    st = at({ left: 260, top: 0, right: 900, width: 640, height: 780 }, 26);
    check("40: no room above or below -> inside the frame's top-right corner",
          st.right === "388px" && st.top === "8px" && st.left === "auto", JSON.stringify(st));
    st = at({ left: -40, top: 300, right: 1400, width: 1440, height: 600 }, 26);
    check("B1: a video wider than the window keeps the button inside it",
          st.right === "8px" && st.top === "270px", JSON.stringify(st));

    // ---- an embedded player (a page with
    // many players, each embedded from another site). Inside its own frame
    // the video fills the window, so that frame draws nothing and hands the
    // rect to the frame around it, which draws the button outside the player.
    const sends = [];
    let reply = () => Promise.resolve({ drawn: true });
    const savedSend = globalThis.browser.runtime.sendMessage;
    globalThis.browser.runtime.sendMessage = (m) => {
      sends.push(m);
      if (m.type === "sg:frame-video") return reply(m);
      return Promise.resolve({ ok: true, active: true });
    };
    const PARENT = {};
    globalThis.window.parent = PARENT;                      // this frame is embedded
    document.documentElement.clientHeight = 360;            // the player fills its frame
    globalThis.browser.runtime.getFrameId = (w) => (w === PARENT ? 0 : -1);
    let fw = { style: {}, offsetHeight: 26 };
    place(fw, { getBoundingClientRect: () => ({ left: 0, top: 0, right: 640, width: 640, height: 360 }) });
    await null; await null; await null;
    const rel = sends.filter((m) => m.type === "sg:frame-video");
    check("40: a filled player frame hands its rect to the frame around it",
          rel.length === 1 && rel[0].parentFrameId === 0 && rel[0].rect.width === 640 &&
          fw.style.display === "none", JSON.stringify({ rel, st: fw.style }));
    const realNow0 = Date.now;
    Date.now = () => realNow0() + 600;          // a timeupdate later, the same rect
    place(fw, { getBoundingClientRect: () => ({ left: 0, top: 0, right: 640, width: 640, height: 360 }) });
    Date.now = realNow0;
    await null; await null;
    check("40 review: the same rect is not sent again within 1.4 s",
          sends.filter((m) => m.type === "sg:frame-video").length === 1, JSON.stringify(sends));
    fw = { style: {}, offsetHeight: 26 };
    reply = () => Promise.resolve({ drawn: false });
    place(fw, { getBoundingClientRect: () => ({ left: 0, top: 0, right: 640, width: 640, height: 360 }) });
    await null; await null; await null;
    check("40: nobody around draws it -> the frame's own corner (last resort)",
          fw.style.display === "" && fw.style.top === "8px", JSON.stringify(fw.style));
    delete globalThis.window.parent;

    // the frame around: it finds the player's iframe and draws above it
    const iframeEl = (id, top) => {
      const f = document.createElement("iframe");
      f.getBoundingClientRect = () => ({ left: 300, top, right: 940, width: 640, height: 360 });
      f.clientLeft = 0; f.clientTop = 0; f.__frameId = id;
      return f;
    };
    const frames = [iframeEl(5, 200), iframeEl(6, 700)];
    const savedQuery = document.querySelectorAll;
    document.querySelectorAll = (sel) => (sel.indexOf("iframe") >= 0 ? frames : savedQuery(sel));
    globalThis.browser.runtime.getFrameId = (el) => (el && el.__frameId != null ? el.__frameId : -1);
    document.documentElement.clientHeight = 1200;
    // with getFrameId the frame's size and address are never used
    let fx = await globalThis.__onMessage({ type: "sg:child-video", frameId: 77, origin: 77,
                                            view: { width: 640, height: 360 }, frameUrl: "",
                                            rect: { left: 0, top: 0, width: 640, height: 360 } });
    check("C5: Firefox finds the frame by id only", fx && fx.drawn === false, JSON.stringify(fx));
    let got = await globalThis.__onMessage({ type: "sg:child-video", frameId: 5, origin: 5,
                                             rect: { left: 0, top: 0, width: 640, height: 360 } });
    const w5 = document.getElementById("haulbay-wrap-f5");
    check("40: the frame around draws the button above the player's frame",
          got && got.drawn === true && w5 && w5.style.top === "168px" && w5.style.right === "340px",
          JSON.stringify({ got, st: w5 && w5.style }));
    got = await globalThis.__onMessage({ type: "sg:child-video", frameId: 6, origin: 6,
                                         rect: { left: 0, top: 0, width: 640, height: 360 } });
    check("40 review: a relayed button never takes the frame's own button id",
          w5.children[0].id !== "haulbay-btn", w5.children[0].id);
    check("40: two player frames, two buttons",
          got && got.drawn && !!document.getElementById("haulbay-wrap-f6") &&
          !!document.getElementById("haulbay-wrap-f5"), JSON.stringify(got));
    got = await globalThis.__onMessage({ type: "sg:child-video", frameId: 99, origin: 99,
                                         rect: { left: 0, top: 0, width: 640, height: 360 } });
    check("40: an unknown frame is not drawn", got && got.drawn === false, JSON.stringify(got));

    // a click goes to the player's own frame; its answer is shown here
    sends.length = 0;
    globalThis.browser.runtime.sendMessage = (m) => {
      sends.push(m);
      if (m.type === "sg:frame-click") return Promise.resolve({ ok: false, error: "no-streams" });
      return Promise.resolve({ ok: true, active: true });
    };
    const b5 = w5.children[0];
    b5.listeners.click[0]({ isTrusted: false, preventDefault() {}, stopPropagation() {} });
    await null; await null;
    check("40 review: a click made by a page script is ignored",
          !sends.some((m) => m.type === "sg:frame-click"), JSON.stringify(sends));
    b5.listeners.click[0]({ preventDefault() {}, stopPropagation() {} });
    await null; await null; await null; await null;
    const clickMsg = sends.find((m) => m.type === "sg:frame-click");
    const shown = document.getElementById("haulbay-msg-host");
    const shownText = shown && shown.shadowRoot.children[0].children[0].textContent;
    check("40: a click goes to the player's frame and its answer is shown",
          clickMsg && clickMsg.frameId === 5 && /No video stream detected yet/.test(shownText || "") &&
          b5.textContent === "Download", JSON.stringify({ clickMsg, shownText, label: b5.textContent }));
    if (shown) shown.remove();

    // a nested frame: no room here either -> passed further up, kept the id
    globalThis.window.parent = PARENT;
    const getId = globalThis.browser.runtime.getFrameId;
    globalThis.browser.runtime.getFrameId = (el) => (el === PARENT ? 2 : getId(el));
    document.documentElement.clientHeight = 360;
    document.documentElement.clientWidth = 640;
    frames[0].getBoundingClientRect = () => ({ left: 0, top: 0, right: 640, width: 640, height: 360 });
    sends.length = 0;
    globalThis.browser.runtime.sendMessage = (m) => {
      sends.push(m);
      return Promise.resolve(m.type === "sg:frame-video" ? { drawn: true } : { ok: true, active: true });
    };
    got = await globalThis.__onMessage({ type: "sg:child-video", frameId: 5, origin: 9,
                                         rect: { left: 0, top: 0, width: 640, height: 360 } });
    const up = sends.find((m) => m.type === "sg:frame-video");
    check("40: a middle frame with no room passes it up with the player's id",
          got && got.drawn === true && up && up.origin === 9 && up.parentFrameId === 2 &&
          !document.getElementById("haulbay-wrap-f9"), JSON.stringify({ got, up }));
    delete globalThis.window.parent;

    // a player that stops sending goes after 4 s
    const realNow = Date.now;
    Date.now = () => realNow() + 5000;
    placeRelayed();                         // what each watcher tick runs
    Date.now = realNow;
    check("40: a player frame that stopped sending loses its button",
          !document.getElementById("haulbay-wrap-f5") && !document.getElementById("haulbay-wrap-f6"));
    document.querySelectorAll = savedQuery;
    document.documentElement.clientWidth = 1280;
    document.documentElement.clientHeight = 800;

    // ---- a browser without getFrameId (Chromium). The
    // player frame still hands its rect up (the background finds the parent
    // through webNavigation); the frame around matches its iframe by size,
    // then by address; still unsure -> nothing drawn (the player's corner)
    const savedGetId = globalThis.browser.runtime.getFrameId;
    delete globalThis.browser.runtime.getFrameId;
    const c5 = [];
    globalThis.browser.runtime.sendMessage = (m) => {
      c5.push(m);
      return Promise.resolve(m.type === "sg:frame-video" ? { drawn: true } : { ok: true, active: true });
    };
    globalThis.window.parent = {};
    document.documentElement.clientWidth = 640;
    document.documentElement.clientHeight = 360;
    const cw = { style: {}, offsetHeight: 26 };
    place(cw, { getBoundingClientRect: () => ({ left: 0, top: 0, right: 640, width: 640, height: 360 }) });
    await null; await null; await null;
    const c5up = c5.find((m) => m.type === "sg:frame-video");
    check("C5: without getFrameId a filled player frame still hands its rect up",
          c5up && c5up.parentFrameId === null && c5up.view && c5up.view.width === 640 &&
          c5up.view.height === 360 && cw.style.display === "none", JSON.stringify({ c5up, st: cw.style }));
    // a middle frame with no room passes it on the same way, with its own size
    const PL = "https://player.example.invalid/embed/1";
    const cf = (w, h, src, top) => {
      const f = document.createElement("iframe");
      f.getBoundingClientRect = () => ({ left: 0, top, right: w, width: w, height: h });
      Object.assign(f, { clientLeft: 0, clientTop: 0, clientWidth: w, clientHeight: h, src });
      return f;
    };
    let cframes = [cf(640, 360, PL, 0)];
    const savedQ = document.querySelectorAll;
    document.querySelectorAll = (sel) => (sel.indexOf("iframe") >= 0 ? cframes : savedQ(sel));
    const VIEW = { width: 640, height: 360 };
    const RECT0 = { left: 0, top: 0, width: 640, height: 360 };
    c5.length = 0;
    let cg = await globalThis.__onMessage({ type: "sg:child-video", frameId: 10, origin: 10,
                                            frameUrl: PL, view: VIEW, rect: RECT0 });
    const mid = c5.find((m) => m.type === "sg:frame-video");
    check("C5: a middle frame passes it on for the background to place",
          cg && cg.drawn === true && mid && mid.parentFrameId === null && mid.origin === 10 &&
          mid.view && mid.view.width === 640, JSON.stringify({ cg, mid }));
    delete globalThis.window.parent;
    // the top frame: room above the player
    document.documentElement.clientWidth = 1280;
    document.documentElement.clientHeight = 1200;
    const cfx = (w, h, src, top) => {
      const f = cf(w, h, src, top);
      f.getBoundingClientRect = () => ({ left: 300, top, right: 300 + w, width: w, height: h });
      return f;
    };
    cframes = [cfx(640, 360, PL, 200), cfx(300, 250, "https://ads.example.invalid/x", 700)];
    cg = await globalThis.__onMessage({ type: "sg:child-video", frameId: 11, origin: 11,
                                        frameUrl: PL + "#t=1", view: VIEW, rect: RECT0 });
    const w11 = document.getElementById("haulbay-wrap-f11");
    check("C5: the frame around picks the only iframe of the player's size",
          cg && cg.drawn === true && w11 && w11.style.top === "168px" && w11.style.right === "340px",
          JSON.stringify({ cg, st: w11 && w11.style }));
    cframes = [cfx(640, 360, "https://other.example.invalid/e", 200), cfx(640, 360, PL, 700)];
    cg = await globalThis.__onMessage({ type: "sg:child-video", frameId: 12, origin: 12,
                                        frameUrl: PL, view: VIEW, rect: RECT0 });
    const w12 = document.getElementById("haulbay-wrap-f12");
    check("C5: two of that size -> the one at the player's address",
          cg && cg.drawn === true && w12 && w12.style.top === "668px", JSON.stringify({ cg, st: w12 && w12.style }));
    cframes = [cfx(640, 360, "https://a.example.invalid/1", 200), cfx(640, 360, "https://b.example.invalid/2", 700)];
    cg = await globalThis.__onMessage({ type: "sg:child-video", frameId: 13, origin: 13,
                                        frameUrl: PL, view: VIEW, rect: RECT0 });
    check("C5: still unsure -> nothing drawn here", cg && cg.drawn === false &&
          !document.getElementById("haulbay-wrap-f13"), JSON.stringify(cg));
    const realNowC5 = Date.now;
    Date.now = () => realNowC5() + 5000;
    placeRelayed();
    Date.now = realNowC5;
    document.querySelectorAll = savedQ;
    globalThis.browser.runtime.getFrameId = savedGetId;
    document.documentElement.clientWidth = 1280;
    document.documentElement.clientHeight = 800;
    globalThis.browser.runtime.sendMessage = savedSend;

    // ---- every non-ok result shows the overlay message ----
    const outcomes = [
      { ok: false, error: "app-not-running", expect: "not running" },
      { ok: false, error: "timeout", expect: "not running" },
      { ok: false, error: "no-streams", expect: "No video stream detected yet" },
      { ok: false, error: "weird-error", expect: "weird-error" },
      // the file route's answers in plain words (SC-006)
      { ok: false, error: "update-app", expect: "Update the Haulbay app" },
      { ok: false, error: "file-refused", expect: "did not take this video file" },
    ];
    for (const o of outcomes) {
      globalThis.browser.runtime.sendMessage = () => Promise.resolve(o);
      await askDownload(globalThis.__video);
      await null; await null;
      const host = document.getElementById("haulbay-msg-host");
      check("overlay message for " + o.error, !!host, "no host");
      if (host && host.shadowRoot) {
        let text = "";
        const walk = (n) => {
          text += (n.textContent || "") + " ";
          for (const c of (n.children || [])) walk(c);
        };
        walk(host.shadowRoot);
        check("overlay text for " + o.error, text.indexOf(o.expect) >= 0, text);
        // a hand test: white on white on a dark page; the box sets its own text
        const css = ((host.shadowRoot.children || [])[0] || { style: {} }).style.cssText || "";
        check("the message box resets the page's styles and has its own text colour (" +
              o.error + ")", /^all:initial;/.test(css) && /(^|;)color:#/.test(css), css);
        // no message carries a link (no install
        // address exists); only "not running" says how to start Haulbay
        const links = [];
        const find = (n) => {
          if (n.tagName === "a" || n.href !== undefined) links.push(n);
          for (const c of (n.children || [])) find(c);
        };
        find(host.shadowRoot);
        check("44: no link in the message for " + o.error, links.length === 0,
              links.map((l) => l.textContent).join(", "));
        const startWords = text.indexOf("Start Haulbay from your applications menu") >= 0;
        check("44: only 'not running' says how to start Haulbay (" + o.error + ")",
              startWords === (o.expect === "not running"), text);
      }
      if (host) host.remove();
    }

    // ---- the waiting hint is in-page and removable ----
    check("content listens for app hints", typeof globalThis.__onMessage === "function");
    globalThis.__onMessage({
      type: "sg:redetect-hint",
      text: "Waiting for a fresh link - press play",
    });
    const hint = document.getElementById("haulbay-redetect-host");
    let hintText = "";
    if (hint && hint.shadowRoot) {
      const walk = (n) => {
        hintText += (n.textContent || "") + " ";
        for (const c of (n.children || [])) walk(c);
      };
      walk(hint.shadowRoot);
    }
    check("redetect hint is visible in the page",
          !!hint && hintText.indexOf("fresh link") >= 0, hintText);
    const hintCss = hint && hint.shadowRoot && hint.shadowRoot.children[0]
      ? hint.shadowRoot.children[0].style.cssText || "" : "";
    check("the hint box resets the page's styles and has its own text colour",
          /^all:initial;/.test(hintCss) && /(^|;)color:#/.test(hintCss), hintCss);
    globalThis.__onMessage({ type: "sg:redetect-hint-clear" });
    check("redetect hint can be cleared",
          !document.getElementById("haulbay-redetect-host"));

    // ---- dormant extension shows no control ----
    globalThis.__video._connected = true;
    globalThis.browser.runtime.sendMessage = () => Promise.resolve({ ok: true, active: true });
    globalThis.__runTimersExact(500);
    await null; await null;
    globalThis.__runTimersExact(500);
    check("active extension re-injects the overlay",
          !!document.getElementById("haulbay-wrap"));
    // a click relayed from the frame around runs here, with
    // this frame's live video
    let asked = null;
    const keepSend = globalThis.browser.runtime.sendMessage;
    globalThis.browser.runtime.sendMessage = (m) => {
      if (m.type === "sg:playerDownload") { asked = m; return Promise.resolve({ ok: true }); }
      return Promise.resolve({ ok: true, active: true });
    };
    const relayedAnswer = await globalThis.__onMessage({ type: "sg:do-download" });
    globalThis.browser.runtime.sendMessage = keepSend;
    check("40: a relayed click downloads this frame's own video",
          relayedAnswer && relayedAnswer.ok === true && asked && asked.position === 5,
          JSON.stringify({ relayedAnswer, asked }));
    // the change message says when the new video began
    // loading (before the player fetched its master)
    const changes = [];
    globalThis.browser.runtime.sendMessage = (m) => {
      if (m.type === "sg:video-changed") changes.push(m);
      return Promise.resolve({ ok: true, active: true });
    };
    const realNow5 = Date.now;
    const t0 = realNow5();
    Date.now = () => t0;
    (globalThis.__video.listeners.loadstart || []).forEach((fn) => fn({}));
    Date.now = () => t0 + 3000;
    globalThis.__video.duration = 1431;
    (globalThis.__video.listeners.loadedmetadata || []).forEach((fn) => fn({}));
    const lastChange = changes[changes.length - 1];
    // a later change without a new load (a player that swaps its parts) has
    // no start time: the 2 s rule, never the old load's time
    changes.length = 0;
    Date.now = () => t0 + 20000;
    globalThis.__video.duration = 1500;
    (globalThis.__video.listeners.loadedmetadata || []).forEach((fn) => fn({}));
    Date.now = realNow5;
    globalThis.browser.runtime.sendMessage = keepSend;
    check("17B: the video change says how long ago the new video began loading",
          lastChange && lastChange.since === 3000, JSON.stringify(lastChange));
    check("17B: a load start is used once",
          changes.length > 0 && changes.every((m) => m.since === undefined), JSON.stringify(changes));

    // ---- the button never stays on "Checking...", and the
    // click carries the video's own http(s) address (an embedded file player)
    const b = document.getElementById("haulbay-btn");
    const ev = { preventDefault() {}, stopPropagation() {} };
    let sent = null;
    const answer = (res) => (m) => {
      if (m.type === "sg:playerDownload") { sent = m; return Promise.resolve(res); }
      return Promise.resolve({ ok: true, active: true });
    };
    globalThis.browser.runtime.sendMessage = answer({ ok: false, error: "no-streams" });
    b.listeners.click[0](ev);
    await null; await null; await null;
    check("button says Download again after an error", b.textContent === "Download", b.textContent);
    // a newer answer replaces the shown one, in the app's own words
    globalThis.browser.runtime.sendMessage = answer({
      ok: false, error: "no-window", message: "Open the Haulbay window to choose what to download." });
    b.listeners.click[0](ev);
    await null; await null; await null;
    const box = document.getElementById("haulbay-msg-host");
    const said = box && box.shadowRoot.children[0].children[0].textContent;
    check("a newer answer replaces the message, in the app's own words",
          said === "Open the Haulbay window to choose what to download.", said);
    const m1 = document.getElementById("haulbay-msg-host");
    if (m1) m1.remove();
    globalThis.browser.runtime.sendMessage = answer({ ok: true });
    globalThis.__video.currentSrc = "https://media.invented-c.test/v/ep1.mp4";
    b.listeners.click[0](ev);
    await null; await null; await null;
    check("a plain ok says Sent to app", b.textContent === "Sent to app", b.textContent);
    globalThis.__runTimersExact(2500);
    check("button says Download again after Sent to app", b.textContent === "Download", b.textContent);
    // a page handed to the app to read says so, not "Sent to app"
    globalThis.browser.runtime.sendMessage = answer({ ok: true, reading: true });
    b.listeners.click[0](ev);
    await null; await null; await null;
    check("a page being read says Haulbay is reading", b.textContent === "Haulbay is reading the page...",
          b.textContent);
    globalThis.__runTimersExact(2500);
    check("the click carries the video's own address",
          sent && sent.src === "https://media.invented-c.test/v/ep1.mp4", JSON.stringify(sent));
    globalThis.__video.currentSrc = "blob:https://player.invented-b.test/1";
    b.listeners.click[0](ev);
    await null; await null; await null;
    globalThis.__runTimersExact(2500);
    check("a blob: address is not sent", sent && !sent.src, JSON.stringify(sent));
    globalThis.__video.currentSrc = "";
    globalThis.browser.runtime.sendMessage = () => Promise.resolve({ ok: true, active: true });
    await null; await null;
    globalThis.browser.runtime.sendMessage = () => Promise.resolve({ ok: true, active: false });
    globalThis.__runTimersExact(500);
    globalThis.__runTimersExact(1500);
    await null; await null;
    check("dormant extension removes the overlay",
          !document.getElementById("haulbay-wrap"));
    check("dormant extension leaves no button interval",
          !globalThis.__timerMs().includes(1500),
          "timer ms: " + JSON.stringify(globalThis.__timerMs()));

    // Chrome family: the add-on copy was removed or reloaded while this tab
    // stayed open. The old script keeps running and sendMessage THROWS at
    // once ("Extension context invalidated."), so .catch() never sees it.
    globalThis.browser.runtime.sendMessage = () => Promise.resolve({ ok: true, active: true });
    globalThis.__video._connected = true;
    globalThis.__runTimersExact(500);
    await null; await null;
    globalThis.__runTimersExact(500);
    check("dead context: the button is there first", !!document.getElementById("haulbay-wrap"),
          "timer ms: " + JSON.stringify(globalThis.__timerMs()));
    // removed while a state check waits: Chrome never answers it, and the
    // runtime's id is gone; the next tick must still stop everything
    globalThis.browser.runtime.sendMessage = () => new Promise(() => {});
    globalThis.__runTimersExact(500);
    await null; await null;
    const savedId = globalThis.browser.runtime.id;
    delete globalThis.browser.runtime.id;
    globalThis.__runTimers(3000);
    check("dead context while a check waits: the timers stop",
          !globalThis.__timerMs().some((ms) => ms === 500 || ms === 1500),
          "timer ms: " + JSON.stringify(globalThis.__timerMs()));
    check("dead context while a check waits: the button is removed",
          !document.getElementById("haulbay-wrap"));
    // the throwing case: a fresh script (the same realm, so start it again)
    globalThis.browser.runtime.id = savedId;
    dead = false; uiChecking = false;
    globalThis.browser.runtime.sendMessage = () => Promise.resolve({ ok: true, active: true });
    watchTimer = setInterval(tick, 500);
    globalThis.__runTimersExact(500);
    await null; await null;
    globalThis.__runTimersExact(500);
    check("dead context: the button is back before the throwing case",
          !!document.getElementById("haulbay-wrap"));
    await null; await null; await null;        // the last state answer arrived
    globalThis.browser.runtime.sendMessage = () => { throw new Error("Extension context invalidated."); };
    let thrown = null;
    try { globalThis.__runTimers(3000); } catch (e) { thrown = e; }
    check("dead context: no error escapes the timers", thrown === null, thrown);
    check("dead context: the watcher and the button's timer stop",
          !globalThis.__timerMs().some((ms) => ms === 500 || ms === 1500),
          "timer ms: " + JSON.stringify(globalThis.__timerMs()));
    check("dead context: the button is removed", !document.getElementById("haulbay-wrap"));

    // review: a click (or any other send) in the moment before the next tick
    // stops it too, and a hint left on the page goes with it
    globalThis.browser.runtime.id = savedId;
    dead = false; uiChecking = false;
    globalThis.browser.runtime.sendMessage = () => Promise.resolve({ ok: true, active: true });
    watchTimer = setInterval(tick, 500);
    globalThis.__runTimersExact(500);
    await null; await null;
    globalThis.__runTimersExact(500);
    showRedetectHint("Link expired");
    const live = document.getElementById("haulbay-btn");
    globalThis.browser.runtime.sendMessage = () => { throw new Error("Extension context invalidated."); };
    let clickThrew = null;
    try { live.listeners.click[0]({ preventDefault() {}, stopPropagation() {} }); } catch (e) { clickThrew = e; }
    check("dead context: a click raises no error", clickThrew === null, clickThrew);
    check("dead context: a click stops everything",
          dead === true && !document.getElementById("haulbay-wrap") &&
          !document.getElementById("haulbay-redetect-host") &&
          !globalThis.__timerMs().some((ms) => ms === 500 || ms === 1500),
          JSON.stringify({ dead, timers: globalThis.__timerMs() }));
    return results;
  };
})();
/* ===================== ASSERTIONS ===================== */
