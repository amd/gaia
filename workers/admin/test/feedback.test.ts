// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The public feedback intake and the triage API, against real SQLite.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import worker from "../src/index";
import { createHash } from "node:crypto";
import { DAILY_CHARS, DELETE_RATE, LIMITS, RATE, TRANSCRIPT_DAYS, parseEdit, parseSubmission, pruneDeletionLog, removeOldTranscripts, senderKey, timingSafeEqual } from "../src/feedback";
import { memoryD1 } from "./d1";

const NOW = new Date("2026-06-15T12:00:00.000Z");
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
});
afterEach(() => vi.useRealTimers());

// Production-shaped: Access configured, no dev bypass. The intake must work anyway; /admin must not.
const prodEnv = (db = memoryD1()) => ({
  DB: db,
  GITHUB_REPO: "amd/gaia",
  NPM_PACKAGE: "x",
  PYPI_PACKAGE: "y",
  ACCESS_TEAM_DOMAIN: "team.cloudflareaccess.com",
  ACCESS_AUD: "aud",
  FEEDBACK_SALT: "test-salt",
});
const devEnv = (db = memoryD1()) => ({ ...prodEnv(db), ACCESS_TEAM_DOMAIN: "", ACCESS_AUD: "", ADMIN_DEV_NO_AUTH: "1" });

const send = (env: object, body: unknown, headers: Record<string, string> = {}, ip = "203.0.113.7") =>
  worker.fetch(
    new Request("https://amd-gaia.ai/api/feedback", {
      method: "POST",
      headers: { "content-type": "application/json", "cf-connecting-ip": ip, ...headers },
      body: typeof body === "string" ? body : JSON.stringify(body),
    }),
    env as never,
  );
const admin = (env: object, path: string, init: RequestInit = {}) => worker.fetch(new Request(`http://localhost:8787/admin${path}`, init), env as never);
const edit = (env: object, id: number, body: unknown, action = "feedback") =>
  admin(env, `/api/feedback/${id}`, { method: "POST", headers: { "x-admin-action": action, "content-type": "application/json" }, body: JSON.stringify(body) });

describe("parseSubmission", () => {
  it("accepts a full submission and strips control characters", () => {
    const s = parseSubmission({ message: " Crashed\u0000 on start \n", kind: "bug", email: "a@b.co", transcript: "user: hi", meta: { app_version: "0.26.0", os: "Windows" } });
    expect(s).toMatchObject({ message: "Crashed on start", kind: "bug", email: "a@b.co", transcript: "user: hi" });
    expect(s.meta).toMatchObject({ app_version: "0.26.0", os: "Windows", model: null });
  });

  it.each([
    [{}, /message is required/],
    [{ message: "   " }, /message is required/],
    [{ message: 5 }, /message must be a string/],
    [{ message: "x", kind: "rant" }, /kind must be one of/],
    [{ message: "x", email: "nope" }, /email does not look/],
    [{ message: "x", extra: 1 }, /Unknown field\(s\): extra/],
    [{ message: "x", meta: { ip: "1.2.3.4" } }, /Unknown meta field\(s\): ip/],
    [{ message: "x", meta: [] }, /meta must be an object/],
    [{ message: "x".repeat(LIMITS.message + 1) }, /the most accepted is 5000/],
    [[], /Send a JSON object/],
  ])("refuses %j", (body, msg) => {
    expect(() => parseSubmission(body)).toThrow(msg);
  });
});

