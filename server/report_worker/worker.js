// Haulbay's report receiver: a Cloudflare Worker.
//
// It accepts one thing: a report the user chose to send from the Haulbay
// app (POST /report, plain text, at most 1 MB, first line
// "Haulbay report v1"). It stores it for 30 days under a new random key and
// answers with that key. There is no way to read, list or delete reports
// from outside; the maintainer reads them in the Cloudflare dashboard.
//
// Spam limits: 6 reports a day per internet connection, 100 reports and
// 30 MB a day in all. A connection is counted by a scrambled form of its
// address (SHA-256 with a random key that changes every UTC day and is
// kept only in KV until that day ends). The address itself is never
// written, logged or returned. Nothing here logs anything.

import { DurableObject } from "cloudflare:workers";

export const FIRST_LINE = "Haulbay report v1";
export const MAX_BYTES = 1024 * 1024;
export const KEEP_SECONDS = 30 * 24 * 3600;
export const LIMITS = { perSender: 6, dayReports: 100, dayBytes: 30 * 1024 * 1024 };

function reply(status, body, headers) {
  const all = Object.assign({ "Content-Type": "application/json" }, headers || {});
  return new Response(body === undefined ? "" : JSON.stringify(body), { status, headers: all });
}

function hex(bytes) {
  let out = "";
  for (const b of new Uint8Array(bytes)) out += b.toString(16).padStart(2, "0");
  return out;
}

function randomHex(n) {
  return hex(crypto.getRandomValues(new Uint8Array(n)));
}

export function utcDay(ms) {
  return new Date(ms).toISOString().slice(0, 10);
}

export function secondsToMidnight(ms) {
  const d = new Date(ms);
  const next = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate() + 1);
  return Math.max(1, Math.ceil((next - ms) / 1000));
}

// One sender: an IPv4 address, or the first half (/64) of an IPv6 address,
// since one home gets a whole /64. No address: one shared bucket.
export function senderKey(ip) {
  if (!ip) return "unknown";
  ip = String(ip).trim().toLowerCase().split("%")[0];          // no zone id
  const mapped = /^::ffff:(\d+\.\d+\.\d+\.\d+)$/.exec(ip);
  if (mapped) return mapped[1];
  if (!ip.includes(":")) return ip;                             // IPv4
  ip = ip.replace(/:\d+\.\d+\.\d+\.\d+$/, ":0:0");              // an IPv4 tail: last 32 bits
  const halves = ip.split("::");
  const head = halves[0] ? halves[0].split(":") : [];
  const tail = halves.length > 1 && halves[1] ? halves[1].split(":") : [];
  const groups = head.concat(new Array(Math.max(0, 8 - head.length - tail.length)).fill("0"), tail);
  return groups.slice(0, 4).map((g) => g.replace(/^0+(?=.)/, "")).join(":");
}

// The refusal for a request that must not even be read, else ""
export function refusal(request) {
  const path = new URL(request.url).pathname;
  if (request.method !== "POST" || path !== "/report") return reply(404);
  const type = (request.headers.get("Content-Type") || "").toLowerCase().replace(/\s+/g, "");
  if (type !== "text/plain;charset=utf-8") return reply(400);
  const declared = request.headers.get("Content-Length");
  if (declared !== null && !/^\d+$/.test(declared.trim())) return reply(400);
  if (declared !== null && Number(declared) > MAX_BYTES) return reply(413);
  return "";
}

// The body in pieces, stopped as soon as it passes MAX_BYTES: a sender
// without a Content-Length cannot make the Worker hold a huge body.
// Returns { bytes } or { tooLarge: true }.
export async function readCapped(request) {
  if (!request.body) return { bytes: new Uint8Array(0) };
  const reader = request.body.getReader();
  const parts = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.length;
    if (size > MAX_BYTES) {
      try { await reader.cancel(); } catch (e) { /* already closed */ }
      return { tooLarge: true };
    }
    parts.push(value);
  }
  const bytes = new Uint8Array(size);
  let at = 0;
  for (const part of parts) { bytes.set(part, at); at += part.length; }
  return { bytes };
}

export function firstLineIsRight(text) {
  const end = text.indexOf("\n");
  return end >= 0 && text.slice(0, end) === FIRST_LINE;
}

