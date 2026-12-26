// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * POST /usage: add one to the anonymous usage counts.
 *
 * An install whose user said yes says "this is my first count today / this
 * week / this month", and nothing that identifies it. Only totals are stored.
 * The caller's address is used for the rate limit alone; it, the headers and the
 * raw body are never stored, logged or echoed in an error.
 * Design: docs/plans/usage-counts.md.
 */

import { HttpError } from "./http";
import type { Env } from "./types";

export const MAX_BODY_BYTES = 512;

const APPS = ["desktop", "terminal"] as const;
const SYSTEMS = ["windows", "linux", "macos"] as const;
const PERIODS = ["day", "week", "month"] as const;
const AGES = ["new", "month", "older"] as const;
const KEYS = ["v", "app", "version", "os", "first", "age"] as const;

/** `1.2.3`, `1.2.3-rc.4` or `1.2.3rc4`. */
const VERSION = /^\d{1,4}\.\d{1,4}\.\d{1,4}(?:-rc\.\d{1,3}|rc\d{1,3})?$/;

export interface UsageCount {
  app: string;
  version: string;
  os: string;
  first: string[];
  age: string;
}

function invalid(message: string): HttpError {
  return new HttpError(400, "invalid_usage_count", message);
}

function oneOf(body: Record<string, unknown>, key: string, allowed: readonly string[]): string {
  const value = body[key];
  if (typeof value !== "string" || !allowed.includes(value)) {
    throw invalid(`"${key}" must be one of: ${allowed.join(", ")}.`);
  }
  return value;
}

/** Validate a parsed body: exactly the documented keys, each with a documented value. */
export function parseUsageCount(data: unknown): UsageCount {
  if (typeof data !== "object" || data === null || Array.isArray(data)) {
    throw invalid("The body must be a JSON object.");
  }
  const body = data as Record<string, unknown>;
  const keys = Object.keys(body);
  if (keys.length !== KEYS.length || !KEYS.every((key) => Object.hasOwn(body, key))) {
    throw invalid(`The body must have exactly these keys: ${KEYS.join(", ")}.`);
  }
  if (body.v !== 1) throw invalid('"v" must be 1.');
  const { version, first } = body;
  if (typeof version !== "string" || !VERSION.test(version)) {
    throw invalid('"version" must look like 1.2.3, 1.2.3-rc.4 or 1.2.3rc4.');
  }
  if (
    !Array.isArray(first) ||
    first.length === 0 ||
    new Set(first).size !== first.length ||
    !first.every((period) => (PERIODS as readonly unknown[]).includes(period))
  ) {
    throw invalid(`"first" must list one or more of ${PERIODS.join(", ")}, each at most once.`);
  }
  return {
    app: oneOf(body, "app", APPS),
    version,
    os: oneOf(body, "os", SYSTEMS),
    first: first as string[],
    age: oneOf(body, "age", AGES),
  };
}

/** The body as text, never holding more than the limit. */
async function readBody(request: Request): Promise<string> {
  const chunks: Uint8Array[] = [];
  let size = 0;
  if (request.body) {
    const reader = (request.body as ReadableStream<Uint8Array>).getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > MAX_BODY_BYTES) {
        await reader.cancel();
        throw new HttpError(413, "body_too_large", `The body must be at most ${MAX_BODY_BYTES} bytes.`);
      }
      chunks.push(value);
    }
  }
  const bytes = new Uint8Array(size);
  let at = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, at);
    at += chunk.byteLength;
  }
  return new TextDecoder().decode(bytes);
}

const ADD_ONE =
  "INSERT INTO usage_counts (day, period, app, version, os, age, n) VALUES (?1, ?2, ?3, ?4, ?5, ?6, 1) " +
  "ON CONFLICT (day, period, app, version, os, age) DO UPDATE SET n = n + 1";

export async function handleUsage(request: Request, env: Env, now = new Date()): Promise<Response> {
  if (!env.USAGE_DB || !env.USAGE_LIMITER) {
    throw new HttpError(
      503,
      "usage_counts_not_configured",
      "Usage counts are not set up on this server: the USAGE_DB and USAGE_LIMITER bindings are missing. " +
        'See "Usage counts" in workers/agent-hub/README.md.'
    );
  }
  const { success } = await env.USAGE_LIMITER.limit({
    key: request.headers.get("cf-connecting-ip") ?? "unknown",
  });
  if (!success) {
    throw new HttpError(429, "rate_limited", "Too many usage counts from this address. Try again tomorrow.");
  }
  // A web page can't send JSON here from a visitor's browser without a CORS preflight, which this Worker refuses.
  const type = (request.headers.get("content-type") ?? "").split(";")[0].trim().toLowerCase();
  if (type !== "application/json") {
    throw new HttpError(415, "unsupported_media_type", "Send the body as application/json.");
  }
  const text = await readBody(request);
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    // The parser's message quotes the body, so it is not passed on.
    throw invalid("The body is not valid JSON.");
  }
  const count = parseUsageCount(data);
  const day = now.toISOString().slice(0, 10);
  const add = env.USAGE_DB.prepare(ADD_ONE);
  await env.USAGE_DB.batch(
    count.first.map((period) => add.bind(day, period, count.app, count.version, count.os, count.age))
  );
  return new Response(null, { status: 204 });
}