describe("POST /api/feedback (public)", () => {
  it("stores feedback without any Access sign-in, and never stores the address", async () => {
    const env = prodEnv();
    const res = await send(env, { message: "Love the NPU speed", kind: "comment", meta: { app_version: "0.26.0" } });
    expect(res.status).toBe(201);
    const { id } = (await res.json()) as { id: number };
    const row = await env.DB.prepare("SELECT * FROM feedback WHERE id = ?").bind(id).first<Record<string, string>>();
    expect(row).toMatchObject({ message: "Love the NPU speed", kind: "comment", status: "new", app_version: "0.26.0" });
    expect(JSON.stringify(row)).not.toContain("203.0.113.7");
    expect(row!.ip_hash).toMatch(/^[0-9a-f]{32}$/);
  });

  it("keeps the rest of the Worker behind Access", async () => {
    const env = prodEnv();
    const res = await worker.fetch(new Request("https://amd-gaia.ai/admin/api/feedback"), env as never);
    expect(res.status).toBe(401);
  });

  it("refuses everything when FEEDBACK_SALT is not set, saying so", async () => {
    const res = await send({ ...prodEnv(), FEEDBACK_SALT: "" }, { message: "hi" });
    expect(res.status).toBe(503);
    expect(((await res.json()) as { error: string }).error).toMatch(/not configured/);
  });

  it("only accepts a JSON POST (a cross-site form cannot send one without a preflight)", async () => {
    expect((await send(prodEnv(), "message=hi", { "content-type": "application/x-www-form-urlencoded" })).status).toBe(415);
    expect((await send(prodEnv(), "message=hi", { "content-type": "text/plain" })).status).toBe(415);
    const get = await worker.fetch(new Request("https://amd-gaia.ai/api/feedback"), prodEnv() as never);
    expect(get.status).toBe(405);
    expect(get.headers.get("allow")).toBe("POST");
  });

  it("answers bad input with 400 and the reason", async () => {
    const res = await send(prodEnv(), "{not json");
    expect(res.status).toBe(400);
    const res2 = await send(prodEnv(), { message: "" });
    expect(((await res2.json()) as { error: string }).error).toMatch(/message is required/);
  });

  it("accepts a request without a client address only on localhost (wrangler dev sends none)", async () => {
    const res = await worker.fetch(
      new Request("http://localhost:8787/api/feedback", { method: "POST", headers: { "content-type": "application/json" }, body: '{"message":"x"}' }),
      prodEnv() as never,
    );
    expect(res.status).toBe(201);
  });

  it("refuses a request without a client address", async () => {
    const res = await worker.fetch(
      new Request("https://amd-gaia.ai/api/feedback", { method: "POST", headers: { "content-type": "application/json" }, body: '{"message":"x"}' }),
      prodEnv() as never,
    );
    expect(res.status).toBe(400);
  });

  it("takes a long chat in a non-Latin script, which costs several bytes a letter", async () => {
    const res = await send(prodEnv(), { message: "x", transcript: "ع".repeat(LIMITS.transcript), logs: "ل".repeat(LIMITS.logs) });
    expect(res.status).toBe(201);
  });

  it("refuses an oversized body before parsing it", async () => {
    const res = await send(prodEnv(), { message: "x", transcript: "y".repeat(LIMITS.body) });
    expect(res.status).toBe(413);
  });

  it("returns the first id when the same sender repeats the same text (a double click)", async () => {
    const env = prodEnv();
    const a = (await (await send(env, { message: "same" })).json()) as { id: number };
    const again = await send(env, { message: "same" });
    expect(again.status).toBe(200);
    expect(await again.json()).toEqual({ id: a.id, duplicate: true });
    expect((await env.DB.prepare("SELECT COUNT(*) AS n FROM feedback").first<{ n: number }>())!.n).toBe(1);
  });

  it("stores a repeat of the same text when it now carries something new", async () => {
    const env = prodEnv();
    const a = (await (await send(env, { message: "same text" })).json()) as { id: number };
    const withLogs = await send(env, { message: "same text", logs: "Error shown:\nBoom" });
    expect(withLogs.status).toBe(201);
    expect(((await withLogs.json()) as { id: number }).id).not.toBe(a.id);
    expect((await send(env, { message: "same text", logs: "Error shown:\nBoom" })).status).toBe(200);
  });

  it("rate-limits one sender, with Retry-After, without blocking anyone else", async () => {
    const env = prodEnv();
    for (let i = 0; i < RATE.perSender10Min; i++) expect((await send(env, { message: `m${i}` })).status).toBe(201);
    const limited = await send(env, { message: "one more" });
    expect(limited.status).toBe(429);
    expect(limited.headers.get("retry-after")).toBe("600");
    expect((await send(env, { message: "someone else" }, {}, "198.51.100.1")).status).toBe(201);
  });

  it("caps a sender per day", async () => {
    const env = prodEnv();
    const stmt = env.DB.prepare("INSERT INTO feedback (created_at, message, ip_hash) VALUES (?, ?, (SELECT ip_hash FROM feedback LIMIT 1))");
    await send(env, { message: "first" });
    for (let i = 1; i < RATE.perSenderDay; i++) await stmt.bind(new Date(NOW.getTime() - 3600_000).toISOString(), `old${i}`).run();
    const res = await send(env, { message: "today again" });
    expect(res.status).toBe(429);
    expect(((await res.json()) as { error: string }).error).toMatch(/tomorrow/);
  });

  it("counts characters as Python does, so an emoji is one", () => {
    expect(() => parseSubmission({ message: "😀".repeat(LIMITS.message) })).not.toThrow();
    expect(() => parseSubmission({ message: "😀".repeat(LIMITS.message + 1) })).toThrow(/5001 characters/);
  });

  it("treats one IPv6 /64 network as one sender", async () => {
    expect(senderKey("203.0.113.7")).toBe("203.0.113.7");
    expect(senderKey("2001:db8:1:2:aaaa::1")).toBe("2001:db8:1:2::/64");
    expect(senderKey("2001:0db8:0001:0002:ffff:1:2:3")).toBe("2001:db8:1:2::/64");
    expect(senderKey("2001:db8::1")).toBe("2001:db8:0:0::/64");
    const env = prodEnv();
    for (let i = 0; i < RATE.perSender10Min; i++) expect((await send(env, { message: `v6 ${i}` }, {}, `2001:db8:1:2::${i + 1}`)).status).toBe(201);
    expect((await send(env, { message: "rotated" }, {}, "2001:db8:1:2:dead:beef:0:1")).status).toBe(429);
  });

  it("pauses for everyone once a day's stored characters reach the cap", async () => {
    const env = prodEnv();
    const at = new Date(NOW.getTime() - 60_000).toISOString();
    await env.DB.prepare("INSERT INTO feedback (created_at, message, ip_hash) VALUES (?, ?, 'h')").bind(at, "x".repeat(DAILY_CHARS)).run();
    expect((await send(env, { message: "late" })).status).toBe(503);
  });

  it("refuses a streamed body past the limit without a length header", async () => {
    const big = new TextEncoder().encode(JSON.stringify({ message: "x", transcript: "y".repeat(LIMITS.body) }));
    const body = new ReadableStream({ start(c) { for (let i = 0; i < big.length; i += 65536) c.enqueue(big.slice(i, i + 65536)); c.close(); } });
    const res = await worker.fetch(
      new Request("https://amd-gaia.ai/api/feedback", { method: "POST", headers: { "content-type": "application/json", "cf-connecting-ip": "203.0.113.9" }, body, duplex: "half" } as RequestInit),
      prodEnv() as never,
    );
    expect(res.status).toBe(413);
  });

  it("pauses for everyone past the daily total", async () => {
    const env = prodEnv();
    const at = new Date(NOW.getTime() - 60_000).toISOString();
    await env.DB.batch(Array.from({ length: RATE.perDay }, (_, i) => env.DB.prepare("INSERT INTO feedback (created_at, message, ip_hash) VALUES (?, ?, ?)").bind(at, `x${i}`, `h${i}`)));
    expect((await send(env, { message: "late" })).status).toBe(503);
  });
});

