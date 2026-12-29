// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Feedback sent from the GAIA apps: the public intake (POST amd-gaia.ai/api/feedback)
 * and the storage the /admin/feedback triage page reads and edits.
 *
 * The intake is the one route of this Worker outside Cloudflare Access, so it trusts
 * nothing: a JSON-only body (a browser cannot send one cross-site without a preflight
 * this route never answers), hard size limits, files checked by their content, and
 * per-sender and global rate limits.
 * Nothing stored with a report says who sent it: the HMAC of the sender's address that
 * the rate limit counts sits in its own table and is dropped after a day.
 */

import { rangeDays } from "./api";
import { isLocalhost } from "./auth";
import { parseFiles, type SentFile } from "./feedbackfiles";

export const KINDS = ["bug", "idea", "comment"] as const;
export type Kind = (typeof KINDS)[number];
export const STATUSES = ["new", "triaged", "resolved", "wontfix", "spam"] as const;
export type Status = (typeof STATUSES)[number];
/** Statuses that still need someone: the triage page's default view. */
export const OPEN_STATUSES: readonly Status[] = ["new", "triaged"];

export const LIMITS = {
  /** Whole request body, UTF-8 bytes: room for the chat and logs in any script, plus the files as base64. */
  body: 5_600_000,
  message: 5000,
  email: 254,
  meta: 200,
  /** Characters; the app trims a long chat to its last turns before sending. */
  transcript: 200_000,
  /** Characters: the error the user reported, then the newest lines of GAIA's logs. */
  logs: 100_000,
  /** Characters: this PC's specs and GAIA's settings, when the user ticks it. */
  system: 20_000,
  note: 4000,
} as const;

/** A sender may send this many in 10 minutes and in a day; everyone together this many a day. */
export const RATE = { perSender10Min: 5, perSenderDay: 30, perDay: 2000 } as const;
/** Characters of text plus bytes of files stored in a day: for one sender, and for everyone together. Words alone are still taken past either. */
export const DAILY_SIZE = { perSender: 8_000_000, everyone: 60_000_000 } as const;

/** Attachments and the reply address are deleted this many days after they arrive; the message stays. */
export const TRANSCRIPT_DAYS = 90;

export const META_FIELDS = ["app_version", "os", "model", "harness", "surface"] as const;
type MetaField = (typeof META_FIELDS)[number];

export interface Submission {
  kind: Kind | null;
  message: string;
  email: string | null;
  transcript: string | null;
  logs: string | null;
  system: string | null;
  files: SentFile[];
  meta: Record<MetaField, string | null>;
}

export class FeedbackError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly retryAfter?: number,
  ) {
    super(message);
  }
}

const TOP_FIELDS = ["message", "kind", "email", "transcript", "logs", "system", "files", "meta"];
const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
// NUL and the C0/C1 controls other than tab and newlines never belong in feedback text.
const CONTROLS = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f]/g;

const bad = (msg: string) => new FeedbackError(msg, 400);

function optionalText(v: unknown, field: string, max: number): string | null {
  if (v === undefined || v === null) return null;
  if (typeof v !== "string") throw bad(`${field} must be a string.`);
  const s = v.replace(CONTROLS, "").trim();
  // Code points, as Python's len() counts them: an emoji is one character, not two.
  const n = [...s].length;
  if (n > max) throw bad(`${field} is ${n} characters; the most accepted is ${max}.`);
  return s || null;
}

