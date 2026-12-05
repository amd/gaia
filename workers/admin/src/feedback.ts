// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Feedback sent from the GAIA apps: the public intake (POST amd-gaia.ai/api/feedback)
 * and the storage the /admin/feedback triage page reads and edits.
 *
 * The intake is the one route of this Worker outside Cloudflare Access, so it trusts
 * nothing: a JSON-only body (a browser cannot send one cross-site without a preflight
 * this route never answers), hard size limits, and per-sender and global rate limits
 * keyed on an HMAC of the sender's address.
 */

import { rangeDays } from "./api";
import { isLocalhost } from "./auth";

export const KINDS = ["bug", "idea", "comment"] as const;
export type Kind = (typeof KINDS)[number];
export const STATUSES = ["new", "triaged", "resolved", "wontfix", "spam"] as const;
export type Status = (typeof STATUSES)[number];
/** Statuses that still need someone: the triage page's default view. */
export const OPEN_STATUSES: readonly Status[] = ["new", "triaged"];

export const LIMITS = {
  /** Whole request body, UTF-8 bytes: room for the chat and logs in any script. */
  body: 1_500_000,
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
/** Characters stored across everyone in a day, so a flood cannot fill the database. */
export const DAILY_CHARS = 30_000_000;

/** Transcripts are deleted this many days after they arrive; the message stays. */
export const TRANSCRIPT_DAYS = 90;

export const META_FIELDS = ["app_version", "os", "arch", "model", "harness", "surface", "locale"] as const;
type MetaField = (typeof META_FIELDS)[number];

export interface Submission {
  kind: Kind | null;
  message: string;
  email: string | null;
  transcript: string | null;
  logs: string | null;
  system: string | null;
  meta: Record<MetaField, string | null>;
  /** A random per-install ID, so one install's reports can be grouped. */
  feedback_id: string | null;
  /** SHA-256 (hex) of a secret only the sender's PC holds; lets that install delete its reports. */
  key_hash: string | null;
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

const TOP_FIELDS = ["message", "kind", "email", "transcript", "logs", "system", "meta", "feedback_id", "feedback_key"];
/** A lowercase UUIDv4: the only shape a feedback ID takes. */
export const FEEDBACK_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const KEY_HASH = /^[0-9a-f]{64}$/;
/** The local secret a self-delete presents as its bearer token. */
const SECRET = /^[A-Za-z0-9_-]{32,128}$/;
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

  const meta = Object.fromEntries(META_FIELDS.map((f) => [f, null])) as Record<MetaField, string | null>;
  if (body.meta !== undefined && body.meta !== null) {
    if (typeof body.meta !== "object" || Array.isArray(body.meta)) throw bad("meta must be an object.");
    const m = body.meta as Record<string, unknown>;
    const extra = Object.keys(m).filter((k) => !(META_FIELDS as readonly string[]).includes(k));
    if (extra.length) throw bad(`Unknown meta field(s): ${extra.join(", ")}. Accepted: ${META_FIELDS.join(", ")}.`);
    for (const f of META_FIELDS) meta[f] = optionalText(m[f], `meta.${f}`, LIMITS.meta);
  }
  const hasId = body.feedback_id !== undefined && body.feedback_id !== null;
  const hasKey = body.feedback_key !== undefined && body.feedback_key !== null;
  if (hasId !== hasKey) throw bad("feedback_id and feedback_key go together: send both or neither.");
  if (hasId && (typeof body.feedback_id !== "string" || !FEEDBACK_ID.test(body.feedback_id))) throw bad("feedback_id must be a lowercase UUIDv4.");
  if (hasKey && (typeof body.feedback_key !== "string" || !KEY_HASH.test(body.feedback_key))) throw bad("feedback_key must be 64 lowercase hex characters (a SHA-256).");
  return { kind, message, email, transcript, logs, system, meta, feedback_id: hasId ? (body.feedback_id as string) : null, key_hash: hasKey ? (body.feedback_key as string) : null };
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

/** An HMAC of the sender's key: enough to count repeats, not to recover the address. */
export async function senderHash(ip: string, salt: string): Promise<string> {
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(salt), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(ip)));
  return [...sig.slice(0, 16)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** Stores a submission unless a limit says no; a repeat of the same text from the same sender within the hour returns the first. */
export async function storeSubmission(db: D1Database, s: Submission, sender: string, now = new Date()): Promise<{ id: number; duplicate: boolean }> {
  const at = (ms: number) => new Date(now.getTime() - ms).toISOString();
  const c = await db
    .prepare(
      `SELECT
         (SELECT COUNT(*) FROM feedback WHERE ip_hash = ?1 AND created_at >= ?2) AS recent,
         (SELECT COUNT(*) FROM feedback WHERE ip_hash = ?1 AND created_at >= ?3) AS today,
         (SELECT COUNT(*) FROM feedback WHERE created_at >= ?3) AS everyone,
         (SELECT IFNULL(SUM(length(message) + IFNULL(length(transcript), 0) + IFNULL(length(logs), 0) + IFNULL(length(system), 0)), 0) FROM feedback WHERE created_at >= ?3) AS chars,
         (SELECT id FROM feedback WHERE ip_hash = ?1 AND message = ?4 AND created_at >= ?5
            AND IFNULL(transcript, '') = ?6 AND IFNULL(logs, '') = ?7 AND IFNULL(system, '') = ?8 ORDER BY id DESC LIMIT 1) AS dup`,
    )
    .bind(sender, at(10 * 60_000), at(86_400_000), s.message, at(3_600_000), s.transcript ?? "", s.logs ?? "", s.system ?? "")
    .first<{ recent: number; today: number; everyone: number; chars: number; dup: number | null }>();
  if (c?.dup != null) return { id: c.dup, duplicate: true };
  if ((c?.recent ?? 0) >= RATE.perSender10Min) throw new FeedbackError("Too much feedback from this address in the last 10 minutes. Try again in a few minutes.", 429, 600);
  if ((c?.today ?? 0) >= RATE.perSenderDay) throw new FeedbackError("This address has sent the most feedback accepted in a day. Try again tomorrow.", 429, 3600);
  if ((c?.everyone ?? 0) >= RATE.perDay || (c?.chars ?? 0) >= DAILY_CHARS) {
    console.error(JSON.stringify({ event: "feedback-daily-cap", rows: c?.everyone, chars: c?.chars }));
    throw new FeedbackError("Feedback is paused for today because of unusual volume. Try again later.", 503, 3600);
  }

  const row = await db
    .prepare(
      `INSERT INTO feedback (created_at, kind, message, email, transcript, logs, system, app_version, os, arch, model, harness, surface, locale, ip_hash, feedback_id, key_hash)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id`,
    )
    .bind(now.toISOString(), s.kind, s.message, s.email, s.transcript, s.logs, s.system, ...META_FIELDS.map((f) => s.meta[f]), sender, s.feedback_id, s.key_hash)
    .first<{ id: number }>();
  if (!row) throw new Error("Storing feedback returned no row id.");
  return { id: row.id, duplicate: false };
}

export interface IntakeEnv {
  DB: D1Database;
  /** Secret keying the sender HMAC. Without it the intake refuses everything. */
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
    const { id, duplicate } = await storeSubmission(env.DB, s, await senderHash(senderKey(ip), env.FEEDBACK_SALT), now);
    if (!duplicate) console.log(JSON.stringify({ event: "feedback-received", id, kind: s.kind, transcript: s.transcript != null, logs: s.logs != null, system: s.system != null }));
    return reply({ id, duplicate }, duplicate ? 200 : 201);
  } catch (e) {
    if (!(e instanceof FeedbackError)) throw e;
    return reply({ error: e.message }, e.status, e.retryAfter ? { "retry-after": String(e.retryAfter) } : {});
  }
}

/** Self-deletes one sender may make in 10 minutes. */
export const DELETE_RATE = 10;
/** Largest self-delete body accepted; it only carries an ID. */
const MAX_DELETE_BYTES = 4096;

async function sha256Hex(s: string): Promise<string> {
  const d = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s)));
  return [...d].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** Equal strings, compared in time that does not depend on where they differ. */