describe("triage API (/admin/api/feedback)", () => {
  async function seeded() {
    const env = devEnv();
    await send(env, { message: "App crashes when I attach a 100% CPU PDF", kind: "bug", transcript: "user: summarize\nassistant: ...", logs: "Error shown:\nModel ran out of context", system: "PC\n- Memory: 64 GB", meta: { app_version: "0.26.0", os: "Windows" } });
    await send(env, { message: "Please add dark mode to the TUI", kind: "idea" }, {}, "198.51.100.2");
    await send(env, { message: "Buy cheap watches", email: "spam@x.io" }, {}, "198.51.100.3");
    await edit(env, 3, { status: "spam" });
    return env;
  }
  const list = async (env: object, q = "") =>
    (await admin(env, `/api/feedback?${q}`)).json() as Promise<{ items: Record<string, unknown>[]; counts: unknown[]; daily: unknown[]; oldestNewAt: string; newCount: number }>;

  it("lists open items newest first, without transcripts, flagging which have one", async () => {
    const env = await seeded();
    const r = await list(env);
    expect(r.items.map((i) => i.id)).toEqual([2, 1]);
    expect(r.items[1]).toMatchObject({ kind: "bug", has_transcript: true, has_logs: true, has_system: true, message_length: 40 });
    expect(r.items[0]).toMatchObject({ has_transcript: false, has_logs: false });
    expect(r.items[1]).not.toHaveProperty("logs");
    expect(r.items[1]).not.toHaveProperty("transcript");
    expect(r.items[1]).not.toHaveProperty("ip_hash");
    expect(r.oldestNewAt).toBe(NOW.toISOString());
    expect(r).toMatchObject({ newCount: 2 });
    expect(r.counts).toContainEqual({ status: "spam", kind: "none", n: 1 });
    expect(r.daily).not.toContainEqual(expect.objectContaining({ kind: "none" }));
  });

  it("filters by status, kind and search, treating % and _ literally", async () => {
    const env = await seeded();
    expect((await list(env, "status=spam")).items.map((i) => i.id)).toEqual([3]);
    expect((await list(env, "status=all&kind=idea")).items.map((i) => i.id)).toEqual([2]);
    expect((await list(env, "status=all&kind=none")).items.map((i) => i.id)).toEqual([3]);
    expect((await list(env, "q=100%25")).items.map((i) => i.id)).toEqual([1]);
    expect((await list(env, "q=1_0")).items).toEqual([]);
    expect((await list(env, "q=1%25%25")).items).toEqual([]);
    expect((await list(env, "status=all&q=spam%40x")).items.map((i) => i.id)).toEqual([3]);
  });

  it("refuses unknown filter values with 400", async () => {
    const env = devEnv();
    expect((await admin(env, "/api/feedback?status=closed")).status).toBe(400);
    expect((await admin(env, "/api/feedback?kind=rant")).status).toBe(400);
    expect((await admin(env, "/api/feedback?range=3")).status).toBe(400);
  });

  it("returns one item in full with how many its sender sent, never the hash", async () => {
    const env = await seeded();
    const r = (await (await admin(env, "/api/feedback/1")).json()) as Record<string, unknown>;
    expect(r).toMatchObject({ id: 1, transcript: "user: summarize\nassistant: ...", logs: "Error shown:\nModel ran out of context", system: "PC\n- Memory: 64 GB", from_sender: 1 });
    expect(r).not.toHaveProperty("ip_hash");
    expect((await admin(env, "/api/feedback/99")).status).toBe(404);
  });

  it("saves a triage edit and records who made it", async () => {
    const env = await seeded();
    const res = await edit(env, 1, { status: "triaged", note: "  repro on 0.26  ", issue_url: "https://github.com/amd/gaia/issues/42", kind: "bug" });
    expect(res.status).toBe(200);
    expect(await res.json()).toMatchObject({ status: "triaged", note: "repro on 0.26", issue_url: "https://github.com/amd/gaia/issues/42", updated_by: "dev@localhost", updated_at: NOW.toISOString() });
    expect(await (await edit(env, 1, { note: "", issue_url: "" })).json()).toMatchObject({ note: null, issue_url: null, status: "triaged" });
  });

  it("refuses an edit without the action header, from another site, or with bad values", async () => {
    const env = await seeded();
    expect((await admin(env, "/api/feedback/1", { method: "POST", body: '{"status":"triaged"}' })).status).toBe(403);
    expect((await admin(env, "/api/feedback/1", { method: "POST", headers: { "x-admin-action": "feedback", origin: "https://evil.example" }, body: '{"status":"triaged"}' })).status).toBe(403);
    expect((await edit(env, 1, { status: "closed" })).status).toBe(400);
    expect((await edit(env, 1, { issue_url: "https://evil.example/amd/gaia/issues/1" })).status).toBe(400);
    expect((await edit(env, 1, {})).status).toBe(400);
    expect((await edit(env, 99, { status: "triaged" })).status).toBe(404);
  });

  it("deletes an item for good only with its own action header", async () => {
    const env = await seeded();
    expect((await admin(env, "/api/feedback/1/delete", { method: "POST", headers: { "x-admin-action": "feedback" } })).status).toBe(403);
    expect((await admin(env, "/api/feedback/1/delete", { method: "POST", headers: { "x-admin-action": "feedback-delete" } })).status).toBe(200);
    expect((await admin(env, "/api/feedback/1")).status).toBe(404);
    expect((await admin(env, "/api/feedback/1/delete", { method: "POST", headers: { "x-admin-action": "feedback-delete" } })).status).toBe(404);
  });

  it("serves the Feedback page", async () => {
    const res = await admin(devEnv(), "/feedback");
    expect(res.status).toBe(200);
    expect(await res.text()).toContain('var REPO="amd/gaia";');
  });
});

