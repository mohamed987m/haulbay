/* The report receiver (server/report_worker/worker.js)
 * under quickjs, run by tests/test_report_worker.py. Cloudflare's
 * parts (Response, KV, the Durable Object's SQL, crypto) are small fakes
 * here; the Worker's own code is the real file. All addresses are from the
 * documentation ranges (192.0.2.x, 198.51.100.x, 2001:db8::/32). */

/* ===================== STUBS ===================== */
(function () {
  globalThis.__now = Date.UTC(2026, 11, 6, 10, 0, 0);
  Date.now = () => globalThis.__now;

  class Response {
    constructor(body, init) {
      init = init || {};
      this.body = body == null ? "" : String(body);
      this.status = init.status || 200;
      const h = init.headers || {};
      this.headers = { get: (n) => {
        for (const k of Object.keys(h)) if (k.toLowerCase() === n.toLowerCase()) return h[k];
        return null; } };
    }
    async json() { return JSON.parse(this.body); }
  }
  globalThis.Response = Response;

  class URL {
    constructor(u) { const m = /^https?:\/\/[^/?#]+(\/[^?#]*)?/.exec(u); this.pathname = (m && m[1]) || "/"; }
  }
  globalThis.URL = URL;

  function utf8(s) {
    const out = [];
    for (const ch of s) {
      let c = ch.codePointAt(0);
      if (c < 0x80) out.push(c);
      else if (c < 0x800) out.push(0xc0 | (c >> 6), 0x80 | (c & 63));
      else if (c < 0x10000) out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
      else out.push(0xf0 | (c >> 18), 0x80 | ((c >> 12) & 63), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
    }
    return new Uint8Array(out);
  }
  globalThis.TextEncoder = class { encode(s) { return utf8(s); } };
  globalThis.TextDecoder = class {
    decode(bytes) {
      let s = "", i = 0;
      const b = bytes || new Uint8Array(0);
      while (i < b.length) {
        const c = b[i];
        let cp, n;
        if (c < 0x80) { cp = c; n = 1; }
        else if (c < 0xe0) { cp = c & 31; n = 2; }
        else if (c < 0xf0) { cp = c & 15; n = 3; }
        else { cp = c & 7; n = 4; }
        for (let k = 1; k < n; k++) cp = (cp << 6) | (b[i + k] & 63);
        s += String.fromCodePoint(cp);
        i += n;
      }
      return s;
    }
  };

  let counter = 1;
  globalThis.crypto = {
    getRandomValues(a) { for (let i = 0; i < a.length; i++) a[i] = (counter++ * 37) & 255; return a; },
    subtle: {
      // a fixed stand-in for SHA-256: same input, same 32 bytes
      async digest(_alg, data) {
        if (globalThis.__digestHook) { const hook = globalThis.__digestHook; globalThis.__digestHook = null; hook(); }
        const out = new Uint8Array(32);
        let h = 2166136261;
        for (let r = 0; r < 32; r++) {
          for (let i = 0; i < data.length; i++) { h ^= data[i] + r; h = Math.imul(h, 16777619) >>> 0; }
          out[r] = h & 255;
        }
        return out.buffer;
      },
    },
  };

  globalThis.makeKV = function () {
    const kv = { store: new Map(), puts: [], fail: false,
      async get(k) { return kv.store.has(k) ? kv.store.get(k) : null; },
      async put(k, v, opts) { if (kv.fail) throw new Error("kv down"); kv.puts.push([k, v, opts]); kv.store.set(k, v); },
    };
    return kv;
  };

  // only the statements the Worker uses; rows kept in plain objects
  globalThis.makeSQL = function () {
    const db = { counts: new Map(), totals: new Map(), fail: false };
    const rows = (list) => ({ toArray: () => list });
    db.exec = function (q, ...a) {
      if (db.fail) throw new Error("sql down");
      q = q.replace(/\s+/g, " ").trim();
      if (q.startsWith("CREATE TABLE")) return rows([]);
      if (q === "SELECT day, reports, bytes FROM totals")
        return rows([...db.totals.values()]);
      if (q === "DELETE FROM counts") { db.counts.clear(); return rows([]); }
      if (q === "DELETE FROM totals") { db.totals.clear(); return rows([]); }
      if (q === "INSERT INTO totals (day, reports, bytes) VALUES (?, 0, 0)") {
        db.totals.set(a[0], { day: a[0], reports: 0, bytes: 0 }); return rows([]); }
      if (q === "SELECT n FROM counts WHERE sender = ?")
        return rows(db.counts.has(a[0]) ? [{ n: db.counts.get(a[0]) }] : []);
      if (q.startsWith("INSERT INTO counts (sender, n) VALUES (?, 1) ON CONFLICT")) {
        db.counts.set(a[0], (db.counts.get(a[0]) || 0) + 1); return rows([]); }
      if (q === "UPDATE totals SET reports = reports + 1, bytes = bytes + ? WHERE day = ?") {
        const t = db.totals.get(a[1]); t.reports += 1; t.bytes += a[0]; return rows([]); }
      throw new Error("fake SQL does not know: " + q);
    };
    return db;
  };

  globalThis.makeEnv = function () {
    const env = { REPORTS: makeKV() };
    const sql = makeSQL();
    let object = null;
    env.__sql = sql;
    env.LIMITS = { getByName(name) {
      env.__name = name;
      if (env.__limitsDown) throw new Error("object down");
      object = object || new Limits({ storage: { sql } }, env);
      return object;
    } };
    return env;
  };

  globalThis.req = function (opts) {
    opts = opts || {};
    const headers = Object.assign({ "Content-Type": "text/plain; charset=utf-8" }, opts.headers || {});
    if (opts.ip !== null) headers["CF-Connecting-IP"] = opts.ip || "192.0.2.10";
    const body = opts.body !== undefined ? opts.body : "Haulbay report v1\nKind: help\n";
    return {
      method: opts.method || "POST",
      url: "https://report.example.com" + (opts.path || "/report"),
      headers: { get: (n) => {
        for (const k of Object.keys(headers)) if (k.toLowerCase() === n.toLowerCase()) return headers[k];
        return null; } },
      text: async () => { globalThis.__wholeRead = true; return body; },
      body: { getReader() {
        const bytes = utf8(body);
        const step = 64 * 1024;
        let at = 0;
        return {
          async read() {
            if (at >= bytes.length) return { done: true, value: undefined };
            const chunk = bytes.slice(at, at + step);
            at += chunk.length;
            globalThis.__pulled = (globalThis.__pulled || 0) + chunk.length;
            return { done: false, value: chunk };
          },
          async cancel() { globalThis.__cancelled = true; },
        };
      } },
    };
  };
})();

/* ===================== ASSERTIONS ===================== */
globalThis.__run = async function () {
  const results = [];
  const ok = (name, cond, detail) => results.push({ name, ok: !!cond, detail: detail || "" });
  const send = (env, opts) => worker.fetch(req(opts), env);
  const seenBodies = [];
  const sendAndKeep = async (env, opts) => { const r = await send(env, opts); seenBodies.push(r.body); return r; };

  // a valid report
  let env = makeEnv();
  let r = await sendAndKeep(env, {});
  const first = await r.json();
  ok("valid report: 200", r.status === 200, r.status);
  ok("valid report: an id", /^[A-Za-z0-9_-]{1,64}$/.test(first.id), JSON.stringify(first));
  const reportPuts = env.REPORTS.puts.filter((p) => p[0] === first.id);
  ok("stored once under its id", reportPuts.length === 1);
  ok("kept 30 days", reportPuts[0] && reportPuts[0][2].expirationTtl === 30 * 24 * 3600,
     JSON.stringify(reportPuts[0] && reportPuts[0][2]));
  ok("the exact text is stored", reportPuts[0] && reportPuts[0][1] === "Haulbay report v1\nKind: help\n");
  ok("one object for all", env.__name === "limits");
  const second = await (await sendAndKeep(env, { ip: "192.0.2.11" })).json();
  ok("a new key each time", second.id && second.id !== first.id);

  // refused shapes
  env = makeEnv();
  ok("GET is 404", (await send(env, { method: "GET" })).status === 404);
  ok("other path is 404", (await send(env, { path: "/reports" })).status === 404);
  ok("other type is 400", (await send(env, { headers: { "Content-Type": "application/json" } })).status === 400);
  ok("wrong first line is 400", (await send(env, { body: "Hello\nKind: help\n" })).status === 400);
  ok("empty body is 400", (await send(env, { body: "" })).status === 400);
  const big = "Haulbay report v1\n" + "x".repeat(1024 * 1024);
  ok("over 1 MB is 413", (await send(env, { body: big })).status === 413);
  ok("a declared length over 1 MB is 413",
     (await send(env, { headers: { "Content-Length": String(2 * 1024 * 1024) } })).status === 413);
  ok("refused shapes store nothing", env.REPORTS.puts.filter((p) => !p[0].startsWith("daykey-")).length === 0);

  // the body is read last, in pieces, and stopped at 1 MB
  env = makeEnv();
  globalThis.__pulled = 0; globalThis.__wholeRead = false; globalThis.__cancelled = false;
  r = await send(env, { body: "Haulbay report v1\n" + "z".repeat(3 * 1024 * 1024) });
  ok("no length, over 1 MB: 413", r.status === 413, r.status);
  ok("reading stopped soon after 1 MB", globalThis.__pulled <= 1024 * 1024 + 64 * 1024, globalThis.__pulled);
  ok("the body is never read whole", !globalThis.__wholeRead);
  globalThis.__pulled = 0;
  ok("wrong type is refused before reading",
     (await send(env, { headers: { "Content-Type": "application/json" }, body: "x".repeat(500000) })).status === 400
     && globalThis.__pulled === 0, globalThis.__pulled);
  ok("a length that is not a number is 400",
     (await send(env, { headers: { "Content-Length": "abc" } })).status === 400);
  ok("first line must be exact (no CR)",
     (await send(env, { body: "Haulbay report v1\r\nKind: help\n" })).status === 400);
  ok("multi-byte text is stored as sent",
     (await send(env, { ip: "192.0.2.77", body: "Haulbay report v1\nnoté ✓\n" })).status === 200
     && [...env.REPORTS.store.values()].includes("Haulbay report v1\nnoté ✓\n"));

  // a request whose day ends while it waits counts in
  // the new day and never wipes the new day's counts
  env = makeEnv();
  globalThis.__now = Date.UTC(2026, 11, 6, 23, 59, 59, 900);
  for (let i = 0; i < 6; i++) await send(env, { ip: "198.51.100.40" });
  globalThis.__digestHook = () => { globalThis.__now = Date.UTC(2026, 11, 7, 0, 0, 0, 100); };
  ok("crossing midnight while waiting: counted in the new day",
     (await send(env, { ip: "198.51.100.40" })).status === 200);
  ok("then the new day holds just that one",
     [...env.__sql.totals.values()].map((t) => t.day + ":" + t.reports).join() === "2026-12-07:1",
     JSON.stringify([...env.__sql.totals.values()]));
  for (let i = 0; i < 5; i++) await send(env, { ip: "198.51.100.40" });
  ok("and the new day's limit holds", (await send(env, { ip: "198.51.100.40" })).status === 429);
  globalThis.__now = Date.UTC(2026, 11, 6, 10, 0, 0);

  // the per-sender limit
  env = makeEnv();
  for (let i = 0; i < 6; i++) await sendAndKeep(env, { ip: "198.51.100.7" });
  r = await sendAndKeep(env, { ip: "198.51.100.7" });
  ok("7th from one address is 429", r.status === 429, r.status);
  ok("reason sender", r.status === 429 && (await r.json()).limit === "sender");
  ok("Retry-After to midnight UTC", r.headers.get("Retry-After") === String(14 * 3600), r.headers.get("Retry-After"));
  ok("another address still passes", (await send(env, { ip: "198.51.100.8" })).status === 200);

  // IPv6: one /64 is one sender
  env = makeEnv();
  for (let i = 1; i <= 6; i++) await send(env, { ip: "2001:db8:1:2::" + i });
  ok("same /64 shares the count", (await send(env, { ip: "2001:db8:1:2:aaaa::9" })).status === 429);
  ok("another /64 does not", (await send(env, { ip: "2001:db8:1:3::1" })).status === 200);
  ok("written out in full, same /64", (await send(env, { ip: "2001:0db8:0001:0002:0:0:0:77" })).status === 429);

  // no address header: one shared bucket, never unlimited
  env = makeEnv();
  for (let i = 0; i < 6; i++) await send(env, { ip: null });
  ok("no header stops at 6", (await send(env, { ip: null })).status === 429);

  // the global caps
  env = makeEnv();
  for (let i = 0; i < 100; i++) await send(env, { ip: "192.0.2." + i });
  r = await send(env, { ip: "198.51.100.200" });
  ok("101st report of the day is 429", r.status === 429, r.status);
  ok("reason day", r.status === 429 && (await r.json()).limit === "day");
  env = makeEnv();
  const saved = LIMITS.dayBytes;
  LIMITS.dayBytes = 100;
  ok("under the byte cap passes", (await send(env, { ip: "192.0.2.50" })).status === 200);
  r = await send(env, { ip: "192.0.2.51", body: "Haulbay report v1\n" + "y".repeat(90) });
  ok("over the byte cap is 429 day", r.status === 429 && (await r.json()).limit === "day");
  LIMITS.dayBytes = saved;

  // a new UTC day
  env = makeEnv();
  for (let i = 0; i < 6; i++) await send(env, { ip: "198.51.100.9" });
  ok("full before midnight", (await send(env, { ip: "198.51.100.9" })).status === 429);
  const keysBefore = env.REPORTS.puts.filter((p) => p[0].startsWith("daykey-")).map((p) => p[1]);
  globalThis.__now += 24 * 3600 * 1000;
  ok("the next day it passes", (await send(env, { ip: "198.51.100.9" })).status === 200);
  ok("yesterday's counts are gone", env.__sql.counts.size === 1, env.__sql.counts.size);
  const keysAfter = env.REPORTS.puts.filter((p) => p[0].startsWith("daykey-"));
  const newest = keysAfter[keysAfter.length - 1];
  ok("a new daily key", keysAfter.length === 2 && newest[1] !== keysBefore[0], keysAfter.length);
  ok("the daily key ends with its day", newest && newest[2].expiration ===
     Math.floor(Date.UTC(2026, 11, 8) / 1000) + 60, JSON.stringify(newest && newest[2]));
  globalThis.__now = Date.UTC(2026, 11, 6, 10, 0, 0);

  // failures: never accept uncounted, never store when counting failed
  env = makeEnv();
  env.__limitsDown = true;
  r = await send(env, {});
  ok("the object down is 503", r.status === 503, r.status);
  ok("nothing stored then", env.REPORTS.puts.filter((p) => !p[0].startsWith("daykey-")).length === 0);
  env = makeEnv();
  env.__sql.fail = true;
  ok("its SQL failing is 503", (await send(env, {})).status === 503);
  env = makeEnv();
  await send(env, {});
  env.REPORTS.fail = true;
  ok("the store failing is 503", (await send(env, { ip: "192.0.2.99" })).status === 503);

  // the address is never kept or returned
  env = makeEnv();
  const ips = ["203.0.113.5", "2001:db8:abcd:12::5"];
  for (const ip of ips) seenBodies.push((await send(env, { ip })).body);
  const kept = [...env.REPORTS.store.keys(), ...env.REPORTS.store.values(),
                ...env.__sql.counts.keys(), ...seenBodies].join("\n");
  ok("no address in what is kept or returned",
     !ips.some((ip) => kept.includes(ip)) && !kept.includes("2001:db8:abcd") && !kept.includes("203.0.113"),
     "found an address");
  ok("counts are scrambled values", [...env.__sql.counts.keys()].every((k) => /^[0-9a-f]{64}$/.test(k)));

  // helpers
  ok("ipv4 prefix is the address", senderKey("192.0.2.1") === "192.0.2.1");
  ok("ipv6 prefix is the first half", senderKey("2001:DB8:0:1::5") === "2001:db8:0:1");
  ok("mapped ipv4", senderKey("::ffff:192.0.2.1") === "192.0.2.1");
  ok("embedded ipv4 in another prefix stays a /64", senderKey("64:ff9b::192.0.2.1") === "64:ff9b:0:0");
  ok("a zone id is dropped", senderKey("fe80::1%eth0") === "fe80:0:0:0");
  ok("missing is one bucket", senderKey(null) === "unknown" && senderKey("") === "unknown");
  return results;
};