export function timingSafeEqual(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

/**
 * POST /api/feedback/delete: an install deletes every report it sent under its ID.
 * The ID alone (admins can see it) proves nothing: the bearer token is the install's local
 * secret, matched against the hash stored with each report. An unknown ID and a wrong
 * secret answer the same {"deleted": 0}, so nothing can be enumerated.
 */
export async function handleSelfDelete(req: Request, env: IntakeEnv, now = new Date()): Promise<Response> {
  if (req.method !== "POST") return reply({ error: "Delete your feedback with POST." }, 405, { allow: "POST" });
  try {
    if (!env.FEEDBACK_SALT) {
      console.error(JSON.stringify({ event: "feedback-intake-unconfigured" }));
      throw new FeedbackError("Feedback is not configured on the server. Please report this at https://github.com/amd/gaia/issues.", 503);
    }
    if (!(req.headers.get("content-type") ?? "").toLowerCase().startsWith("application/json")) {
      throw new FeedbackError("Send the request as JSON (content-type: application/json).", 415);
    }
    const auth = /^Bearer (\S+)$/.exec(req.headers.get("authorization") ?? "");
    const secret = auth?.[1];
    if (!secret || !SECRET.test(secret)) throw new FeedbackError("Send this install's feedback key as 'Authorization: Bearer <key>'.", 401);
    const ip = req.headers.get("cf-connecting-ip") ?? (isLocalhost(req) ? "localhost" : null);
    if (!ip) throw new FeedbackError("The request carries no client address, so it cannot be rate-limited; refused.", 400);
    const tooBig = new FeedbackError(`A delete request is at most ${MAX_DELETE_BYTES} bytes.`, 413);
    if (Number(req.headers.get("content-length") ?? 0) > MAX_DELETE_BYTES) throw tooBig;
    const text = await readCapped(req, MAX_DELETE_BYTES, tooBig);
    let raw: unknown;
    try {
      raw = JSON.parse(text);
    } catch {
      throw bad("The body is not valid JSON.");
    }
    if (typeof raw !== "object" || raw === null || Array.isArray(raw)) throw bad('Send a JSON object: {"feedback_id": "..."}.');
    const extra = Object.keys(raw).filter((k) => k !== "feedback_id");
    if (extra.length) throw bad(`Unknown field(s): ${extra.join(", ")}. Accepted: feedback_id.`);
    const id = (raw as { feedback_id?: unknown }).feedback_id;
    if (typeof id !== "string" || !FEEDBACK_ID.test(id)) throw bad("feedback_id must be a lowercase UUIDv4.");

    const sender = await senderHash(senderKey(ip), env.FEEDBACK_SALT);
    const since = new Date(now.getTime() - 10 * 60_000).toISOString();
    const recent = await env.DB.prepare("SELECT COUNT(*) AS n FROM feedback_deletions WHERE ip_hash = ? AND created_at >= ?").bind(sender, since).first<{ n: number }>();
    if ((recent?.n ?? 0) >= DELETE_RATE) throw new FeedbackError("Too many delete requests from this address in the last 10 minutes. Try again in a few minutes.", 429, 600);
    await env.DB.prepare("INSERT INTO feedback_deletions (ip_hash, created_at) VALUES (?, ?)").bind(sender, now.toISOString()).run();

    const hash = await sha256Hex(secret);
    const rows = await env.DB.prepare("SELECT id, key_hash FROM feedback WHERE feedback_id = ? AND key_hash IS NOT NULL").bind(id).all<{ id: number; key_hash: string }>();
    const mine = rows.results.filter((r) => timingSafeEqual(r.key_hash, hash)).map((r) => r.id);
    if (mine.length) await env.DB.prepare(`DELETE FROM feedback WHERE id IN (${mine.map(() => "?").join(", ")})`).bind(...mine).run();
    console.log(JSON.stringify({ event: "feedback-self-deleted", count: mine.length }));
    return reply({ deleted: mine.length }, 200);
  } catch (e) {
    if (!(e instanceof FeedbackError)) throw e;
    return reply({ error: e.message }, e.status, e.retryAfter ? { "retry-after": String(e.retryAfter) } : {});
  }
}

/** Forgets self-delete rate-limit records older than a day. */
export async function pruneDeletionLog(db: D1Database, now = new Date()): Promise<void> {
  await db.prepare("DELETE FROM feedback_deletions WHERE created_at < ?").bind(new Date(now.getTime() - 86_400_000).toISOString()).run();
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
  arch: string | null;
  model: string | null;
  harness: string | null;
  surface: string | null;
  locale: string | null;
  status: Status;
  note: string | null;
  issue_url: string | null;
  updated_at: string | null;
  updated_by: string | null;
  feedback_id: string | null;
}

/** Rows a list returns at most; the page says when there are more. */
export const LIST_MAX = 500;
const PREVIEW = 300;
const LIST_COLS =
  "id, created_at, kind, substr(message, 1, " + PREVIEW + ") AS message, length(message) AS message_length, email, transcript IS NOT NULL AS has_transcript, logs IS NOT NULL AS has_logs, system IS NOT NULL AS has_system, " +
  "app_version, os, arch, model, harness, surface, locale, status, note, issue_url, updated_at, updated_by, feedback_id";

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
  const sender = url.searchParams.get("sender") || "";
  if (sender && !FEEDBACK_ID.test(sender)) throw new RangeError("sender must be a feedback ID (a lowercase UUIDv4).");

  const where = ["created_at >= ?"];
  const args: unknown[] = [since];
  if (status === "open") where.push(`status IN (${OPEN_STATUSES.map(() => "?").join(", ")})`), args.push(...OPEN_STATUSES);
  else if (status !== "all") where.push("status = ?"), args.push(status);
  if (kind === "none") where.push("kind IS NULL");
  else if (kind) where.push("kind = ?"), args.push(kind);
  if (sender) where.push("feedback_id = ?"), args.push(sender);
  if (q) {
    const searched = ["message", "IFNULL(email, '')", "IFNULL(note, '')", "IFNULL(app_version, '')", "IFNULL(model, '')", "IFNULL(feedback_id, '')"];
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

/** One item in full, with how many items its address and its install ID sent (never a hash). */
export async function getFeedback(db: D1Database, id: number): Promise<(FeedbackRow & { from_sender: number; from_id: number }) | null> {
  return db
    .prepare(
      "SELECT f.id, f.created_at, f.kind, f.message, f.email, f.transcript, f.logs, f.system, f.transcript_removed_at, f.app_version, f.os, f.arch, f.model, f.harness, " +
        "f.surface, f.locale, f.status, f.note, f.issue_url, f.updated_at, f.updated_by, f.feedback_id, " +
        "(SELECT COUNT(*) FROM feedback g WHERE g.ip_hash = f.ip_hash) AS from_sender, " +
        "(SELECT COUNT(*) FROM feedback g WHERE f.feedback_id IS NOT NULL AND g.feedback_id = f.feedback_id) AS from_id FROM feedback f WHERE f.id = ?",
    )
    .bind(id)
    .first();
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
  return (await db.prepare("DELETE FROM feedback WHERE id = ? RETURNING id").bind(id).first<{ id: number }>()) != null;
}

/** Deletes chats, logs and system details older than TRANSCRIPT_DAYS; returns how many items had any. */
export async function removeOldTranscripts(db: D1Database, now = new Date()): Promise<number> {
  const cutoff = new Date(now.getTime() - TRANSCRIPT_DAYS * 86_400_000).toISOString();
  const r = await db
    .prepare("UPDATE feedback SET transcript = NULL, logs = NULL, system = NULL, transcript_removed_at = ? WHERE (transcript IS NOT NULL OR logs IS NOT NULL OR system IS NOT NULL) AND created_at < ? RETURNING id")
    .bind(now.toISOString(), cutoff)
    .all<{ id: number }>();
  return r.results.length;
}