describe("parseEdit", () => {
  it("only links issues and pull requests in this repo", () => {
    expect(parseEdit({ issue_url: "https://github.com/amd/gaia/pull/7" }, "amd/gaia")).toEqual({ issue_url: "https://github.com/amd/gaia/pull/7" });
    expect(() => parseEdit({ issue_url: "https://github.com/amdXgaia/issues/7" }, "amd/gaia")).toThrow(/issue_url/);
    expect(() => parseEdit({ issue_url: "javascript:alert(1)" }, "amd/gaia")).toThrow(/issue_url/);
  });
});

describe("removeOldTranscripts", () => {
  it("deletes transcripts past the retention window and keeps the message", async () => {
    const db = memoryD1();
    const old = new Date(NOW.getTime() - (TRANSCRIPT_DAYS + 1) * 86_400_000).toISOString();
    const recent = new Date(NOW.getTime() - 86_400_000).toISOString();
    for (const [at, msg] of [[old, "old"], [recent, "new"]]) {
      await db.prepare("INSERT INTO feedback (created_at, message, transcript, logs, ip_hash) VALUES (?, ?, 'chat', 'log', 'h')").bind(at, msg).run();
      await db.prepare("UPDATE feedback SET system = 'pc' WHERE message = ?").bind(msg).run();
    }
    expect(await removeOldTranscripts(db)).toBe(1);
    const rows = (await db.prepare("SELECT message, transcript, logs, system, transcript_removed_at FROM feedback ORDER BY id").all()).results;
    expect(rows).toEqual([
      { message: "old", transcript: null, logs: null, system: null, transcript_removed_at: NOW.toISOString() },
      { message: "new", transcript: "chat", logs: "log", system: "pc", transcript_removed_at: null },
    ]);
  });
});

