/* Extension 0.5.0 under quickjs, against the whole
 * background bundle:
 *   - files classified from response headers only: video/audio, an
 *     attachment, octet-stream with a known extension; never a playlist, a
 *     segment, a frame or a web page; the total from Content-Range (206) or
 *     Content-Length (200); under 1 MiB not offered (counted)
 *   - one entry per origin + path + total (+ ETag), at most 16 per tab
 *   - the popup list carries no capture, no query string
 *   - file.request only to an app whose welcome lists "file"; an older
 *     app: "update" and nothing is sent
 *   - the right-click entry "Download with Haulbay" on links sends the
 *     link the user picked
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
    check("the link is active", state.active === true, state.dormantReason);
    check("the app lists file", appHasFeature("file"), JSON.stringify(state.config));

    // ---- the classifier
    const kinds = [
      // the page's own answer first, as in a real load (a new
      // top-level page forgets the files caught before it)
      [response("https://page.example.invalid/", { "Content-Type": "text/html" },
                { type: "main_frame" }), false],
      [response("https://files.example.invalid/a/movie.mp4?t=1",
                { "Content-Type": "video/mp4", "Content-Length": String(5 * MIB) }), true],
      [response("https://files.example.invalid/a/clip.bin",
                { "Content-Type": "application/octet-stream", "Content-Disposition": "attachment",
                  "Content-Length": String(2 * MIB) }, { type: "xmlhttprequest" }), true],
      [response("https://files.example.invalid/a/tool.zip",
                { "Content-Type": "application/octet-stream", "Content-Length": String(3 * MIB) },
                { type: "xmlhttprequest" }), true],
      [response("https://files.example.invalid/a/noext",
                { "Content-Type": "application/octet-stream", "Content-Length": String(3 * MIB) },
                { type: "xmlhttprequest" }), false],
      [response("https://cdn.example.invalid/v/index.m3u8",
                { "Content-Type": "application/vnd.apple.mpegurl" }, { type: "xmlhttprequest" }), false],
      [response("https://cdn.example.invalid/v/seg1.ts", { "Content-Type": "video/mp2t" }), false],
      [response("https://files.example.invalid/a/movie.mp4",
                { "Content-Type": "video/mp4" }, { statusCode: 404 }), false],
    ];
    for (const [details, want] of kinds) {
      const got = !!classifyFile(details);
      check(`classify ${details.url} -> ${want}`, got === want, got);
    }
    const ranged = classifyFile(response("https://files.example.invalid/a/big.mp4",
      { "Content-Type": "video/mp4", "Content-Range": "bytes 0-99/734003200" }, { statusCode: 206 }));
    check("the total of a 206 is the Content-Range total", ranged && ranged.total === 734003200,
          ranged && ranged.total);

    // ---- noted per tab, merged, small ones hidden
    for (const [details] of kinds) await globalThis.__h_recv(details);
    await globalThis.__h_recv(response("https://files.example.invalid/a/movie.mp4?t=2",
      { "Content-Type": "video/mp4", "Content-Length": String(5 * MIB) }));
    await globalThis.__h_recv(response("https://files.example.invalid/a/thumb.mp4",
      { "Content-Type": "video/mp4", "Content-Length": "40000" }));
    await flush();
    const list = filesForTab(7);
    check("three files, the re-signed one merged", list.length === 3, JSON.stringify(list));
    check("a small file is not offered but counted", state.filesHidden >= 1, state.filesHidden);
    const text = JSON.stringify(list);
    check("the popup list has no query and no capture",
          text.indexOf("?t=") < 0 && text.indexOf("capture") < 0 && text.indexOf("headers") < 0, text);
    check("names and totals for the popup", list.some((f) => f.name === "movie.mp4" && f.total === 5 * MIB),
          text);

    // ---- the popup's Download file
    const movie = list.find((f) => f.name === "movie.mp4");
    const port = globalThis.__port;
    const before = port._out.length;
    const res = await globalThis.__onMessage({ type: "sg:downloadFile", tabId: 7, fileId: movie.fileId }, {});
    await flush();
    const sent = port._out.slice(before).find((m) => m.type === "file.request");
    check("the popup's Download file sends file.request", res && res.ok && !!sent, JSON.stringify(res));
    check("the request carries the page, the total and the capture",
          sent && sent.page === TABS[7].url && sent.totalBytes === 5 * MIB && sent.capture &&
          sent.url.indexOf("files.example.invalid/a/movie.mp4") >= 0, JSON.stringify(sent));
    // the tab's title goes along, so the app can
    // name a file whose address ends in a random token
    check("33: the request carries the tab's title", sent && sent.title === TABS[7].title,
          JSON.stringify(sent && sent.title));
    const bad = await globalThis.__onMessage({ type: "sg:downloadFile", tabId: 7, fileId: "nope" }, {});
    check("an unknown file id sends nothing", bad && bad.ok === false, JSON.stringify(bad));
    const fromPage = await globalThis.__onMessage({ type: "sg:downloadFile", tabId: 7, fileId: movie.fileId },
                                                   { tab: { id: 7 } });
    check("a content script cannot start a file download", fromPage === undefined || fromPage.ok === false,
          JSON.stringify(fromPage));

    // ---- the right-click entry
    check("one link menu entry", globalThis.__menus.length === 1 &&
          globalThis.__menus[0].contexts.join() === "link" &&
          globalThis.__menus[0].title === "Download with Haulbay", JSON.stringify(globalThis.__menus));
    const n = port._out.length;
    await globalThis.__menuClick({ menuItemId: globalThis.__menus[0].id,
                                   linkUrl: "https://files.example.invalid/dl/report.pdf" }, TABS[7]);
    await flush();
    const picked = port._out.slice(n).find((m) => m.type === "file.request");
    check("the picked link is sent with the page as referrer",
          picked && picked.url === "https://files.example.invalid/dl/report.pdf" &&
          picked.referrer === TABS[7].url, JSON.stringify(picked));
    check("33: the right-click request carries the tab's title", picked && picked.title === TABS[7].title,
          JSON.stringify(picked && picked.title));
    const m2 = port._out.length;
    await globalThis.__menuClick({ menuItemId: globalThis.__menus[0].id, linkUrl: "javascript:alert(1)" },
                                 TABS[7]);
    await flush();
    check("a non-web link is never sent", !port._out.slice(m2).some((m) => m.type === "file.request"));

    // ---- an older app (no features): nothing is sent, the popup says update
    state.config = { detect_streams: true };
    const m3 = port._out.length;
    const old = await globalThis.__onMessage({ type: "sg:downloadFile", tabId: 7, fileId: movie.fileId }, {});
    await flush();
    check("an older app gets nothing and the answer says update",
          old && old.ok === false && old.reason === "update" &&
          !port._out.slice(m3).some((m) => m.type === "file.request"), JSON.stringify(old));

    // ---- one file fetched in pieces (the byte range in the
    // address): the diagnostics shapes, never an address
    const P = 4 * MIB;
    const pieceUrl = (i, key) => `https://cdn.example.invalid/v/Ab12/range/${i * P}-${(i + 1) * P - 1}?k=${key || 1}`;
    const piece = (i, size, key, extra) => response(pieceUrl(i, key),
      { "Content-Type": "application/octet-stream", "Content-Disposition": "attachment",
        "Content-Length": String(size || P) }, Object.assign({ type: "xmlhttprequest" }, extra || {}));
    for (const i of [0, 3, 5]) await globalThis.__h_recv(piece(i));
    await globalThis.__h_recv(piece(6, 1000));                         // the short last piece
    await globalThis.__h_recv(response("https://cdn.example.invalid/q/Ab12?bytes=0-1023&k=2",
      { "Content-Type": "video/mp4", "Content-Length": "1024" }, { type: "xmlhttprequest" }));
    await globalThis.__h_recv(response("https://files.example.invalid/a/2019-2020",
      { "Content-Type": "video/mp4", "Content-Length": String(3 * MIB) }));   // a name, no piece
    await flush();
    // review: matched as written, never decoded (as the app does): "0%2D1023" is no range
    await globalThis.__h_recv(response("https://cdn.example.invalid/e/Ab12?r=0%2D1023",
      { "Content-Type": "video/mp4", "Content-Length": "1024" }, { type: "xmlhttprequest" }));
    await flush();
    let pf = piecesFacts(7);
    const inPath = pf.find((x) => x.where === "path");
    const inQuery = pf.find((x) => x.where === "query");
    check("the pieces of one address are one group; a range in a query is another",
          pf.length === 2 && inPath && inQuery, JSON.stringify(pf));
    check("the group's shape", inPath && inPath.pieces === 4 && inPath.size === P &&
          inPath.fromZero && inPath.lastSeen && inPath.restSame && inPath.attachment &&
          inPath.kinds.join() === "generic" && inPath.statuses.join() === "200" &&
          !inPath.rangeHeader, JSON.stringify(inPath));
    check("a range in a query value", inQuery && inQuery.pieces === 1 && inQuery.kinds.join() === "video" &&
          inQuery.lastSeen === false, JSON.stringify(inQuery));
    const text2 = JSON.stringify(pf);
    check("the facts hold no address", text2.indexOf("example.invalid") < 0 &&
          text2.indexOf("Ab12") < 0 && text2.indexOf("k=") < 0 && text2.indexOf("range/") < 0, text2);
    await globalThis.__h_send({ requestId: "piece-range", tabId: 7, frameId: 0, url: pieceUrl(7, 2),
                                type: "xmlhttprequest", method: "GET",
                                requestHeaders: [{ name: "Range", value: "bytes=0-" }] });
    await globalThis.__h_recv(piece(7, P, 2, { requestId: "piece-range" }));
    await flush();
    pf = piecesFacts(7);
    const after = pf.find((x) => x.where === "path");
    check("another key after ? and a Range header are said", after && !after.restSame &&
          after.rangeHeader && after.pieces === 5, JSON.stringify(after));
    const sent2 = JSON.stringify(mediaFacts(7).pieces || []);
    check("the popup's facts carry the pieces, with no address", (mediaFacts(7).pieces || []).length === 2 &&
          sent2.indexOf("http") < 0 && sent2.indexOf("?") < 0 && sent2.indexOf("/") < 0, sent2);
    check("the facts say how far each group went and how it differs from the newest",
          pf.every((x) => typeof x.upTo === "number" && typeof x.diffParts === "number") &&
          inPath.upTo === 6 * P + 999, JSON.stringify(pf));

    // ---- ONE row per pieced file (no row per piece), newest first,
    // its size "at least" what was seen; the floor is on the whole file
    let rows = filesForTab(7);
    const pieced = rows.filter((r) => r.pieced);
    check("one row for the pieced file, none per piece, the small query group not offered",
          pieced.length === 1 && pieced[0].atLeast && pieced[0].total === 8 * P &&     // pieces 0-7 seen
          pieced[0].name === "Page" && !rows.some((r) => /^\d+-\d+$/.test(r.name) && r.name !== "2019-2020"),
          JSON.stringify(rows));
    const small = 300 * 1024;
    for (const i of [0, 1, 2, 3, 4]) {
      await globalThis.__h_recv(response(
        `https://cdn.example.invalid/w/Zz9/${i * small}-${(i + 1) * small - 1}`,
        { "Content-Type": "application/octet-stream", "Content-Length": String(small) },
        { type: "xmlhttprequest" }));
    }
    await flush();
    rows = filesForTab(7).filter((r) => r.pieced);
    check("pieces under 1 MiB each are offered as one file over 1 MiB, the newest first",
          rows.length === 2 && rows[0].total === 5 * small, JSON.stringify(rows));
    // the Download sends the newest piece's address and the piece size
    state.config = { detect_streams: true, features: ["file", "pieces"] };
    const m4 = port._out.length;
    const okP = await globalThis.__onMessage({ type: "sg:downloadFile", tabId: 7, fileId: rows[1].fileId }, {});
    await flush();
    const sentP = port._out.slice(m4).find((m) => m.type === "file.request");
    check("Download file sends the pieced file with its piece size", okP && okP.ok && sentP &&
          sentP.pieceSize === P && sentP.url === pieceUrl(7, 2) && sentP.suggestedName === "" &&
          sentP.totalBytes === 0 && sentP.title === "Page", JSON.stringify(sentP));
    state.config = { detect_streams: true, features: ["file"] };
    const m5 = port._out.length;
    const oldP = await globalThis.__onMessage({ type: "sg:downloadFile", tabId: 7, fileId: rows[0].fileId }, {});
    await flush();
    check("an app without pieces gets nothing and the answer says update",
          oldP && oldP.reason === "update" && !port._out.slice(m5).some((m) => m.type === "file.request"),
          JSON.stringify(oldP));
    state.config = { detect_streams: true, features: ["file", "pieces"] };
    state.files.delete(7);          // no plain file left: the player's button takes the pieced one
    const viaButton = playerFile(7, 0, "");
    check("the in-page button picks the newest pieced file", viaButton && viaButton.pieceSize === small,
          JSON.stringify(viaButton && { size: viaButton.pieceSize }));

    await globalThis.__h_recv(response("https://page.example.invalid/next", { "Content-Type": "text/html" },
                                       { type: "main_frame" }));
    await flush();
    check("a new page forgets the pieces", piecesFacts(7).length === 0, JSON.stringify(piecesFacts(7)));
    return results;
  };
})();
/* ===================== ASSERTIONS ===================== */
/* (evaluated after the background scripts load; see tests/test_extension_background.py) */
