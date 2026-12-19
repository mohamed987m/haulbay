/* the popup must settle on a definite app status within
 * 3 seconds for every transport outcome, and show safe diagnostics. */

/* ===================== STUBS ===================== */
(function start() {
  function makeEl(id) {
    const el = {
      id, textContent: "", className: "", style: {}, children: [],
      _html: "", listeners: {},
      appendChild(child) { this.children.push(child); return child; },
      addEventListener(type, fn) { this.listeners[type] = fn; },
      classList: { add() {}, remove() {} },
    };
    Object.defineProperty(el, "innerHTML", {
      get() { return this._html; },
      set(v) { this._html = v; if (v === "") this.children = []; },
    });
    return el;
  }

  const elements = {
    "app-status": makeEl("app-status"),
    "streams": makeEl("streams"),
    "hint": makeEl("hint"),
    "open-app": makeEl("open-app"),
    "diagnostics": makeEl("diagnostics"),
    "diagnostics-text": makeEl("diagnostics-text"),
  };
  elements["app-status"].textContent = "checking the app...";
  elements["diagnostics-text"].textContent = "No reply from the app yet.";

  globalThis.document = {
    getElementById: (id) => elements[id],
    createElement: (tag) => makeEl(tag),
    createTextNode: (text) => ({ text }),
  };
  globalThis.window = { close: () => {} };

  const timers = [];
  const intervals = [];
  let timerId = 0;
  globalThis.setTimeout = (fn, ms) => {
    const id = ++timerId;
    timers.push({ id, fn, ms: ms || 0 });
    return id;
  };
  globalThis.clearTimeout = (id) => {
    const i = timers.findIndex((t) => t.id === id);
    if (i >= 0) timers.splice(i, 1);
  };
  globalThis.setInterval = (fn, ms) => {
    intervals.push({ fn, ms });
    return ++timerId;
  };
  globalThis.__runTimers = (budget) => {
    for (const t of timers.filter((t) => t.ms <= budget)) {
      timers.splice(timers.indexOf(t), 1);
      t.fn();
    }
  };
  globalThis.__runInterval = () => {
    for (const it of intervals) it.fn();
  };

  const ticks = async (n) => { for (let i = 0; i < n; i++) await null; };
  const results = [];
  const check = (name, cond, detail) =>
    results.push({ name, ok: !!cond, detail: detail ? String(detail) : "" });

  globalThis.__mode = "offline";
  globalThis.__diag = {
    status: "dormant",
    port: "disconnected",
    last_pong_age: null,
    reconnect_attempt: 0,
    reconnect_delay: 1,
    last_ping_error: "",
    version: "0.2.0",
  };
  globalThis.__calls = 0;

  globalThis.browser = {
    tabs: { query: async () => [{ id: 7, url: globalThis.__tabUrl || "" }] },
    // Chromium lets the user withhold a site
    permissions: {
      contains: async (p) => {
        if (p.origins[0] === "<all_urls>") { globalThis.__askedAll = p; return globalThis.__allUrls !== false; }
        globalThis.__asked = p;
        return globalThis.__access !== false;
      },
      request: async (p) => { globalThis.__requested = p; return globalThis.__grant === true; },
    },
    runtime: {
      getManifest: () => ({ manifest_version: globalThis.__mv || 2 }),
      sendMessage: async (msg) => {
        globalThis.__calls += 1;
        (globalThis.__sent = globalThis.__sent || []).push(msg);
        if (msg && msg.type === "sg:downloadFile") return globalThis.__fileAnswer || { ok: true };
        if (msg && msg.type === "sg:openStream" && globalThis.__openAnswer) return globalThis.__openAnswer;
        if (globalThis.__mode === "throw") throw new Error("port disconnected");
        if (globalThis.__mode === "hang") return new Promise(() => {});
        return {
          ok: true,
          appOnline: globalThis.__mode === "online",
          checking: false,
          streams: globalThis.__streams || [],
          diagnostics: globalThis.__diag,
          media: globalThis.__media,
          files: globalThis.__files || [],
          candidates: globalThis.__candidates || 0,
          canFiles: globalThis.__canFiles !== false,
        };
      },
    },
  };

  const status = () => elements["app-status"].textContent;
  const diag = () => elements["diagnostics-text"].textContent;

  globalThis.__results = null;
  globalThis.__run = async () => {
    await ticks(20);   // the initial refresh() from popup.js (streams and site access asked together)
    check("offline reply is definite", status() === "Haulbay app not connected", status());
    check("offline diagnostics are shown",
          diag().indexOf("port: disconnected") >= 0 &&
          diag().indexOf("state: dormant") >= 0 &&
          diag().indexOf("extension: 0.2.0") >= 0, diag());

    globalThis.__mode = "online";
    await globalThis.refresh();
    check("online reply is definite", status() === "Haulbay connected", status());

    globalThis.__mode = "throw";
    await globalThis.refresh();
    check("thrown sendMessage is not 'checking'",
          status() === "Haulbay app not connected", status());
    check("thrown sendMessage explains itself",
          diag().indexOf("error") >= 0, diag());

    globalThis.__mode = "hang";
    const hung = globalThis.refresh();
    globalThis.__runTimers(2800);
    await ticks(10);
    await hung;
    check("silent host settles before 3s", status() === "Haulbay app not connected",
          status());
    check("silent host diagnostics say timeout",
          diag().indexOf("timeout") >= 0, diag());

    globalThis.__mode = "offline";
    globalThis.__calls = 0;
    for (let i = 0; i < 15; i++) {
      globalThis.__runInterval();
      await ticks(20);
      check(`poll ${i} is definite while closed`,
            status() === "Haulbay app not connected", status());
    }
    check("popup polls every second", globalThis.__calls >= 15,
          String(globalThis.__calls));

    globalThis.__mode = "online";
    globalThis.__runInterval();
    await ticks(20);
    check("next poll shows the app after it starts",
          status() === "Haulbay connected", status());

    check("diagnostics contain no URL or token",
          !/https?:\/\/|token|cookie/i.test(diag()), diag());

    // ---- 0.4.0: sizes, the plain-file message, the media counts
    check("sizes are marked as estimates", approxSize(13.4 * 1024 * 1024) === "~13.4 MiB" &&
          approxSize(105 * 1024 * 1024) === "~105 MiB" && approxSize(850 * 1024) === "~850 KiB",
          approxSize(13.4 * 1024 * 1024));
    const shown = (size) => {
      globalThis.__streams = [{ streamId: "s", playlistUrl: "https://cdn.example.invalid/v.m3u8",
                                pageTitle: "Page", at: Date.now(), size }];
      return globalThis.refresh().then(() => {
        const info = elements.streams.children[0].children[0];
        return info.children.find((c) => c.className === "size") || null;
      });
    };
    // how many addresses a row stands for (no address)
    globalThis.__streams = [{ streamId: "s", playlistUrl: "https://cdn.example.invalid/v.m3u8",
                              pageTitle: "Page", at: Date.now(), seen: 3, different: 3 }];
    await globalThis.refresh();
    const sub = elements.streams.children[0].children[0].children
      .find((c) => c.className === "sub");
    check("17B: a row says how many addresses it saw", sub &&
          /3 addresses seen, 3 different/.test(sub.textContent), sub && sub.textContent);
    let el = await shown({ state: "pending" });
    check("'...' while the app measures", el && el.textContent === "...", el && el.textContent);
    el = await shown({ state: "done", total: 21 * 1024 * 1024, quality: 2 });
    check("the answer with '~' and its hover", el && el.textContent === "~21 MiB" &&
          /sampled parts/.test(el.title), el && `${el.textContent} | ${el.title}`);
    el = await shown({ state: "done", total: 21 * 1024 * 1024, quality: 1 });
    check("a rough answer says so on hover", el && /bit rate the stream advertises/.test(el.title),
          el && el.title);
    // the answer names the quality it measured; within 2 % has no "~"
    el = await shown({ state: "done", total: 21 * 1024 * 1024, quality: 3, label: "1080p60" });
    check("a measured answer has no '~' and names its quality",
          el && el.textContent === "21 MiB (1080p60)" && /Within 2 %/.test(el.title),
          el && `${el.textContent} | ${el.title}`);
    el = await shown({ state: "done", total: 21 * 1024 * 1024, quality: 2, label: "720p" });
    check("a sampled answer keeps '~' and its quality", el && el.textContent === "~21 MiB (720p)",
          el && el.textContent);
    el = await shown({ state: "none" });
    check("no answer: no size at all, never a guess", el === null);

    globalThis.__streams = [];
    globalThis.__media = { hls: 0, media: 2, segments: 0, plainFile: true,
                           recent: [{ host: "files.example.invalid", type: "video/mp4", status: 206 }] };
    await globalThis.refresh();
    const empty = elements.streams.children[0].textContent;
    check("a plain file without a usable size is said plainly", empty ===
          "This page plays a plain video file, but too little of it was seen to offer it. " +
          "Play the video, then open this again.", empty);

    // a file the tab received is offered as "Download file"
    globalThis.__files = [{ fileId: "f1", name: "movie.mp4", total: 5 * 1024 * 1024, mime: "video/mp4" }];
    await globalThis.refresh();
    const row = elements.streams.children[0];
    const fbtn = row && row.children.find((c) => c.id === "button");
    check("a file row with its name, size and Download file",
          row && /movie\.mp4/.test(row.children[0].textContent || JSON.stringify(row.children[0])) &&
          fbtn && fbtn.textContent === "Download file", row && JSON.stringify(row.children.map((c) => c.textContent)));
    globalThis.__sent = [];
    if (fbtn) await fbtn.listeners.click();
    check("Download file asks the background for that file",
          globalThis.__sent.some((m) => m.type === "sg:downloadFile" && m.fileId === "f1" && m.tabId === 7),
          JSON.stringify(globalThis.__sent));
    globalThis.__canFiles = false;
    await globalThis.refresh();
    const older = elements.streams.children[0];
    const obtn = older && older.children.find((c) => c.id === "button");
    check("an older app: the file row says update and has no button",
          !obtn && JSON.stringify(older.children.map((c) => c.textContent)).indexOf(
            "Update Haulbay to download this file") >= 0,
          older && JSON.stringify(older.children.map((c) => c.textContent)));
    // a pieced file's size is what was seen so far
    globalThis.__files = [{ fileId: "p1", name: "Page", total: 80 * 1024 * 1024, mime: "",
                            pieced: true, atLeast: true }];
    await globalThis.refresh();
    const prow = elements.streams.children[0];
    check("a pieced file's row says at least its size",
          prow && /Page - at least 80/.test(prow.children[0].textContent || JSON.stringify(prow.children[0])),
          prow && JSON.stringify(prow.children[0]));
    globalThis.__files = [];
    globalThis.__canFiles = true;

    // nothing seen, but maybe a hidden playlist
    const savedMedia = globalThis.__media;
    globalThis.__media = { hls: 0, media: 0, segments: 0, plainFile: false, recent: [] };
    globalThis.__candidates = 2;
    await globalThis.refresh();
    const look = elements.streams.children.flatMap((c) => c.children || [c])
      .find((c) => c.id === "button");
    check("a tab with candidates offers to look at its requests",
          look && look.textContent === "Find the video in this page's requests",
          JSON.stringify(elements.streams.children.map((c) => c.textContent)));
    globalThis.__sent = [];
    if (look) await look.listeners.click();
    check("the button asks for a download of the tab",
          globalThis.__sent.some((m) => m.type === "sg:openStream" && m.tabId === 7 && !m.streamId),
          JSON.stringify(globalThis.__sent));
    globalThis.__candidates = 0;
    globalThis.__media = savedMedia;
    await globalThis.refresh();
    check("the diagnostics count the media requests",
          /other media requests not reported: 2/.test(diag()) &&
          /files\.example\.invalid - video\/mp4 - 206/.test(diag()), diag());
    check("the diagnostics say no pieced file", /Pieced files: 0\./.test(diag()), diag());
    globalThis.__media = Object.assign({}, savedMedia, { pieces: [
      { where: "path", pieces: 12, size: 4194304, statuses: [200], kinds: ["generic"],
        attachment: true, fromZero: false, lastSeen: true, restSame: true, rangeHeader: false,
        upTo: 50331647, diffParts: 0 }] });
    await globalThis.refresh();
    check("the diagnostics give a pieced file's shape", diag().indexOf(
      "Pieced files: 1 (12 pieces of 4194304 bytes, the range in the path; status 200; " +
      "type generic; attachment yes; a piece from 0 no; a shorter last piece yes; " +
      "the rest of the address the same yes; Range header no; up to byte 50331647; " +
      "differs from the newest in 0 path parts).") >= 0, diag());
    globalThis.__media = savedMedia;
    globalThis.__media = { hls: 1, media: 2, segments: 9, plainFile: false, recent: [] };
    await globalThis.refresh();
    check("with a stream there is no plain-file message",
          elements.streams.children[0].textContent.indexOf("plain video file") < 0);

    // the help text survives the next poll (it was wiped within 1 s)
    globalThis.__mode = "offline";
    await globalThis.refresh();
    // no install link (no address exists), the
    // words say how to start Haulbay
    const hintText = elements.hint.textContent +
      elements.hint.children.map((c) => c.text || c.textContent || "").join("");
    check("44: the offline hint has no link",
          !elements.hint.children.some((c) => c.href !== undefined), JSON.stringify(elements.hint.children));
    check("44: the offline hint says how to start Haulbay",
          /Start Haulbay from your applications menu/.test(hintText), hintText);
    elements["open-app"].listeners.click();
    globalThis.__runInterval();
    await ticks(20);
    const last = elements.hint.children[elements.hint.children.length - 1];
    check("the help text survives the next poll",
          last && /stay in the tray/.test(last.text || ""), JSON.stringify(last));
    globalThis.__runTimers(8000);

    // the app's own refusal ("no window") is shown and kept
    globalThis.__mode = "online";
    globalThis.__streams = [{ streamId: "s", playlistUrl: "https://cdn.example.invalid/v.m3u8",
                              pageTitle: "Page", at: Date.now() }];
    await globalThis.refresh();
    const dl = elements.streams.children[0].children.find((c) => c.id === "button");
    globalThis.__openAnswer = { ok: false, error: "no-window",
                                message: "Open the Haulbay window to choose what to download." };
    if (dl) await dl.listeners.click();
    globalThis.__runInterval();
    await ticks(20);
    check("the app's own answer is shown and kept",
          elements.hint.textContent === "Open the Haulbay window to choose what to download.",
          elements.hint.textContent);
    check("the button is usable again", dl && !dl.disabled && dl.textContent === "Download",
          dl && dl.textContent);
    globalThis.__openAnswer = null;
    globalThis.__runTimers(8000);

    // a withheld site is named, with the next step
    globalThis.__streams = [];
    globalThis.__tabUrl = "https://page.example.invalid/watch?v=1";
    globalThis.__access = false;
    await globalThis.refresh();
    check("C4: a Manifest V2 add-on (Firefox) never asks", globalThis.__asked === undefined &&
          globalThis.__askedAll === undefined &&
          elements.hint.textContent === "Click a stream below to choose what to download.",
          JSON.stringify(globalThis.__asked) + " " + elements.hint.textContent);
    globalThis.__mv = 3;
    await globalThis.refresh();
    check("C4: a withheld site says so", /no access to this site/.test(elements.hint.textContent) &&
          /site access/.test(elements.hint.textContent), elements.hint.textContent);
    check("C4: access is asked for the site only", JSON.stringify(globalThis.__asked) ===
          JSON.stringify({ origins: ["https://page.example.invalid/*"] }), JSON.stringify(globalThis.__asked));
    // Windows test 5, finding 5: what was caught before access was withdrawn
    // is not offered while the site is withheld (the page has no button either)
    globalThis.__streams = [{ streamId: "s", playlistUrl: "https://cdn.example.invalid/v.m3u8",
                              pageTitle: "Page", at: Date.now() }];
    globalThis.__files = [{ fileId: "f1", name: "movie.mp4", total: 5 * 1024 * 1024, mime: "video/mp4" }];
    await globalThis.refresh();
    check("finding 5: a withheld site offers nothing to download", elements.streams.children.length === 0,
          JSON.stringify(elements.streams.children.map((c) => c.textContent)));
    check("finding 5: it says why earlier finds are not offered",
          /no access to this site/.test(elements.hint.textContent) &&
          /found here before are not offered/.test(elements.hint.textContent), elements.hint.textContent);
    globalThis.__streams = [];
    globalThis.__files = [];
    globalThis.__candidates = 2;
    await globalThis.refresh();
    check("finding 5: possible requests alone are not offered either",
          elements.streams.children.length === 0 && /found here before/.test(elements.hint.textContent),
          elements.hint.textContent);
    globalThis.__candidates = 0;
    globalThis.__mode = "offline";
    await globalThis.refresh();
    check("finding 5: an app that is not running is said first",
          !/no access to this site/.test(elements.hint.textContent), elements.hint.textContent);
    globalThis.__mode = "online";
    globalThis.__streams = [{ streamId: "s", playlistUrl: "https://cdn.example.invalid/v.m3u8",
                              pageTitle: "Page", at: Date.now() }];
    globalThis.__files = [{ fileId: "f1", name: "movie.mp4", total: 5 * 1024 * 1024, mime: "video/mp4" }];
    globalThis.__access = true;
    await globalThis.refresh();
    check("finding 5: allowed again, the same finds are offered",
          elements.streams.children.length === 2, JSON.stringify(elements.streams.children.map((c) => c.textContent)));
    globalThis.__streams = [];
    globalThis.__files = [];
    await globalThis.refresh();
    check("C4: a granted site keeps the usual hint",
          elements.hint.textContent === "Click a stream below to choose what to download.",
          elements.hint.textContent);

    // a Windows test: the site is allowed, but not all sites ("On
    // click"): the popup says why and offers to ask Chrome for all sites
    globalThis.__allUrls = false;
    await globalThis.refresh();
    const allowAll = () => elements.streams.children.flatMap((c) => c.children || [c])
      .find((c) => c.id === "button" && c.textContent === "Allow on all sites");
    check("plan C: limited access is named in the hint",
          /only see this site/.test(elements.hint.textContent), elements.hint.textContent);
    const ab = allowAll();
    check("plan C: an Allow on all sites button", !!ab,
          JSON.stringify(elements.streams.children.map((c) => c.textContent)));
    globalThis.__grant = true;
    if (ab) ab.listeners.click();
    await ticks(10);
    check("plan C: the click asks Chrome for all sites",
          JSON.stringify(globalThis.__requested) === JSON.stringify({ origins: ["<all_urls>"] }),
          JSON.stringify(globalThis.__requested));
    check("plan C: then it says to reload the page", /reload the page/i.test(elements.hint.textContent),
          elements.hint.textContent);
    globalThis.__runTimers(8000);
    // review: a refresh already running when Allow is clicked never
    // overwrites what the click said
    await globalThis.refresh();
    const ab2 = allowAll();
    const realSend = globalThis.browser.runtime.sendMessage;
    let answer = null;
    globalThis.browser.runtime.sendMessage = (m) => (m && m.type === "sg:getStreams"
      ? new Promise((done) => { answer = () => realSend(m).then(done); }) : realSend(m));
    const pending = globalThis.refresh();
    await ticks(5);
    if (ab2) ab2.listeners.click();
    await ticks(5);
    if (answer) answer();
    await pending;
    await ticks(5);
    globalThis.browser.runtime.sendMessage = realSend;
    check("plan C review: the refresh was running", answer !== null && ab2 !== undefined, String(answer));
    check("plan C review: a running refresh keeps the click's words",
          /^(After you allow it|Allowed\.)/.test(elements.hint.textContent), elements.hint.textContent);
    globalThis.__runTimers(8000);
    globalThis.__allUrls = true;
    await globalThis.refresh();
    check("plan C: all sites held, no Allow button and the usual hint",
          !allowAll() && elements.hint.textContent === "Click a stream below to choose what to download.",
          elements.hint.textContent);
    globalThis.__tabUrl = "";
    globalThis.__mv = 2;

    // no answer to the one-time notice yet -> the notice and Allow
    globalThis.__sent = [];
    const savedSendMsg = globalThis.browser.runtime.sendMessage;
    globalThis.browser.runtime.sendMessage = async (msg) => {
      globalThis.__sent.push(msg);
      if (msg && msg.type === "sg:consent") return { ok: true };
      return { ok: true, consentNeeded: true, active: false, appOnline: false };
    };
    await globalThis.refresh();
    const allow = elements.streams.children.find((c) => c.textContent === "Allow");
    const words = elements.streams.children.map((c) => c.textContent).join(" ");
    check("D5: the popup shows the notice and Allow", status() === "Haulbay is waiting for your permission" &&
          /request headers and cookies only to the Haulbay app on this computer/.test(words) && !!allow,
          status() + " | " + words);
    await globalThis.refresh();
    check("D5 review: the next poll keeps the same Allow button",
          elements.streams.children.indexOf(allow) >= 0, elements.streams.children.length);
    if (allow) allow.listeners.click();
    await ticks(10);
    check("D5: Allow sends the answer", globalThis.__sent.some((m) => m && m.type === "sg:consent"),
          JSON.stringify(globalThis.__sent));
    globalThis.browser.runtime.sendMessage = savedSendMsg;

    // a 0.8.0 test: no connection set up for this add-on is not "start Haulbay"
    globalThis.__mode = "offline";
    await ticks(20);          // the Allow click's own refresh ends first
    const reasons = {
      "Specified native messaging host not found.": true,
      "No such native application haulbay": true,
      "Access to the specified native messaging host is forbidden.": true,
      "This extension does not have permission to use native application haulbay": true,
      "native host closed": false,
    };
    for (const [reason, notSetUp] of Object.entries(reasons)) {
      globalThis.__diag = Object.assign({}, globalThis.__diag, { reason });
      await globalThis.refresh();
      const said = elements.hint.textContent;
      check(`not set up vs not running: ${reason}`, notSetUp
            ? /not set up for this browser/.test(said) && /reinstall Haulbay/.test(said) && !/Start Haulbay/.test(said)
            : /Start Haulbay/.test(said), said);
    }
    globalThis.__diag = Object.assign({}, globalThis.__diag, { reason: "" });
    return results;
  };
})();
/* ===================== ASSERTIONS ===================== */
/* (evaluated after popup.js; see tests/test_extension_background.py) */