// ---- Feedback ID and an install deleting its own reports ----

const ID_A = "3f2b8c1e-9d4a-4b6e-8f1a-2c3d4e5f6a7b";
const ID_B = "0a1b2c3d-4e5f-4a6b-9c8d-7e6f5a4b3c2d";
const SECRET_A = "a".repeat(20) + "_-" + "b".repeat(21);
const SECRET_B = "Z9".repeat(22);
const keyOf = (secret: string) => createHash("sha256").update(secret).digest("hex");
const forget = (env: object, body: unknown, auth: string | null = `Bearer ${SECRET_A}`, ip = "203.0.113.7", contentType = "application/json") =>
  worker.fetch(
    new Request("https://amd-gaia.ai/api/feedback/delete", {
      method: "POST",
      headers: { "content-type": contentType, "cf-connecting-ip": ip, ...(auth ? { authorization: auth } : {}) },
      body: typeof body === "string" ? body : JSON.stringify(body),
    }),
    env as never,
  );

describe("feedback ID on the intake", () => {
  it("stores the install's ID and the hash of its key, never the key", async () => {
    const env = prodEnv();
    const res = await send(env, { message: "hi", feedback_id: ID_A, feedback_key: keyOf(SECRET_A) });
    expect(res.status).toBe(201);
    const row = await env.DB.prepare("SELECT feedback_id, key_hash FROM feedback").first<Record<string, string>>();
    expect(row).toEqual({ feedback_id: ID_A, key_hash: keyOf(SECRET_A) });
    expect(JSON.stringify(row)).not.toContain(SECRET_A);
  });

  it.each([
    [{ message: "x", feedback_id: ID_A }, /go together/],
    [{ message: "x", feedback_key: keyOf(SECRET_A) }, /go together/],
    [{ message: "x", feedback_id: ID_A.toUpperCase(), feedback_key: keyOf(SECRET_A) }, /UUIDv4/],
    [{ message: "x", feedback_id: "3f2b8c1e-9d4a-1b6e-8f1a-2c3d4e5f6a7b", feedback_key: keyOf(SECRET_A) }, /UUIDv4/],
    [{ message: "x", feedback_id: "<script>", feedback_key: keyOf(SECRET_A) }, /UUIDv4/],
    [{ message: "x", feedback_id: ID_A, feedback_key: SECRET_A }, /64 lowercase hex/],
    [{ message: "x", feedback_id: 5, feedback_key: keyOf(SECRET_A) }, /UUIDv4/],
  ])("refuses %j", (body, msg) => {
    expect(() => parseSubmission(body)).toThrow(msg);
  });

  it("answers a half-sent ID with 400 and the reason", async () => {
    const res = await send(prodEnv(), { message: "x", feedback_id: ID_A });
    expect(res.status).toBe(400);
    expect(((await res.json()) as { error: string }).error).toMatch(/feedback_id and feedback_key/);
  });
});