/** Validates a submission; throws a 400 FeedbackError naming the first thing wrong. */
export function parseSubmission(raw: unknown): Submission {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) throw bad("Send a JSON object: {\"message\": \"...\"}.");
  const body = raw as Record<string, unknown>;
  const unknown = Object.keys(body).filter((k) => !TOP_FIELDS.includes(k));
  if (unknown.length) throw bad(`Unknown field(s): ${unknown.join(", ")}. Accepted: ${TOP_FIELDS.join(", ")}.`);

  const message = optionalText(body.message, "message", LIMITS.message);
  if (!message) throw bad("message is required: say what happened or what you would like.");

  let kind: Kind | null = null;
  if (body.kind !== undefined && body.kind !== null) {
    if (!KINDS.includes(body.kind as Kind)) throw bad(`kind must be one of ${KINDS.join(", ")}.`);
    kind = body.kind as Kind;
  }

  const email = optionalText(body.email, "email", LIMITS.email);
  if (email && !EMAIL.test(email)) throw bad("email does not look like an email address.");

  const transcript = optionalText(body.transcript, "transcript", LIMITS.transcript);
  const logs = optionalText(body.logs, "logs", LIMITS.logs);
  const system = optionalText(body.system, "system", LIMITS.system);
  let files: SentFile[];
  try {
    files = parseFiles(body.files);
  } catch (e) {
    throw bad((e as Error).message);
  }

  const meta = Object.fromEntries(META_FIELDS.map((f) => [f, null])) as Record<MetaField, string | null>;
  if (body.meta !== undefined && body.meta !== null) {
    if (typeof body.meta !== "object" || Array.isArray(body.meta)) throw bad("meta must be an object.");
    const m = body.meta as Record<string, unknown>;
    const extra = Object.keys(m).filter((k) => !(META_FIELDS as readonly string[]).includes(k));
    if (extra.length) throw bad(`Unknown meta field(s): ${extra.join(", ")}. Accepted: ${META_FIELDS.join(", ")}.`);
    for (const f of META_FIELDS) meta[f] = optionalText(m[f], `meta.${f}`, LIMITS.meta);
  }
  return { kind, message, email, transcript, logs, system, files, meta };
}

/** Who a sender is for rate limits: an IPv4 address, or an IPv6 address's /64 network (one machine can hold all of it). */
export function senderKey(ip: string): string {
  if (!ip.includes(":")) return ip;
  const [head = "", tail = ""] = ip.toLowerCase().split("::");
  const left = head ? head.split(":") : [];
  const right = tail ? tail.split(":") : [];
  const groups = ip.includes("::") ? [...left, ...Array(Math.max(0, 8 - left.length - right.length)).fill("0"), ...right] : left;
  return groups.slice(0, 4).map((g) => g.replace(/^0+(?=.)/, "")).join(":") + "::/64";
}

