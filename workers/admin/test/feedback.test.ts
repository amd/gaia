// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The public feedback intake and the triage API, against real SQLite.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import worker from "../src/index";
import { DAILY_SIZE, LIMITS, RATE, TRANSCRIPT_DAYS, parseEdit, parseSubmission, pruneSenders, removeOldTranscripts, senderKey } from "../src/feedback";
import { FILE_LIMITS, fileKind } from "../src/feedbackfiles";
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
const bytes = (s: string) => new TextEncoder().encode(s);
const b64 = (d: string | Uint8Array) => Buffer.from(d as Uint8Array).toString("base64");
/** Enough of each format to be known by. */
const zip = (...names: string[]) => new Uint8Array([0x50, 0x4b, 3, 4, ...bytes(names.join("\n"))]);
const SAMPLES: Record<string, Uint8Array> = {
  png: new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3]),
  jpeg: new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 0]),
  webp: new Uint8Array([...bytes("RIFF"), 0, 0, 0, 0, ...bytes("WEBPVP8 ")]),
  pdf: bytes("%PDF-1.7\n"),
  docx: zip("[Content_Types].xml", "word/document.xml"),
  pptx: zip("[Content_Types].xml", "ppt/presentation.xml"),
  xlsx: zip("[Content_Types].xml", "xl/workbook.xml"),
  text: bytes("naïve, notes\r\n\tمرحبا 👋"),
  macros: zip("[Content_Types].xml", "word/document.xml", "word/vbaProject.bin"),
  zip: zip("evil.txt"),
  exe: new Uint8Array([0x4d, 0x5a, 0x90, 0]),
  latin1: new Uint8Array([0x63, 0x61, 0x66, 0xe9]),
};
const PNG = { name: "shot.png", data: b64(SAMPLES.png!) };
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
    [{ message: "x", feedback_id: "3f2b8c1e-9d4a-4b6e-8f1a-2c3d4e5f6a7b" }, /Unknown field\(s\): feedback_id/],
    [{ message: "x", meta: { install_id: "abc" } }, /Unknown meta field\(s\): install_id/],
    [{ message: "x".repeat(LIMITS.message + 1) }, /the most accepted is 5000/],
    [[], /Send a JSON object/],
  ])("refuses %j", (body, msg) => {
    expect(() => parseSubmission(body)).toThrow(msg);
  });
});