describe("POST /api/feedback/delete (public)", () => {
  async function seeded() {
    const env = devEnv();
    await send(env, { message: "a1", feedback_id: ID_A, feedback_key: keyOf(SECRET_A) });
    await send(env, { message: "a2", feedback_id: ID_A, feedback_key: keyOf(SECRET_A) }, {}, "198.51.100.4");
    await send(env, { message: "b1", feedback_id: ID_B, feedback_key: keyOf(SECRET_B) });
    // Someone who learned ID_A sends under it with their own key: it must neither block nor ride the owner's delete.
    await send(env, { message: "spoof", feedback_id: ID_A, feedback_key: keyOf(SECRET_B) }, {}, "198.51.100.5");
    await send(env, { message: "no id" });
    return env;
  }
  const messages = async (env: { DB: D1Database }) =>
    (await env.DB.prepare("SELECT message FROM feedback ORDER BY id").all<{ message: string }>()).results.map((r) => r.message);

  it("deletes every report under the ID that the key matches, and the dashboard stops showing them", async () => {
    const env = await seeded();
    const res = await forget(env, { feedback_id: ID_A });
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ deleted: 2 });
    expect(await messages(env)).toEqual(["b1", "spoof", "no id"]);
    const list = (await (await admin(env, `/api/feedback?status=all&sender=${ID_A}`)).json()) as { items: { message: string }[] };
    expect(list.items.map((i) => i.message)).toEqual(["spoof"]);
    expect((await admin(env, "/api/feedback/1")).status).toBe(404);
  });

  it("answers a wrong key exactly like an unknown ID, and deletes nothing", async () => {
    const env = await seeded();
    const wrong = await forget(env, { feedback_id: ID_B }, `Bearer ${SECRET_A}`);
    const unknown = await forget(env, { feedback_id: "11111111-2222-4333-8444-555555555555" });
    expect(wrong.status).toBe(200);
    expect(unknown.status).toBe(200);
    expect(await wrong.text()).toBe(await unknown.text());
    expect(await messages(env)).toEqual(["a1", "a2", "b1", "spoof", "no id"]);
  });

  it("leaves another install's reports alone", async () => {
    const env = await seeded();
    expect(await (await forget(env, { feedback_id: ID_B }, `Bearer ${SECRET_B}`)).json()).toEqual({ deleted: 1 });
    expect(await messages(env)).toEqual(["a1", "a2", "spoof", "no id"]);
  });

  it.each([
    [null],
    ["Bearer"],
    ["Bearer short"],
    ["Basic " + SECRET_A],
    [`Bearer ${SECRET_A} extra`],
    [`Bearer ${"x".repeat(129)}`],
    [`Bearer ${"a".repeat(40)}%`],
  ])("refuses authorization %j with 401", async (auth) => {
    const env = await seeded();
    const res = await forget(env, { feedback_id: ID_A }, auth);
    expect(res.status).toBe(401);
    expect(((await res.json()) as { error: string }).error).toMatch(/Bearer/);
    expect(await messages(env)).toHaveLength(5);
  });

  it.each([[{}], [{ feedback_id: "nope" }], [{ feedback_id: ID_A, extra: 1 }], [[ID_A]], ["{not json"]])("refuses body %j with 400", async (body) => {
    expect((await forget(await seeded(), body)).status).toBe(400);
  });

  it("refuses a non-JSON request, another method, a body past a few KB, and an unconfigured server", async () => {
    const env = await seeded();
    expect((await forget(env, { feedback_id: ID_A }, `Bearer ${SECRET_A}`, "203.0.113.7", "text/plain")).status).toBe(415);
    expect((await worker.fetch(new Request("https://amd-gaia.ai/api/feedback/delete"), env as never)).status).toBe(405);
    expect((await forget(env, JSON.stringify({ feedback_id: ID_A, pad: "x".repeat(5000) }))).status).toBe(413);
    expect((await forget({ ...env, FEEDBACK_SALT: "" }, { feedback_id: ID_A })).status).toBe(503);
    expect(await messages(env)).toHaveLength(5);
  });

  it("is outside Access, like the intake", async () => {
    expect((await forget(prodEnv(), { feedback_id: ID_A })).status).toBe(200);
  });

  it("rate-limits one address, with Retry-After, without blocking anyone else", async () => {
    const env = await seeded();
    for (let i = 0; i < DELETE_RATE; i++) expect((await forget(env, { feedback_id: ID_B })).status).toBe(200);
    const limited = await forget(env, { feedback_id: ID_A });
    expect(limited.status).toBe(429);
    expect(limited.headers.get("retry-after")).toBe("600");
    expect(await messages(env)).toHaveLength(5);
    expect((await forget(env, { feedback_id: ID_A }, `Bearer ${SECRET_A}`, "198.51.100.9")).status).toBe(200);
  });

  it("never deletes reports sent without a key", async () => {
    const env = devEnv();
    await env.DB.prepare("INSERT INTO feedback (created_at, message, ip_hash, feedback_id) VALUES (?, 'old app', 'h', ?)").bind(NOW.toISOString(), ID_A).run();
    expect(await (await forget(env, { feedback_id: ID_A })).json()).toEqual({ deleted: 0 });
  });

  it("forgets rate-limit records after a day", async () => {
    const env = devEnv();
    const ins = env.DB.prepare("INSERT INTO feedback_deletions (ip_hash, created_at) VALUES ('h', ?)");
    await ins.bind(new Date(NOW.getTime() - 2 * 86_400_000).toISOString()).run();
    await ins.bind(NOW.toISOString()).run();
    await pruneDeletionLog(env.DB, NOW);
    expect((await env.DB.prepare("SELECT COUNT(*) AS n FROM feedback_deletions").first<{ n: number }>())!.n).toBe(1);
  });

  it("compares keys by value, refusing a different length", () => {
    expect(timingSafeEqual("abc", "abc")).toBe(true);
    expect(timingSafeEqual("abc", "abd")).toBe(false);
    expect(timingSafeEqual("abc", "abcd")).toBe(false);
  });
});