/** An HMAC under the server's secret: enough to spot a repeat, not to recover the text. */
export async function keyedHash(text: string, salt: string): Promise<string> {
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(salt), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(text)));
  return [...sig.slice(0, 16)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

const DAY_MS = 86_400_000;
/** Rate-limit times are rounded down to this, so one never matches the moment a report arrived. */
const RATE_STEP_MS = 5 * 60_000;
const rateTime = (ms: number) => new Date(Math.floor(ms / RATE_STEP_MS) * RATE_STEP_MS).toISOString();

/** Rate-limit sizes are rounded up to this. */
const RATE_SIZE_STEP = 100_000;
const rateSize = (size: number) => Math.ceil(size / RATE_SIZE_STEP) * RATE_SIZE_STEP;

const textSize = (s: string | null) => (s ? [...s].length : 0);
/** What a submission adds to the database: characters of text and bytes of files. */
function submissionSize(s: Submission): number {
  return [s.message, s.transcript, s.logs, s.system].reduce((n, t) => n + textSize(t), 0) + s.files.reduce((n, f) => n + f.data.byteLength, 0);
}
/** The submission as text for the repeat check, each file by its digest. */
async function fingerprint(s: Submission): Promise<string> {
  const files = await Promise.all(
    s.files.map(async (f) => [f.name, [...new Uint8Array(await crypto.subtle.digest("SHA-256", f.data))].map((b) => b.toString(16).padStart(2, "0")).join("")]),
  );
  return JSON.stringify({ ...s, files });
}

/** Forgets who sent what: rate-limit records after a day, repeat records after an hour. */
export async function pruneSenders(db: D1Database, now = new Date()): Promise<void> {
  const before = (ms: number) => new Date(now.getTime() - ms).toISOString();
  await db.batch([
    db.prepare("DELETE FROM feedback_rate WHERE created_at < ?").bind(before(DAY_MS)),
    db.prepare("DELETE FROM feedback_repeat WHERE created_at < ?").bind(before(3_600_000)),
  ]);
}

/** Stores a submission unless a limit says no; the same submission from the same address within the hour returns the first. */
export async function storeSubmission(db: D1Database, s: Submission, address: string, salt: string, now = new Date()): Promise<{ id: number; duplicate: boolean }> {
  await pruneSenders(db, now);
  const at = (ms: number) => new Date(now.getTime() - ms).toISOString();
  const repeat = await keyedHash(`repeat\n${address}\n${await fingerprint(s)}`, salt);
  const first = await db.prepare("SELECT feedback_id AS id FROM feedback_repeat WHERE digest = ?").bind(repeat).first<{ id: number }>();
  if (first) return { id: first.id, duplicate: true };

  const everyone = await db
    .prepare(
      `SELECT COUNT(*) AS n, IFNULL(SUM(length(message) + IFNULL(length(transcript), 0) + IFNULL(length(logs), 0) + IFNULL(length(system), 0)), 0)
         + (SELECT IFNULL(SUM(size), 0) FROM feedback_files WHERE feedback_id IN (SELECT id FROM feedback WHERE created_at >= ?1)) AS size
       FROM feedback WHERE created_at >= ?1`,
    )
    .bind(at(DAY_MS))
    .first<{ n: number; size: number }>();
  if ((everyone?.n ?? 0) >= RATE.perDay) {
    console.error(JSON.stringify({ event: "feedback-daily-cap", rows: everyone?.n }));
    throw new FeedbackError("Feedback is paused for today because of unusual volume. Try again later.", 503, 3600);
  }
  const size = submissionSize(s);
  const attached = s.transcript != null || s.logs != null || s.system != null || s.files.length > 0;
  if (attached && (everyone?.size ?? 0) + size > DAILY_SIZE.everyone) {
    console.error(JSON.stringify({ event: "feedback-daily-size", size: everyone?.size }));
    throw new FeedbackError("Attachments can't be taken any more today. Send the message without them, or try again tomorrow.", 507, 3600);
  }

  // Recorded before it is counted, so a burst sent at once can't slip past the limit together.
  const sender = await keyedHash(`rate\n${address}`, salt);
  const slot = await db.prepare("INSERT INTO feedback_rate (sender, created_at, size) VALUES (?, ?, ?) RETURNING id").bind(sender, rateTime(now.getTime()), rateSize(size)).first<{ id: number }>();
  if (!slot) throw new Error("Recording the rate limit returned no row id.");
  const c = await db
    .prepare("SELECT COUNT(*) AS today, IFNULL(SUM(created_at >= ?2), 0) AS recent, SUM(size) AS size FROM feedback_rate WHERE sender = ?1 AND id <= ?3")
    .bind(sender, rateTime(now.getTime() - 10 * 60_000), slot.id)
    .first<{ today: number; recent: number; size: number }>();
  const tooFast = (c?.recent ?? 0) > RATE.perSender10Min;
  const tooMany = (c?.today ?? 0) > RATE.perSenderDay;
  const tooBig = attached && (c?.size ?? 0) > DAILY_SIZE.perSender;
  if (tooFast || tooMany || tooBig) {
    await db.prepare("DELETE FROM feedback_rate WHERE id = ?").bind(slot.id).run();
    if (tooFast) throw new FeedbackError("Too much feedback from this address in the last 10 minutes. Try again in a few minutes.", 429, 900);
    if (tooMany) throw new FeedbackError("This address has sent the most feedback accepted in a day. Try again tomorrow.", 429, 3600);
    throw new FeedbackError("This address has sent the most attachments accepted in a day. Send the message without them, or try again tomorrow.", 507, 3600);
  }

  const row = await db
    .prepare(
      `INSERT INTO feedback (created_at, kind, message, email, transcript, logs, system, ${META_FIELDS.join(", ")})
       VALUES (?, ?, ?, ?, ?, ?, ?${", ?".repeat(META_FIELDS.length)}) RETURNING id`,
    )
    .bind(now.toISOString(), s.kind, s.message, s.email, s.transcript, s.logs, s.system, ...META_FIELDS.map((f) => s.meta[f]))
    .first<{ id: number }>();
  if (!row) throw new Error("Storing feedback returned no row id.");
  if (s.files.length) {
    try {
      await db.batch(
        s.files.map((f) => db.prepare("INSERT INTO feedback_files (feedback_id, name, kind, size, data) VALUES (?, ?, ?, ?, ?)").bind(row.id, f.name, f.kind, f.data.byteLength, f.data)),
      );
    } catch (e) {
      // Whole or not at all: the sender is told it failed and sends it again.
      await db.batch([db.prepare("DELETE FROM feedback WHERE id = ?").bind(row.id), db.prepare("DELETE FROM feedback_rate WHERE id = ?").bind(slot.id)]);
      throw e;
    }
  }
  await db.prepare("INSERT OR IGNORE INTO feedback_repeat (digest, feedback_id, created_at) VALUES (?, ?, ?)").bind(repeat, row.id, now.toISOString()).run();
  return { id: row.id, duplicate: false };
}

export interface IntakeEnv {
  DB: D1Database;
  /** Secret keying the rate-limit HMACs. Without it the intake refuses everything. */
  FEEDBACK_SALT?: string;
}

const reply = (body: unknown, status: number, extra: Record<string, string> = {}): Response =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store", "x-content-type-options": "nosniff", ...extra },
  });

