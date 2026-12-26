// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import worker from "../src/index";
import { memoryUsageDb } from "./fake-d1";
import { makeEnv } from "./fake-r2";

const COUNT = {
  v: 1,
  app: "desktop",
  version: "0.28.2",
  os: "windows",
  first: ["day", "week", "month"],
  age: "new",
};
const IP = "203.0.113.7";

function setup(allow = true) {
  const { db, rows } = memoryUsageDb();
  const limit = vi.fn(async (_options: { key: string }) => ({ success: allow }));
  return { env: { ...makeEnv(), USAGE_DB: db, USAGE_LIMITER: { limit } }, rows, limit };
}

function post(body: unknown, headers: Record<string, string> = {}, method = "POST") {
  return new Request("https://hub.amd-gaia.ai/usage", {
    method,
    headers: { "content-type": "application/json", "cf-connecting-ip": IP, "user-agent": "secret-agent", ...headers },
    body: method === "GET" ? undefined : typeof body === "string" ? body : JSON.stringify(body),
  });
}

async function send(env: unknown, request: Request) {
  const res = await worker.fetch(request, env as never);
  const text = await res.text();
  return { res, text, code: text ? (JSON.parse(text).error?.code as string) : undefined };
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-12-22T23:59:59Z"));
});
afterEach(() => {
  vi.useRealTimers();
});

describe("POST /usage", () => {
  it("adds one to each period and answers 204 with no body or cookie", async () => {
    const { env, rows } = setup();
    const { res, text } = await send(env, post(COUNT));
    expect(res.status).toBe(204);
    expect(text).toBe("");
    expect([...res.headers.keys()]).toEqual([]);

    await send(env, post({ ...COUNT, first: ["day"] }));
    const base = { day: "2026-12-22", app: "desktop", version: "0.28.2", os: "windows", age: "new" };
    expect(rows()).toEqual([
      { ...base, period: "day", n: 2 },
      { ...base, period: "month", n: 1 },
      { ...base, period: "week", n: 1 },
    ]);
  });

  it("dates a count by the server's UTC day", async () => {
    const { env, rows } = setup();
    await send(env, post({ ...COUNT, first: ["day"] }));
    vi.setSystemTime(new Date("2026-12-23T00:00:00Z"));
    await send(env, post({ ...COUNT, first: ["day"] }));
    expect(rows().map((r) => [r.day, r.n])).toEqual([
      ["2026-12-22", 1],
      ["2026-12-23", 1],
    ]);
  });

  it.each(["0.28.2", "0.29.0-rc.3", "0.29.0rc3"])("accepts version %s", async (version) => {
    const { env, rows } = setup();
    expect((await send(env, post({ ...COUNT, version }))).res.status).toBe(204);
    expect(rows()[0].version).toBe(version);
  });

  it.each([
    ["an unknown key", { ...COUNT, id: "abc" }],
    ["a missing key", { ...COUNT, age: undefined }],
    ["an unknown key in place of a known one", { ...COUNT, age: undefined, id: "abc" }],
    ["another format number", { ...COUNT, v: 2 }],
    ["a string format number", { ...COUNT, v: "1" }],
    ["an unknown app", { ...COUNT, app: "phone" }],
    ["an unknown system", { ...COUNT, os: "beos" }],
    ["an unknown age", { ...COUNT, age: "ancient" }],
    ["a non-string age", { ...COUNT, age: ["new"] }],
    ["a development version", { ...COUNT, version: "0.28.2.dev1+gabc" }],
    ["a numeric version", { ...COUNT, version: 1 }],
    ["no periods", { ...COUNT, first: [] }],
    ["a repeated period", { ...COUNT, first: ["day", "day"] }],
    ["an unknown period", { ...COUNT, first: ["year"] }],
    ["a string of periods", { ...COUNT, first: "day" }],
    ["a list", [COUNT]],
    ["null", null],
    ["text that isn't JSON", "sekrit{"],
    ["an empty body", ""],
  ])("refuses %s and stores nothing", async (_what, body) => {
    const { env, rows } = setup();
    const { res, text, code } = await send(env, post(body));
    expect(res.status).toBe(400);
    expect(code).toBe("invalid_usage_count");
    expect(text).not.toContain("sekrit");
    expect(rows()).toEqual([]);
  });

  it("refuses a body over 512 bytes", async () => {
    const { env, rows } = setup();
    const { res, code } = await send(env, post(JSON.stringify(COUNT) + " ".repeat(512)));
    expect([res.status, code]).toEqual([413, "body_too_large"]);
    expect(rows()).toEqual([]);
  });

  it("refuses a body that isn't declared as JSON, so a web page can't send one", async () => {
    const { env, rows } = setup();
    const { res } = await send(env, post(COUNT, { "content-type": "text/plain" }));
    expect(res.status).toBe(415);
    expect(rows()).toEqual([]);
  });

  it.each(["GET", "PUT", "DELETE", "OPTIONS"])("refuses %s", async (method) => {
    const { env } = setup();
    expect((await send(env, post(COUNT, {}, method))).res.status).toBe(405);
  });

  it("limits by address and stores nothing past the limit", async () => {
    const { env, rows, limit } = setup(false);
    const { res, code } = await send(env, post(COUNT));
    expect([res.status, code]).toEqual([429, "rate_limited"]);
    expect(limit).toHaveBeenCalledWith({ key: IP });
    expect(rows()).toEqual([]);
  });

  it.each(["USAGE_DB", "USAGE_LIMITER"])("says so with a 503 when %s is not bound", async (binding) => {
    const { env } = setup();
    const { res, text, code } = await send({ ...env, [binding]: undefined }, post(COUNT));
    expect([res.status, code]).toEqual([503, "usage_counts_not_configured"]);
    expect(text).toContain("USAGE_DB");
  });

  it("never stores, logs or repeats the address or the user agent", async () => {
    const logs = (["log", "info", "warn", "error", "debug"] as const).map((m) => vi.spyOn(console, m));
    const { env, rows } = setup();
    await send(env, post(COUNT));
    const refused = await send(env, post({ ...COUNT, id: "abc" }));
    for (const log of logs) expect(log).not.toHaveBeenCalled();
    const kept = JSON.stringify(rows()) + refused.text;
    expect(kept).not.toContain(IP);
    expect(kept).not.toContain("secret-agent");
  });
});

it("never turns the database on in wrangler.toml with the placeholder id", () => {
  // Every release deploys this Worker, and a deploy with the all-zero id fails.
  const active = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "..", "wrangler.toml"), "utf8")
    .split(/\r?\n/)
    .filter((line) => !line.trim().startsWith("#"))
    .join("\n");
  expect(active).not.toContain("00000000-0000-0000-0000-000000000000");
  expect(active).not.toContain("gaia-admin");
});