describe("feedback ID on the triage API", () => {
  async function seeded() {
    const env = devEnv();
    await send(env, { message: "a1", feedback_id: ID_A, feedback_key: keyOf(SECRET_A) });
    await send(env, { message: "a2", feedback_id: ID_A, feedback_key: keyOf(SECRET_A) });
    await send(env, { message: "b1", feedback_id: ID_B, feedback_key: keyOf(SECRET_B) });
    await send(env, { message: "none" });
    return env;
  }

  it("lists each row's ID and filters by sender; search finds an ID too", async () => {
    const env = await seeded();
    const all = (await (await admin(env, "/api/feedback")).json()) as { items: Record<string, unknown>[] };
    expect(all.items.map((i) => i.feedback_id)).toEqual([null, ID_B, ID_A, ID_A]);
    expect(all.items[0]).not.toHaveProperty("key_hash");
    const byA = (await (await admin(env, `/api/feedback?sender=${ID_A}`)).json()) as { items: { message: string }[] };
    expect(byA.items.map((i) => i.message)).toEqual(["a2", "a1"]);
    const q = (await (await admin(env, `/api/feedback?q=${ID_B.slice(0, 8)}`)).json()) as { items: { message: string }[] };
    expect(q.items.map((i) => i.message)).toEqual(["b1"]);
  });

  it("refuses a sender filter that is not an ID", async () => {
    const env = await seeded();
    expect((await admin(env, "/api/feedback?sender=%3Cscript%3E")).status).toBe(400);
    expect((await admin(env, `/api/feedback?sender=${ID_A.toUpperCase()}`)).status).toBe(400);
  });

  it("shows one item's ID and how many that install sent, never the key hash or address hash", async () => {
    const env = await seeded();
    const r = (await (await admin(env, "/api/feedback/1")).json()) as Record<string, unknown>;
    expect(r).toMatchObject({ feedback_id: ID_A, from_id: 2 });
    expect(r).not.toHaveProperty("key_hash");
    expect(r).not.toHaveProperty("ip_hash");
    expect(JSON.stringify(r)).not.toContain(keyOf(SECRET_A));
    expect(await (await admin(env, "/api/feedback/4")).json()).toMatchObject({ feedback_id: null, from_id: 0 });
  });
});

describe("adversarial intake", () => {
  it("refuses a message one character past the limit, and takes RTL and emoji counted by code point", async () => {
    const env = prodEnv();
    expect((await send(env, { message: "x".repeat(LIMITS.message + 1) })).status).toBe(400);
    const mixed = "مرحبا 👋 שלום ".repeat(50);
    expect((await send(env, { message: mixed })).status).toBe(201);
    const row = await env.DB.prepare("SELECT message FROM feedback").first<{ message: string }>();
    expect(row!.message).toBe(mixed.trim());
  });

  it("strips binary control characters and stores markup as plain text", async () => {
    const env = prodEnv();
    const res = await send(env, { message: "a\u0000b\u0007c\u001b[31m\u009b<img src=x onerror=alert(1)>\"><script>alert(1)</script>" });
    expect(res.status).toBe(201);
    const row = await env.DB.prepare("SELECT message FROM feedback").first<{ message: string }>();
    expect(row!.message).toBe("abc[31m<img src=x onerror=alert(1)>\"><script>alert(1)</script>");
  });
});