/** The body as text, refused as soon as it passes *max* bytes, so a body sent without a length is never read whole. */
async function readCapped(req: Request, max: number, tooBig: FeedbackError): Promise<string> {
  if (!req.body) return "";
  const reader = req.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > max) {
      await reader.cancel();
      throw tooBig;
    }
    chunks.push(value);
  }
  const all = new Uint8Array(size);
  let at = 0;
  for (const c of chunks) {
    all.set(c, at);
    at += c.byteLength;
  }
  return new TextDecoder().decode(all);
}

/** POST /api/feedback: the public intake. */
export async function handleIntake(req: Request, env: IntakeEnv, now = new Date()): Promise<Response> {
  if (req.method !== "POST") return reply({ error: "Send feedback with POST." }, 405, { allow: "POST" });
  try {
    if (!env.FEEDBACK_SALT) {
      console.error(JSON.stringify({ event: "feedback-intake-unconfigured" }));
      throw new FeedbackError("Feedback intake is not configured on the server. Please report this at https://github.com/amd/gaia/issues.", 503);
    }
    if (!(req.headers.get("content-type") ?? "").toLowerCase().startsWith("application/json")) {
      throw new FeedbackError("Send the feedback as JSON (content-type: application/json).", 415);
    }
    // Cloudflare's edge always sets it; only `wrangler dev` on this PC sends none.
    const ip = req.headers.get("cf-connecting-ip") ?? (isLocalhost(req) ? "localhost" : null);
    if (!ip) throw new FeedbackError("The request carries no client address, so it cannot be rate-limited; refused.", 400);
    const tooBig = new FeedbackError(`Feedback is at most ${LIMITS.body} bytes.`, 413);
    if (Number(req.headers.get("content-length") ?? 0) > LIMITS.body) throw tooBig;
    const text = await readCapped(req, LIMITS.body, tooBig);
    let raw: unknown;
    try {
      raw = JSON.parse(text);
    } catch {
      throw bad("The body is not valid JSON.");
    }
    const s = parseSubmission(raw);
    const { id, duplicate } = await storeSubmission(env.DB, s, senderKey(ip), env.FEEDBACK_SALT, now);
    if (!duplicate) console.log(JSON.stringify({ event: "feedback-received", id, kind: s.kind, transcript: s.transcript != null, logs: s.logs != null, system: s.system != null, files: s.files.length }));
    return reply({ id, duplicate }, duplicate ? 200 : 201);
  } catch (e) {
    if (!(e instanceof FeedbackError)) throw e;
    return reply({ error: e.message }, e.status, e.retryAfter ? { "retry-after": String(e.retryAfter) } : {});
  }
}

// ---- Triage (behind Access) ----

export interface FeedbackRow {
  id: number;
  created_at: string;
  kind: Kind | null;
  message: string;
  email: string | null;
  transcript: string | null;
  logs: string | null;
  system: string | null;
  transcript_removed_at: string | null;
  app_version: string | null;
  os: string | null;
  model: string | null;
  harness: string | null;
  surface: string | null;
  status: Status;
  note: string | null;
  issue_url: string | null;
  updated_at: string | null;
  updated_by: string | null;
}

/** An attached file as the triage page lists it; its bytes come from their own route. */
export interface FileInfo {
  id: number;
  name: string;
  kind: string;
  size: number;
}