export class Limits extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    this.sql.exec("CREATE TABLE IF NOT EXISTS counts (sender TEXT PRIMARY KEY, n INTEGER NOT NULL)");
    this.sql.exec("CREATE TABLE IF NOT EXISTS totals (day TEXT PRIMARY KEY, reports INTEGER NOT NULL, bytes INTEGER NOT NULL)");
    this.keyDay = "";
    this.keyPromise = null;
  }

  // The day's scrambling key lives in KV, not in this object's storage:
  // Cloudflare keeps 30 days of restore points for that storage.
  // shortcut: if this object is evicted within a minute of making the key,
  // KV may still answer "missing" and a second key is made; senders then
  // get a fresh count for that day. Rare; acceptable for a free receiver.
  async dailyKey(day, now) {
    if (this.keyDay !== day || !this.keyPromise) {
      this.keyDay = day;
      this.keyPromise = (async () => {
        const name = "daykey-" + day;
        const found = await this.env.REPORTS.get(name);
        if (found) return found;
        const made = randomHex(32);
        const end = Math.floor(now / 1000) + secondsToMidnight(now);
        await this.env.REPORTS.put(name, made, { expiration: end + 60 });
        return made;
      })();
    }
    try {
      return await this.keyPromise;
    } catch (e) {
      this.keyPromise = null;
      throw e;
    }
  }

  // Counts one report if it is within the limits: { ok } or { limit }.
  async take(sender, bytes) {
    let day = "", scrambled = "";
    // the day is read again after the awaits: a request that waited across
    // midnight is counted in the new day with the new day's key
    for (let tries = 0; ; tries++) {
      const now = Date.now();
      day = utcDay(now);
      const key = await this.dailyKey(day, now);
      const data = new TextEncoder().encode(key + "|" + sender);
      scrambled = hex(await crypto.subtle.digest("SHA-256", data));
      if (utcDay(Date.now()) === day) break;
      if (tries >= 2) throw new Error("the day kept changing");
    }
    // from here on no await: Durable Object SQL is synchronous, so two
    // reports cannot both pass the same count
    const rows = this.sql.exec("SELECT day, reports, bytes FROM totals").toArray();
    if (rows.some((r) => r.day > day)) throw new Error("a newer day is stored");
    let total = rows.find((r) => r.day === day);
    if (!total) {
      this.sql.exec("DELETE FROM counts");
      this.sql.exec("DELETE FROM totals");
      this.sql.exec("INSERT INTO totals (day, reports, bytes) VALUES (?, 0, 0)", day);
      total = { day, reports: 0, bytes: 0 };
    }
    const mine = this.sql.exec("SELECT n FROM counts WHERE sender = ?", scrambled).toArray();
    if (mine.length && mine[0].n >= LIMITS.perSender) return { limit: "sender" };
    if (total.reports >= LIMITS.dayReports || total.bytes + bytes > LIMITS.dayBytes) {
      return { limit: "day" };
    }
    this.sql.exec("INSERT INTO counts (sender, n) VALUES (?, 1) ON CONFLICT(sender) DO UPDATE SET n = n + 1",
                  scrambled);
    this.sql.exec("UPDATE totals SET reports = reports + 1, bytes = bytes + ? WHERE day = ?", bytes, day);
    return { ok: true };
  }
}

export default {
  async fetch(request, env) {
    const refused = refusal(request);
    if (refused) return refused;
    let body, text;
    try {
      body = await readCapped(request);
      if (body.tooLarge) return reply(413);
      text = new TextDecoder("utf-8", { fatal: true }).decode(body.bytes);
    } catch (e) {
      return reply(400);
    }
    if (!firstLineIsRight(text)) return reply(400);
    const bytes = body.bytes.length;
    let verdict;
    try {
      const limits = env.LIMITS.getByName("limits");
      verdict = await limits.take(senderKey(request.headers.get("CF-Connecting-IP")), bytes);
    } catch (e) {
      return reply(503);    // never accept a report uncounted
    }
    if (!verdict || !verdict.ok) {
      const limit = verdict && verdict.limit === "sender" ? "sender" : "day";
      return reply(429, { limit }, { "Retry-After": String(secondsToMidnight(Date.now())) });
    }
    const id = "r" + randomHex(16);
    try {
      await env.REPORTS.put(id, text, { expirationTtl: KEEP_SECONDS });
    } catch (e) {
      return reply(503);
    }
    return reply(200, { id });
  },
};