describe("feedback upgrades", () => {
  it("keeps reports and rate records from 0015 and accepts new attachments", async () => {
    const db = memoryD1({
      after: "0015_feedback.sql",
      // Existing installations have exactly these three columns in feedback_rate.
      sql: `INSERT INTO feedback_rate VALUES (1, 'old', '2026-06-15T11:55:00.000Z');
            INSERT INTO feedback (created_at, message, note) VALUES ('2026-06-15T11:55:00.000Z', 'Earlier report', 'Reviewed');`,
    });
    const env = devEnv(db);
    expect(await db.prepare("SELECT sender, size FROM feedback_rate WHERE id = 1").first()).toEqual({ sender: "old", size: 0 });
    expect(await (await admin(env, "/api/feedback/1")).json()).toMatchObject({ message: "Earlier report", note: "Reviewed", files: [] });
    expect((await send(env, { message: "New report", files: [PNG] })).status).toBe(201);
    expect(await (await admin(env, "/api/feedback/2")).json()).toMatchObject({ files: [{ name: "shot.png" }] });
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
    // Nor anything derived from it: a report has no column that says who sent it.
    expect(Object.keys(row!).filter((k) => /ip_|hash|sender|address|_id$/.test(k))).toEqual([]);
  });

  it("forgets the rate-limit code after a day and the repeat code after an hour, never the report", async () => {
    const env = prodEnv();
    await send(env, { message: "hi" });
    const counts = async () => ({
      rate: (await env.DB.prepare("SELECT COUNT(*) AS n FROM feedback_rate").first<{ n: number }>())!.n,
      repeat: (await env.DB.prepare("SELECT COUNT(*) AS n FROM feedback_repeat").first<{ n: number }>())!.n,
      kept: (await env.DB.prepare("SELECT COUNT(*) AS n FROM feedback").first<{ n: number }>())!.n,
    });
    expect(JSON.stringify((await env.DB.prepare("SELECT * FROM feedback_rate").all()).results)).not.toContain("203.0.113.7");
    expect(await counts()).toEqual({ rate: 1, repeat: 1, kept: 1 });
    await pruneSenders(env.DB, new Date(NOW.getTime() + 2 * 3_600_000));
    expect(await counts()).toEqual({ rate: 1, repeat: 0, kept: 1 });
    await pruneSenders(env.DB, new Date(NOW.getTime() + 25 * 3_600_000));
    expect(await counts()).toEqual({ rate: 0, repeat: 0, kept: 1 });
  });

  it("holds the limit when a burst arrives at once", async () => {
    const env = prodEnv();
    const all = await Promise.all(Array.from({ length: RATE.perSender10Min * 3 }, (_, i) => send(env, { message: `burst ${i}` })));
    expect(all.filter((x) => x.status === 201)).toHaveLength(RATE.perSender10Min);
    expect(all.filter((x) => x.status === 429)).toHaveLength(RATE.perSender10Min * 2);
  });

  it("keeps the same words from two people as two reports", async () => {
    const env = prodEnv();
    expect((await send(env, { message: "It froze" })).status).toBe(201);
    expect((await send(env, { message: "It froze" }, {}, "198.51.100.1")).status).toBe(201);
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
    expect(limited.headers.get("retry-after")).toBe("900");
    expect((await send(env, { message: "someone else" }, {}, "198.51.100.1")).status).toBe(201);
  });

  it("caps a sender per day", async () => {
    const env = prodEnv();
    const stmt = env.DB.prepare("INSERT INTO feedback_rate (sender, created_at) VALUES ((SELECT sender FROM feedback_rate LIMIT 1), ?)");
    await send(env, { message: "first" });
    for (let i = 1; i < RATE.perSenderDay; i++) await stmt.bind(new Date(NOW.getTime() - 3600_000).toISOString()).run();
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

  it("still takes words alone once a day's stored size is reached, and says attachments can't go", async () => {
    const env = prodEnv();
    const at = new Date(NOW.getTime() - 60_000).toISOString();
    await env.DB.prepare("INSERT INTO feedback (created_at, message) VALUES (?, ?)").bind(at, "x".repeat(DAILY_SIZE.everyone)).run();
    const refused = await send(env, { message: "late", logs: "Error shown:\nBoom" });
    expect(refused.status).toBe(507);
    expect(((await refused.json()) as { error: string }).error).toMatch(/without them/);
    expect((await send(env, { message: "late", files: [PNG] })).status).toBe(507);
    expect((await send(env, { message: "late" })).status).toBe(201);
  });

  it("holds one sender to a daily size, and takes their words and everyone else's attachments", async () => {
    const env = prodEnv();
    await send(env, { message: "first" });
    await env.DB.prepare("UPDATE feedback_rate SET size = ?").bind(DAILY_SIZE.perSender).run();
    expect((await send(env, { message: "more", logs: "log" })).status).toBe(507);
    expect((await send(env, { message: "more" })).status).toBe(201);
    expect((await send(env, { message: "more", logs: "log" }, {}, "198.51.100.1")).status).toBe(201);
  });

  it("stores rate-limit times and sizes in coarse steps", async () => {
    vi.setSystemTime(new Date("2026-06-15T12:03:21.456Z"));
    const env = prodEnv();
    await send(env, { message: "hi" });
    expect(await env.DB.prepare("SELECT created_at, size FROM feedback_rate").first()).toEqual({ created_at: "2026-06-15T12:00:00.000Z", size: 100_000 });
    expect(await env.DB.prepare("SELECT created_at FROM feedback").first()).toEqual({ created_at: "2026-06-15T12:03:21.456Z" });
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
    await env.DB.batch(Array.from({ length: RATE.perDay }, (_, i) => env.DB.prepare("INSERT INTO feedback (created_at, message) VALUES (?, ?)").bind(at, `x${i}`)));
    expect((await send(env, { message: "late" })).status).toBe(503);
  });
});

describe("files", () => {
  it("knows each accepted type by its content, and nothing else", () => {
    const kinds = Object.fromEntries(Object.entries(SAMPLES).map(([k, d]) => [k, fileKind(d)]));
    expect(kinds).toEqual({ png: "png", jpeg: "jpeg", webp: "webp", pdf: "pdf", docx: "docx", pptx: "pptx", xlsx: "xlsx", text: "text", macros: null, zip: null, exe: null, latin1: null });
  });

  it.each([
    [{ name: "a.svg", data: b64("<svg xmlns='http://www.w3.org/2000/svg'/>") }, /not a file type/],
    [{ name: "a.html", data: b64("<script>alert(1)</script>") }, /not a file type/],
    [{ name: "a.png", data: b64("not a picture") }, /doesn't match its name/],
    [{ name: "run.exe", data: b64(SAMPLES.png!) }, /doesn't match its name/],
    [{ name: "../a.png", data: b64(SAMPLES.png!) }, /plain file name/],
    [{ name: "gnp.\u202efdp.pdf", data: b64(SAMPLES.pdf!) }, /plain file name/],
    [{ name: "a.png", data: "***" }, /not valid base64/],
    [{ name: "a.png", data: "" }, /not valid base64/],
    [{ name: "a.png", data: b64(SAMPLES.png!), type: "image/png" }, /Unknown field\(s\) in files\[0\]: type/],
  ])("refuses %j", (file, why) => {
    expect(() => parseSubmission({ message: "x", files: [file] })).toThrow(why);
  });

  it("refuses too many files, one too large, and too much together", () => {
    expect(() => parseSubmission({ message: "x", files: [{ name: "a.txt", data: b64("x".repeat(FILE_LIMITS.each + 1)) }] })).toThrow(/over 1500000 bytes/);
    expect(() => parseSubmission({ message: "x", files: Array(FILE_LIMITS.count + 1).fill(PNG) })).toThrow(/At most 4 files/);
    const big = { name: "a.txt", data: b64("x".repeat(FILE_LIMITS.each)) };
    expect(() => parseSubmission({ message: "x", files: [big, big, PNG] })).toThrow(/together/);
  });

  it("takes the largest report the app can build", async () => {
    const big = { name: "a.txt", data: b64("x".repeat(FILE_LIMITS.each)) };
    const res = await send(prodEnv(), { message: "x", transcript: "ع".repeat(LIMITS.transcript), logs: "ل".repeat(LIMITS.logs), files: [big, { ...big, name: "b.txt" }] });
    expect(res.status).toBe(201);
  });

  it("stores files, serves images to look at and documents only to save, and only behind Access", async () => {
    const env = devEnv();
    expect((await send(env, { message: "see these", files: [PNG, { name: 'plan "v2".pdf', data: b64(SAMPLES.pdf!) }] })).status).toBe(201);
    const item = (await (await admin(env, "/api/feedback/1")).json()) as { files: { id: number; name: string; kind: string; size: number }[] };
    expect(item.files).toEqual([
      { id: 1, name: "shot.png", kind: "png", size: SAMPLES.png!.length },
      { id: 2, name: 'plan "v2".pdf', kind: "pdf", size: SAMPLES.pdf!.length },
    ]);
    const image = await admin(env, "/api/feedback/1/files/1");
    expect(Object.fromEntries(image.headers)).toMatchObject({
      "content-type": "image/png",
      "content-disposition": 'inline; filename="feedback-1-1.png"',
      "content-security-policy": "default-src 'none'; sandbox",
      "x-content-type-options": "nosniff",
      "cache-control": "no-store",
    });
    expect(new Uint8Array(await image.arrayBuffer())).toEqual(SAMPLES.png);
    const doc = await admin(env, "/api/feedback/1/files/2");
    expect(doc.headers.get("content-type")).toBe("application/octet-stream");
    expect(doc.headers.get("content-disposition")).toBe('attachment; filename="feedback-1-2.pdf"');
    expect((await admin(env, "/api/feedback/2/files/1")).status).toBe(404);
    expect((await worker.fetch(new Request("https://amd-gaia.ai/admin/api/feedback/1/files/1"), prodEnv(env.DB) as never)).status).toBe(401);
    expect(((await (await admin(env, "/api/feedback")).json()) as { items: object[] }).items[0]).toMatchObject({ file_count: 2 });
  });

  it("spots a repeat by its files too", async () => {
    const env = prodEnv();
    expect((await send(env, { message: "same", files: [PNG] })).status).toBe(201);
    expect((await send(env, { message: "same", files: [PNG] })).status).toBe(200);
    expect((await send(env, { message: "same", files: [{ name: "shot.png", data: b64(new Uint8Array([...SAMPLES.png!, 1])) }] })).status).toBe(201);
  });

  it("deletes files with their report, and 90 days after they arrived", async () => {
    const env = devEnv();
    const left = async () => (await env.DB.prepare("SELECT COUNT(*) AS n FROM feedback_files").first<{ n: number }>())!.n;
    await send(env, { message: "one", files: [PNG] });
    await send(env, { message: "two", files: [PNG] });
    await admin(env, "/api/feedback/1/delete", { method: "POST", headers: { "x-admin-action": "feedback-delete" } });
    expect(await left()).toBe(1);
    expect(await removeOldTranscripts(env.DB, new Date(NOW.getTime() + (TRANSCRIPT_DAYS - 1) * 86_400_000))).toBe(0);
    expect(await left()).toBe(1);
    expect(await removeOldTranscripts(env.DB, new Date(NOW.getTime() + (TRANSCRIPT_DAYS + 1) * 86_400_000))).toBe(1);
    expect(await left()).toBe(0);
    expect(await (await admin(env, "/api/feedback/2")).json()).toMatchObject({ message: "two", files: [] });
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

  it("returns one item in full", async () => {
    const env = await seeded();
    const r = (await (await admin(env, "/api/feedback/1")).json()) as Record<string, unknown>;
    expect(r).toMatchObject({ id: 1, transcript: "user: summarize\nassistant: ...", logs: "Error shown:\nModel ran out of context", system: "PC\n- Memory: 64 GB" });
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
      await db.prepare("INSERT INTO feedback (created_at, message, email, transcript, logs) VALUES (?, ?, 'a@b.co', 'chat', 'log')").bind(at, msg).run();
      await db.prepare("UPDATE feedback SET system = 'pc' WHERE message = ?").bind(msg).run();
    }
    expect(await removeOldTranscripts(db)).toBe(1);
    const rows = (await db.prepare("SELECT message, email, transcript, logs, system, transcript_removed_at FROM feedback ORDER BY id").all()).results;
    expect(rows).toEqual([
      { message: "old", email: null, transcript: null, logs: null, system: null, transcript_removed_at: NOW.toISOString() },
      { message: "new", email: "a@b.co", transcript: "chat", logs: "log", system: "pc", transcript_removed_at: null },
    ]);
  });
});

describe("adversarial intake", () => {
  it("has no other public route", async () => {
    const res = await worker.fetch(new Request("https://amd-gaia.ai/api/feedback/delete", { method: "POST" }), prodEnv() as never);
    expect(res.status).toBe(404);
  });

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