/** Rows a list returns at most; the page says when there are more. */
export const LIST_MAX = 500;
const PREVIEW = 300;
const LIST_COLS =
  "id, created_at, kind, substr(message, 1, " + PREVIEW + ") AS message, length(message) AS message_length, email, transcript IS NOT NULL AS has_transcript, logs IS NOT NULL AS has_logs, system IS NOT NULL AS has_system, (SELECT COUNT(*) FROM feedback_files f WHERE f.feedback_id = feedback.id) AS file_count, " +
  "app_version, os, model, harness, surface, status, note, issue_url, updated_at, updated_by";

const likeEscape = (s: string) => s.replace(/[\\%_]/g, (c) => "\\" + c);

/** GET /admin/api/feedback: the rows matching the filters, plus counts for the whole range. */
export async function listFeedback(db: D1Database, url: URL, now = new Date()): Promise<unknown> {
  const since = new Date(now.getTime() - rangeDays(url.searchParams.get("range")) * 86_400_000).toISOString();
  const status = url.searchParams.get("status") || "open";
  if (status !== "open" && status !== "all" && !STATUSES.includes(status as Status)) {
    throw new RangeError(`status must be open, all, or one of ${STATUSES.join(", ")} (got "${status}").`);
  }
  const kind = url.searchParams.get("kind") || "";
  if (kind && kind !== "none" && !KINDS.includes(kind as Kind)) throw new RangeError(`kind must be none or one of ${KINDS.join(", ")} (got "${kind}").`);
  const q = (url.searchParams.get("q") ?? "").trim();
  if (q.length > 200) throw new RangeError("q is at most 200 characters.");

  const where = ["created_at >= ?"];
  const args: unknown[] = [since];
  if (status === "open") where.push(`status IN (${OPEN_STATUSES.map(() => "?").join(", ")})`), args.push(...OPEN_STATUSES);
  else if (status !== "all") where.push("status = ?"), args.push(status);
  if (kind === "none") where.push("kind IS NULL");
  else if (kind) where.push("kind = ?"), args.push(kind);
  if (q) {
    const searched = ["message", "IFNULL(email, '')", "IFNULL(note, '')", "IFNULL(app_version, '')", "IFNULL(model, '')"];
    where.push(`(${searched.map((c) => `${c} LIKE ? ESCAPE '\\'`).join(" OR ")})`);
    args.push(...searched.map(() => `%${likeEscape(q)}%`));
  }
  const items = await db
    .prepare(`SELECT ${LIST_COLS} FROM feedback WHERE ${where.join(" AND ")} ORDER BY created_at DESC, id DESC LIMIT ${LIST_MAX + 1}`)
    .bind(...args)
    .all<Record<string, unknown>>();
  const rows = items.results.map((r) => ({ ...r, has_transcript: !!r.has_transcript, has_logs: !!r.has_logs, has_system: !!r.has_system }));

  const counts = await db
    .prepare("SELECT status, IFNULL(kind, 'none') AS kind, COUNT(*) AS n FROM feedback WHERE created_at >= ? GROUP BY status, kind")
    .bind(since)
    .all<{ status: string; kind: string; n: number }>();
  const daily = await db
    .prepare("SELECT substr(created_at, 1, 10) AS day, IFNULL(kind, 'none') AS kind, COUNT(*) AS n FROM feedback WHERE created_at >= ? AND status != 'spam' GROUP BY day, kind ORDER BY day")
    .bind(since)
    .all<{ day: string; kind: string; n: number }>();
  const waiting = await db.prepare("SELECT COUNT(*) AS n, MIN(created_at) AS at FROM feedback WHERE status = 'new'").first<{ n: number; at: string | null }>();

  return {
    items: rows.slice(0, LIST_MAX),
    truncated: rows.length > LIST_MAX,
    counts: counts.results,
    daily: daily.results,
    /** Across all time: what still needs triage does not depend on the range shown. */
    newCount: waiting?.n ?? 0,
    oldestNewAt: waiting?.at ?? null,
    statuses: STATUSES,
    kinds: KINDS,
    transcriptDays: TRANSCRIPT_DAYS,
  };
}

/** One item in full, with its files listed but not read. */
export async function getFeedback(db: D1Database, id: number): Promise<(FeedbackRow & { files: FileInfo[] }) | null> {
  const row = await db.prepare("SELECT * FROM feedback WHERE id = ?").bind(id).first<FeedbackRow>();
  if (!row) return null;
  const files = await db.prepare("SELECT id, name, kind, size FROM feedback_files WHERE feedback_id = ? ORDER BY id").bind(id).all<FileInfo>();
  return { ...row, files: files.results };
}

