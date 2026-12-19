/* Embedded players' frames under quickjs, against the whole background bundle:
 * EMBEDDED PLAYERS. A top page on one invented host embeds a player page
 * from a second invented host (frame 5) whose media comes from a third.
 *   - a frame's hidden-playlist candidate reaches the app (it belongs to the
 *     top page, not to the frame's own address)
 *   - a video change in ANOTHER frame (an ad) keeps the player's stream; a
 *     change in the player's own frame clears it
 *   - a player that plays a plain file: the in-page button offers that file
 *     (the video's own address first, else the newest video file of the
 *     clicking frame) with the frame's captured Referer, never the top page
 */

/* ===================== STUBS ===================== */
(function start() {
  const TOP = "https://top.invented-a.test/show/1";
  const TABS = {};
  for (const id of [7, 8, 9, 10, 11]) TABS[id] = { id, url: TOP, title: "Show" };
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
    const PLAYER = "https://player.invented-b.test/embed/7";
    const PLAYER_REF = "https://player.invented-b.test/";
    const AD = "https://ads.invented-d.test/slot";
    const MEDIA = "https://media.invented-c.test";
    const port = globalThis.__port;
    const inFrame = (tabId, frameId, doc) => ({ tabId, frameId: frameId, parentFrameId: 0,
      documentUrl: doc, originUrl: doc, frameAncestors: [{ url: TOP, frameId: 0 }] });
    // one request as Firefox reports it: headers sent (the frame's Referer), then the answer
    const request = async (url, type, status, headers, where) => {
      const d = Object.assign(response(url, headers, { type, statusCode: status, method: "GET" }), where);
      await globalThis.__h_send(Object.assign({}, d, { requestHeaders: [
        { name: "Referer", value: PLAYER_REF }, { name: "User-Agent", value: "invented-agent" }] }));
      await globalThis.__h_recv(d);
      await flush();
    };
    const sender = (tabId, frameId, url) => ({ tab: TABS[tabId], frameId, url });
    const click = async (tabId, frameId, url, src) => {
      const n = port._out.length;
      const res = await globalThis.__onMessage({ type: "sg:playerDownload", tabId: null, position: 3,
        duration: 1430, pageUrl: url, title: "Player", src: src || "" }, sender(tabId, frameId, url));
      await flush();
      return { res, out: port._out.slice(n) };
    };

    // A: a hidden playlist inside the player frame
    await request(MEDIA + "/hls/77/token", "xmlhttprequest", 200, { "Content-Type": "text/plain" }, inFrame(7, 5, PLAYER));
    let r = await click(7, 5, PLAYER, "blob:" + PLAYER_REF + "x");
    let det = r.out.find((m) => m.type === "stream.detected");
    check("a frame's hidden playlist reaches the app", det && det.streams.length === 1 &&
          det.streams[0].candidate === true && det.page.url === TOP, JSON.stringify(det || r.res));
    check("its Referer is the frame's, captured", det && det.streams[0] &&
          det.streams[0].capture.headers.Referer === PLAYER_REF, JSON.stringify(det));

    // B: an HLS stream in the player frame, then a video change in an ad frame
    await request(MEDIA + "/v/master.m3u8", "xmlhttprequest", 200,
                  { "Content-Type": "application/vnd.apple.mpegurl" }, inFrame(8, 5, PLAYER));
    advance(5000);
    await globalThis.__onMessage({ type: "sg:video-changed" }, sender(8, 9, AD));
    r = await click(8, 5, PLAYER, "blob:" + PLAYER_REF + "y");
    det = r.out.find((m) => m.type === "stream.detected");
    check("a video change in another frame keeps the player's stream", det &&
          det.streams.length === 1 && det.streams[0].playlistUrl === MEDIA + "/v/master.m3u8",
          JSON.stringify(det || r.res));
    advance(5000);
    await globalThis.__onMessage({ type: "sg:video-changed" }, sender(8, 5, PLAYER));
    check("a video change in the player's own frame clears its stream",
          (state.streams.get(8) || new Map()).size === 0, (state.streams.get(8) || new Map()).size);
    // the toolbar count follows (it kept the old number)
    const badge8 = (globalThis.__badges || []).filter((b) => b.tabId === 8).pop();
    check("the toolbar count follows a video change", badge8 && badge8.text === "",
          JSON.stringify(badge8));

    // review 16G: the top frame's own video change still clears its old streams
    await request(MEDIA + "/v/top.m3u8", "xmlhttprequest", 200,
                  { "Content-Type": "application/vnd.apple.mpegurl" }, { tabId: 8, frameId: 0, documentUrl: TOP });
    advance(5000);
    await globalThis.__onMessage({ type: "sg:video-changed" }, sender(8, 0, TOP));
    check("a video change in the top frame clears the top frame's stream",
          (state.streams.get(8) || new Map()).size === 0, (state.streams.get(8) || new Map()).size);
    // review 16G: a fragment on the tab's address does not drop a frame's candidate
    TABS[7].url = TOP + "#episode";
    r = await click(7, 5, PLAYER, "");
    det = r.out.find((m) => m.type === "stream.detected");
    check("a fragment on the tab's address keeps the frame's candidate", det && det.streams.length === 1,
          JSON.stringify(det || r.res));
    TABS[7].url = TOP;

    // C: a player that plays a plain MP4 by range requests
    const mp4 = MEDIA + "/v/ep1.mp4?t=invented";
    await request(mp4, "media", 206, { "Content-Type": "video/mp4",
                  "Content-Range": "bytes 0-1023/300000000" }, inFrame(9, 5, PLAYER));
    r = await click(9, 5, PLAYER, mp4);
    let file = r.out.find((m) => m.type === "file.request");
    check("the button offers the player's file", r.res && r.res.ok === true && file && file.url === mp4,
          JSON.stringify(r));
    check("with the frame's captured Referer and the frame as referrer, never the top page", file &&
          file.capture.headers.Referer === PLAYER_REF && file.referrer === PLAYER && file.page === TOP,
          JSON.stringify(file));
    r = await click(9, 5, PLAYER, "");
    file = r.out.find((m) => m.type === "file.request");
    check("no address from the page: the frame's newest video file", file && file.url === mp4, JSON.stringify(r));
    // review 16G: the page's address only SELECTS among files the browser fetched
    r = await click(9, 5, PLAYER, MEDIA + "/never/fetched.mp4");
    file = r.out.find((m) => m.type === "file.request");
    check("an address the browser never fetched is never sent (the frame's file is offered)",
          JSON.stringify(r.out).indexOf("never/fetched") < 0 && file && file.url === mp4, JSON.stringify(r));
    // the toolbar popup lists the tab's file, so the button offers it too
    r = await click(9, 3, "https://other.invented-e.test/p", "");
    file = r.out.find((m) => m.type === "file.request");
    check("another frame: the tab's newest video file, as the popup lists it", file && file.url === mp4,
          JSON.stringify(r));

    // review 16H: a file Firefox asks for again (range requests) is the newest
    await request("https://ads.invented-d.test/clip.mp4", "media", 206, { "Content-Type": "video/mp4",
                  "Content-Range": "bytes 0-1023/9000000" }, inFrame(9, 7, AD));
    await request(mp4, "media", 206, { "Content-Type": "video/mp4",
                  "Content-Range": "bytes 1024-2047/300000000" }, inFrame(9, 5, PLAYER));
    r = await click(9, 3, "https://other.invented-e.test/p", "");
    file = r.out.find((m) => m.type === "file.request");
    check("the file asked for again is the newest (not an ad noted in between)", file && file.url === mp4,
          JSON.stringify(r));

    // D (H2, the user's sixth player): the video's address redirects to a CDN, so
    // Firefox notes the file under the CDN address; the button must still find it
    const cdn = "https://cdn.invented-f.test/s/Tk3xRq9zLp";
    await request(cdn, "media", 206, { "Content-Type": "video/mp4",
                  "Content-Range": "bytes 0-1023/288358400" }, inFrame(10, 5, PLAYER));
    r = await click(10, 5, PLAYER, MEDIA + "/play/redirect?id=7");
    file = r.out.find((m) => m.type === "file.request");
    check("a redirected video address: the frame's file is offered", r.res && r.res.ok === true &&
          file && file.url === cdn, JSON.stringify(r));
    // E: the tab's only file, sent as an attachment of another type
    await request("https://cdn.invented-f.test/get/Qw7", "media", 200, { "Content-Type": "application/x-unknown",
                  "Content-Disposition": "attachment", "Content-Length": "5000000" }, inFrame(11, 5, PLAYER));
    r = await click(11, 5, PLAYER, "");
    file = r.out.find((m) => m.type === "file.request");
    check("the tab's only file is offered whatever its type", file && file.url === "https://cdn.invented-f.test/get/Qw7",
          JSON.stringify(r));
    r = await click(7, 5, PLAYER, "");
    check("a tab with a stream and no file still sends the stream",
          r.out.some((m) => m.type === "stream.detected") && !r.out.some((m) => m.type === "file.request"),
          JSON.stringify(r.out.map((m) => m.type)));
    // F: the player's own file first.
    // An ad frame loaded a playlist; the player frame plays a plain file under
    // another (redirected) address: the click sends the player's file, not
    // the ad's stream
    await request(AD + "/ad.m3u8", "xmlhttprequest", 200,
                  { "Content-Type": "application/vnd.apple.mpegurl" }, inFrame(8, 7, AD));
    const lone = "https://cdn.invented-f.test/s/Ep2Lone";
    await request(lone, "media", 206, { "Content-Type": "video/mp4",
                  "Content-Range": "bytes 0-1023/188358400" }, inFrame(8, 5, PLAYER));
    r = await click(8, 5, PLAYER, MEDIA + "/play/redirect?id=8");
    file = r.out.find((m) => m.type === "file.request");
    check("D-3: the player frame's own file wins over another frame's stream",
          file && file.url === lone && !r.out.some((m) => m.type === "stream.detected"),
          JSON.stringify(r.out.map((m) => m.type)));
    // a stream's parts named *.mp4 in the player's own frame are
    // parts, not files; a real .m4v from a frame with no stream is a file
    TABS[12] = { id: 12, url: TOP, title: "Show" };
    await request(MEDIA + "/hls/v.m3u8", "xmlhttprequest", 200,
                  { "Content-Type": "application/vnd.apple.mpegurl" }, inFrame(12, 5, PLAYER));
    await request(MEDIA + "/hls/seg-1.mp4", "xmlhttprequest", 200,
                  { "Content-Type": "video/mp4", "Content-Length": String(2 * MIB) }, inFrame(12, 5, PLAYER));
    check("a stream's .mp4 part is not offered as a file",
          filesForTab(12).length === 0, JSON.stringify(filesForTab(12)));
    r = await click(12, 5, PLAYER, "");
    check("and the click sends the stream", r.out.some((m) => m.type === "stream.detected") &&
          !r.out.some((m) => m.type === "file.request"), JSON.stringify(r.out.map((m) => m.type)));
    // review: a playlist at the site's root is not a folder of parts
    TABS[14] = { id: 14, url: TOP, title: "Show" };
    await request("https://root.invented-g.test/live.m3u8", "xmlhttprequest", 200,
                  { "Content-Type": "application/vnd.apple.mpegurl" }, inFrame(14, 5, PLAYER));
    await request("https://root.invented-g.test/films/movie.mp4", "media", 200,
                  { "Content-Type": "video/mp4", "Content-Length": String(5 * MIB) }, inFrame(14, 5, PLAYER));
    check("review: a file below a root playlist is still a file", filesForTab(14).length === 1,
          JSON.stringify(filesForTab(14)));
    TABS[13] = { id: 13, url: TOP, title: "Show" };
    await request(MEDIA + "/v/holiday.m4v", "media", 200,
                  { "Content-Type": "video/mp4", "Content-Length": String(5 * MIB) }, inFrame(13, 5, PLAYER));
    check("a real .m4v file is offered",
          filesForTab(13).length === 1 && filesForTab(13)[0].name === "holiday.m4v",
          JSON.stringify(filesForTab(13)));

    // a player that writes "#t=30" into the address makes no new
    // page: the streams stay, and the popup still lists them
    globalThis.__onUpdated(10, { url: TOP });
    advance(5000);
    await request(MEDIA + "/v/frag.m3u8", "xmlhttprequest", 200,
                  { "Content-Type": "application/vnd.apple.mpegurl" }, { tabId: 10, frameId: 0, documentUrl: TOP });
    advance(5000);
    TABS[10].url = TOP + "#t=30";
    globalThis.__onUpdated(10, { url: TOP + "#t=30" });
    check("a #fragment on the address keeps the page's streams",
          (state.streams.get(10) || new Map()).size === 1, (state.streams.get(10) || new Map()).size);
    check("and the popup still lists them", streamsForTab(10, TOP + "#t=30").length === 1,
          JSON.stringify(streamsForTab(10, TOP + "#t=30")));
    TABS[10].url = TOP;
    // a reload (same address, a new top-level HTML answer)
    // clears the links caught before it and keeps what the new load catches;
    // a file link answered as an attachment is no reload and clears nothing
    const size10 = () => (state.streams.get(10) || new Map()).size;
    await globalThis.__h_send(Object.assign(response(MEDIA + "/slow", {}, { requestId: "slow11",
      tabId: 11, frameId: 0, type: "xmlhttprequest" }), { requestHeaders: [{ name: "Referer", value: TOP }] }));
    advance(5000);
    await request(TOP, "main_frame", 200, { "Content-Type": "text/html; charset=utf-8" },
                  { tabId: 10, frameId: 0 });
    check("B2: a reload clears the streams caught before it", size10() === 0, size10());
    check("B2: another tab's request waiting for its answer keeps its headers",
          state.requestHeaders.has("slow11"));
    await request(MEDIA + "/v/after.m3u8", "xmlhttprequest", 200,
                  { "Content-Type": "application/vnd.apple.mpegurl" }, { tabId: 10, frameId: 0, documentUrl: TOP });
    check("B2: the reloaded page's own stream stays", size10() === 1, size10());
    advance(5000);
    await request(TOP + "/file.zip", "main_frame", 200,
                  { "Content-Type": "text/html", "Content-Disposition": "attachment; filename=a.zip" },
                  { tabId: 10, frameId: 0 });
    check("B2: an attachment answer is no reload", size10() === 1, size10());
    await request(TOP + "/framed", "sub_frame", 200, { "Content-Type": "text/html" },
                  { tabId: 10, frameId: 4 });
    check("B2: a frame's page load is no reload of the tab", size10() === 1, size10());
    // a reload the server answers "not modified" (the cached page) is a reload too
    advance(5000);
    await request(TOP, "main_frame", 304, {}, { tabId: 10, frameId: 0 });
    check("B2: a reload answered 304 also clears", size10() === 0, size10());
    // the app gone, every tab's count goes (one call without a
    // tab never cleared a per-tab count)
    await request(MEDIA + "/v/last.m3u8", "xmlhttprequest", 200,
                  { "Content-Type": "application/vnd.apple.mpegurl" }, { tabId: 8, frameId: 0, documentUrl: TOP });
    globalThis.__badges = [];
    deactivateStreams();
    check("the app gone: the tab's toolbar count is cleared",
          globalThis.__badges.some((b) => b.tabId === 8 && b.text === ""), JSON.stringify(globalThis.__badges));

    // ---- an embedded player's button is drawn
    // by the frame around it; the background only passes the rect up to the
    // named parent frame of the SAME tab, and a click down to the player frame
    const sentTo = [];
    let answer = () => Promise.resolve({ drawn: true });
    globalThis.browser.tabs.sendMessage = (tabId, m, opts) => {
      sentTo.push({ tabId, m, opts });
      return answer(m);
    };
    const RECT = { left: 0, top: 0, width: 640, height: 360 };
    let fr = await globalThis.__onMessage({ type: "sg:frame-video", parentFrameId: 0, rect: RECT },
                                          sender(7, 5, PLAYER));
    check("40: the rect goes to the parent frame of the same tab",
          fr && fr.drawn === true && sentTo.length === 1 && sentTo[0].tabId === 7 &&
          sentTo[0].opts && sentTo[0].opts.frameId === 0 && sentTo[0].m.type === "sg:child-video" &&
          sentTo[0].m.frameId === 5 && sentTo[0].m.origin === 5 && sentTo[0].m.rect.width === 640,
          JSON.stringify({ fr, sentTo }));
    sentTo.length = 0;
    await globalThis.__onMessage({ type: "sg:frame-video", parentFrameId: 2, origin: 9, rect: RECT },
                                 sender(7, 5, PLAYER));
    check("40: a middle frame passes the player frame's id on",
          sentTo.length === 1 && sentTo[0].m.origin === 9 && sentTo[0].m.frameId === 5 &&
          sentTo[0].opts.frameId === 2, JSON.stringify(sentTo));
    sentTo.length = 0;
    answer = () => Promise.reject(new Error("no receiver"));
    fr = await globalThis.__onMessage({ type: "sg:frame-video", parentFrameId: 0, rect: RECT },
                                      sender(7, 5, PLAYER));
    check("40: no frame around answers -> not drawn", fr && fr.drawn === false, JSON.stringify(fr));
    sentTo.length = 0;
    fr = await globalThis.__onMessage({ type: "sg:frame-video", parentFrameId: 0, rect: RECT }, {});
    const odd = await globalThis.__onMessage({ type: "sg:frame-video", parentFrameId: 0,
                                               rect: { left: "x", top: 0, width: 1, height: 1 } },
                                             sender(7, 5, PLAYER));
    check("40: no tab or an odd rect sends nothing",
          fr && fr.drawn === false && odd && odd.drawn === false && sentTo.length === 0,
          JSON.stringify({ fr, odd, sentTo }));
    // a player frame without getFrameId sends null; the
    // background asks webNavigation for its parent and adds its address and size
    answer = () => Promise.resolve({ drawn: true });
    globalThis.browser.webNavigation = { getFrame: (q) => {
      globalThis.__navAsked = q; return Promise.resolve({ parentFrameId: 3, url: PLAYER }); } };
    const VIEW = { width: 640, height: 360 };
    fr = await globalThis.__onMessage({ type: "sg:frame-video", parentFrameId: null, rect: RECT, view: VIEW },
                                      sender(7, 5, PLAYER));
    check("C5: webNavigation names the parent; it gets the frame's address and size",
          fr && fr.drawn === true && sentTo.length === 1 && sentTo[0].opts.frameId === 3 &&
          sentTo[0].m.frameUrl === PLAYER && sentTo[0].m.view && sentTo[0].m.view.width === 640 &&
          globalThis.__navAsked && globalThis.__navAsked.tabId === 7 && globalThis.__navAsked.frameId === 5,
          JSON.stringify({ fr, sentTo, asked: globalThis.__navAsked }));
    sentTo.length = 0;
    await globalThis.__onMessage({ type: "sg:frame-video", parentFrameId: null, rect: RECT,
                                   view: { width: "x", height: 1 } }, sender(7, 5, PLAYER));
    check("C5: an odd size is not passed on", sentTo.length === 1 && !("view" in sentTo[0].m),
          JSON.stringify(sentTo));
    sentTo.length = 0;
    globalThis.browser.webNavigation.getFrame = () => Promise.reject(new Error("no frame"));
    fr = await globalThis.__onMessage({ type: "sg:frame-video", parentFrameId: null, rect: RECT, view: VIEW },
                                      sender(7, 5, PLAYER));
    const noNav = globalThis.browser.webNavigation;
    delete globalThis.browser.webNavigation;
    const fr2 = await globalThis.__onMessage({ type: "sg:frame-video", parentFrameId: null, rect: RECT },
                                             sender(7, 5, PLAYER));
    check("C5: no parent found -> not drawn, nothing sent", fr && fr.drawn === false &&
          fr2 && fr2.drawn === false && sentTo.length === 0 && !!noNav, JSON.stringify({ fr, fr2, sentTo }));
    globalThis.browser.webNavigation = { getFrame: () => Promise.resolve({ parentFrameId: -1 }) };
    fr = await globalThis.__onMessage({ type: "sg:frame-video", parentFrameId: null, rect: RECT, view: VIEW },
                                      sender(7, 5, PLAYER));
    const odds = [];
    for (const bad of [undefined, "0", NaN, -1]) {
      odds.push(await globalThis.__onMessage({ type: "sg:frame-video", parentFrameId: bad, rect: RECT },
                                             sender(7, 5, PLAYER)));
    }
    check("C5: a top frame or an odd parent id -> not drawn, nothing sent",
          fr && fr.drawn === false && odds.every((o) => o && o.drawn === false) && sentTo.length === 0,
          JSON.stringify({ fr, odds, sentTo }));
    delete globalThis.browser.webNavigation;
    // review: Firefox names the parent itself, so no address or size is sent
    await globalThis.__onMessage({ type: "sg:frame-video", parentFrameId: 0, rect: RECT, view: VIEW },
                                 sender(7, 5, PLAYER));
    check("C5: a named parent (Firefox) gets no frame address or size",
          sentTo.length === 1 && !("frameUrl" in sentTo[0].m) && !("view" in sentTo[0].m), JSON.stringify(sentTo));
    sentTo.length = 0;
    answer = (m) => Promise.resolve(m.type === "sg:do-download" ? { ok: true } : {});
    const ck = await globalThis.__onMessage({ type: "sg:frame-click", frameId: 5 }, sender(7, 0, TOP));
    check("40: a click goes down to the player frame and its answer comes back",
          ck && ck.ok === true && sentTo.length === 1 && sentTo[0].tabId === 7 &&
          sentTo[0].opts.frameId === 5 && sentTo[0].m.type === "sg:do-download",
          JSON.stringify({ ck, sentTo }));
    answer = () => Promise.reject(new Error("gone"));
    const gone = await globalThis.__onMessage({ type: "sg:frame-click", frameId: 5 }, sender(7, 0, TOP));
    check("40: a player frame that went away says so",
          gone && gone.ok === false && gone.error === "frame-gone", JSON.stringify(gone));

    // D: a slow start. The player began loading the new
    // video, fetched its master, then its quality 4 s later, and reports
    // the change 1 s after that: the new video's master must stay
    const urls = (tabId) => Array.from((state.streams.get(tabId) || new Map()).values())
      .map((s) => s.playlistUrl).sort();
    const top9 = { tabId: 9, frameId: 0, documentUrl: TOP };
    const m3u8 = { "Content-Type": "application/vnd.apple.mpegurl" };
    await request(MEDIA + "/old/master.m3u8", "xmlhttprequest", 200, m3u8, top9);
    advance(10000);
    await request(MEDIA + "/new/master.m3u8", "xmlhttprequest", 200, m3u8, top9);
    advance(4000);
    await request(MEDIA + "/new/q720.m3u8", "xmlhttprequest", 200, m3u8, top9);
    advance(1000);
    await globalThis.__onMessage({ type: "sg:video-changed", since: 5200 }, sender(9, 0, TOP));
    check("17B: a slow start keeps the new video's master and quality",
          JSON.stringify(urls(9)) === JSON.stringify([MEDIA + "/new/master.m3u8", MEDIA + "/new/q720.m3u8"]),
          JSON.stringify(urls(9)));
    for (const bad of ["9999", -1, 1e9, NaN, null]) {
      await request(MEDIA + "/bad/master.m3u8", "xmlhttprequest", 200, m3u8, { tabId: 10, frameId: 0, documentUrl: TOP });
      advance(5000);
      await globalThis.__onMessage({ type: "sg:video-changed", since: bad }, sender(10, 0, TOP));
      check("17B: an odd start time keeps the 2 s rule (" + String(bad) + ")",
            urls(10).length === 0, JSON.stringify(urls(10)));
    }
    // the earlier addresses a merged entry keeps follow the
    // video-change cleanup too (the old video's master shares the key)
    const top11 = { tabId: 11, frameId: 0, documentUrl: TOP };
    await request(MEDIA + "/hls/p.m3u8?id=old", "xmlhttprequest", 200, m3u8, top11);
    advance(10000);
    await request(MEDIA + "/hls/p.m3u8?id=new", "xmlhttprequest", 200, m3u8, top11);
    advance(300);
    await request(MEDIA + "/hls/p.m3u8?id=v720", "xmlhttprequest", 200, m3u8, top11);
    advance(300);
    await globalThis.__onMessage({ type: "sg:video-changed", since: 1000 }, sender(11, 0, TOP));
    const r11 = await click(11, 0, TOP, "");
    const d11 = r11.out.find((m) => m.type === "stream.detected");
    const s11 = d11 ? d11.streams.map((s) => s.playlistUrl.replace(MEDIA, "")) : [];
    check("17B: a video change drops the old video's master from a merged entry",
          JSON.stringify(s11) === JSON.stringify(["/hls/p.m3u8?id=v720", "/hls/p.m3u8?id=new"]),
          JSON.stringify(s11));
    const row11 = streamsForTab(11, "")[0] || {};
    check("17B: the row's counts follow the cleanup (2 left of 3)",
          row11.seen === 2 && row11.different === 2, JSON.stringify(row11));

    // facts sent with a click, never an address or title
    check("F1: a Firefox frame's depth and site", typeof frameFacts === "function" &&
          JSON.stringify(frameFacts({ frameId: 5, parentFrameId: 0, documentUrl: PLAYER,
                                      frameAncestors: [{ url: TOP, frameId: 0 }] }, TOP)) ===
          JSON.stringify({ depth: 1, cross: true }));
    check("F1: a Chromium frame (no ancestors): depth from parentFrameId, site from initiator",
          typeof frameFacts === "function" &&
          JSON.stringify(frameFacts({ frameId: 9, parentFrameId: 4,
                                      initiator: "https://top.invented-a.test" }, TOP)) ===
          JSON.stringify({ depth: 2, cross: false }));
    check("F1: the top frame with nothing to compare", typeof frameFacts === "function" &&
          JSON.stringify(frameFacts({ frameId: 0, parentFrameId: -1 }, "")) ===
          JSON.stringify({ depth: 0, cross: null }));
    TABS[12] = { id: 12, url: TOP, title: "" };
    globalThis.browser.webNavigation = { getFrame: (q) => Promise.resolve(
      { frameId: q.frameId, parentFrameId: q.frameId === 5 ? 0 : -1 }) };
    await request(MEDIA + "/v/ad.m3u8", "xmlhttprequest", 200, m3u8,
                  { tabId: 12, frameId: 0, parentFrameId: -1, documentUrl: TOP, frameAncestors: [] });
    advance(95000);
    await request(MEDIA + "/v/film.m3u8", "xmlhttprequest", 200, m3u8, inFrame(12, 5, PLAYER));
    await request(MEDIA + "/v/film.m3u8", "xmlhttprequest", 200, m3u8, inFrame(12, 5, PLAYER));
    advance(8000);
    const r12 = await click(12, 5, PLAYER, "");
    const d12 = r12.out.find((m) => m.type === "stream.detected") || {};
    check("T1: the click says where the title came from and where the click was",
          JSON.stringify(d12.diag) === JSON.stringify(
            { titleFrom: "frame", tabTitle: false, frameTitle: true, depth: 1, cross: true }),
          JSON.stringify(d12.diag));
    const facts12 = (d12.streams || []).map((s) => JSON.stringify(s.diag)).sort();
    check("F1: each stream's frame, age and loads",
          JSON.stringify(facts12) === JSON.stringify([
            JSON.stringify({ depth: 0, cross: false, clickFrame: false, ageS: 103, loads: 1 }),
            JSON.stringify({ depth: 1, cross: true, clickFrame: true, ageS: 8, loads: 2 })].sort()),
          JSON.stringify(facts12));
    check("T1, F1: no address or title in the facts",
          !/http|invented|Player|Show/.test(JSON.stringify([d12.diag, facts12])));
    // review: a frame lookup that is missing, fails, throws or never answers
    // never holds or breaks the Download click (the depth is then unknown)
    const lookups = {
      missing: undefined,
      rejects: { getFrame: () => Promise.reject(new Error("gone")) },
      throws: { getFrame: () => { throw new Error("no frame"); } },
      silent: { getFrame: () => new Promise(() => {}) },
    };
    for (const [how, nav] of Object.entries(lookups)) {
      globalThis.browser.webNavigation = nav;
      const n = port._out.length;
      let res = null;
      try {
        const pending = globalThis.__onMessage({ type: "sg:playerDownload", tabId: null, position: 3,
          duration: 1430, pageUrl: PLAYER, title: "Player", src: "" }, sender(12, 5, PLAYER));
        await flush();
        await flush();
        res = await Promise.race([pending, Promise.resolve("still waiting")]);
      } catch (e) {
        res = "threw " + e;
      }
      const sent = port._out.slice(n).find((m) => m.type === "stream.detected");
      check(`T1: a frame lookup that ${how} never stops the click`,
            sent && sent.diag && sent.diag.depth === null && res !== "still waiting" &&
            !String(res).startsWith("threw"), String(res) + " " + JSON.stringify(sent && sent.diag));
    }
    check("F1: a sub-frame request naming no parent has an unknown depth",
          frameFacts({ frameId: 3 }, TOP).depth === null, JSON.stringify(frameFacts({ frameId: 3 }, TOP)));
    return results;
  };
})();
/* ===================== ASSERTIONS ===================== */