export interface FeedbackEdit {
  status?: Status;
  kind?: Kind | null;
  note?: string | null;
  issue_url?: string | null;
}

/** Validates an edit from the triage page; throws naming the first thing wrong. */
export function parseEdit(raw: unknown, repo: string): FeedbackEdit {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) throw new Error('Send a JSON object, e.g. {"status": "triaged"}.');
  const b = raw as Record<string, unknown>;
  const allowed = ["status", "kind", "note", "issue_url"];
  const unknown = Object.keys(b).filter((k) => !allowed.includes(k));
  if (unknown.length) throw new Error(`Unknown field(s): ${unknown.join(", ")}. Accepted: ${allowed.join(", ")}.`);
  if (!Object.keys(b).length) throw new Error("Nothing to change.");
  const out: FeedbackEdit = {};
  if ("status" in b) {
    if (!STATUSES.includes(b.status as Status)) throw new Error(`status must be one of ${STATUSES.join(", ")}.`);
    out.status = b.status as Status;
  }
  if ("kind" in b) {
    if (b.kind !== null && !KINDS.includes(b.kind as Kind)) throw new Error(`kind must be null or one of ${KINDS.join(", ")}.`);
    out.kind = b.kind as Kind | null;
  }
  if ("note" in b) {
    if (b.note !== null && typeof b.note !== "string") throw new Error("note must be a string or null.");
    const note = (b.note ?? "").trim();
    if (note.length > LIMITS.note) throw new Error(`note is at most ${LIMITS.note} characters.`);
    out.note = note || null;
  }
  if ("issue_url" in b) {
    if (b.issue_url !== null && typeof b.issue_url !== "string") throw new Error("issue_url must be a string or null.");
    const u = (b.issue_url ?? "").trim();
    const re = new RegExp(`^https://github\\.com/${repo.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&")}/(issues|pull)/\\d+$`);
    if (u && !re.test(u)) throw new Error(`issue_url must be an issue or pull request link in ${repo}, e.g. https://github.com/${repo}/issues/123.`);
    out.issue_url = u || null;
  }
  return out;
}

/** Applies an edit; false when there is no such item. */
export async function updateFeedback(db: D1Database, id: number, edit: FeedbackEdit, by: string, now = new Date()): Promise<boolean> {
  const cols = Object.keys(edit) as (keyof FeedbackEdit)[];
  const res = await db
    .prepare(`UPDATE feedback SET ${cols.map((c) => `${c} = ?`).join(", ")}, updated_at = ?, updated_by = ? WHERE id = ? RETURNING id`)
    .bind(...cols.map((c) => edit[c] ?? null), now.toISOString(), by, id)
    .first<{ id: number }>();
  return res != null;
}

/** Deletes an item for good (a sender asked, or it holds something that must not be kept); false when there is none. */
export async function deleteFeedback(db: D1Database, id: number): Promise<boolean> {
  await db.prepare("DELETE FROM feedback_files WHERE feedback_id = ?").bind(id).run();
  return (await db.prepare("DELETE FROM feedback WHERE id = ? RETURNING id").bind(id).first<{ id: number }>()) != null;
}

/** Deletes chats, logs, system details, files and reply addresses older than TRANSCRIPT_DAYS; returns how many items had any. */
export async function removeOldTranscripts(db: D1Database, now = new Date()): Promise<number> {
  const cutoff = new Date(now.getTime() - TRANSCRIPT_DAYS * 86_400_000).toISOString();
  const r = await db
    .prepare("UPDATE feedback SET transcript = NULL, logs = NULL, system = NULL, email = NULL, transcript_removed_at = ? WHERE (transcript IS NOT NULL OR logs IS NOT NULL OR system IS NOT NULL OR email IS NOT NULL OR id IN (SELECT feedback_id FROM feedback_files)) AND created_at < ? RETURNING id")
    .bind(now.toISOString(), cutoff)
    .all<{ id: number }>();
  await db.prepare("DELETE FROM feedback_files WHERE feedback_id IN (SELECT id FROM feedback WHERE created_at < ?)").bind(cutoff).run();
  return r.results.length;
}
