// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from "vitest";
import { collectAll, collectReleases, collectRuns, insertMany, nextPageUrl, SOURCES, unknownSources, type CollectEnv } from "../src/collector";
import { collectItems } from "../src/history";

interface Stmt {
  sql: string;
  args: unknown[];
}

/** Records statements; a bulk json_each INSERT is recorded as one entry per row so assertions read per row. */
function fakeDb(): { db: D1Database; stmts: Stmt[]; batches: number[] } {
  const stmts: Stmt[] = [];
  const batches: number[] = [];
  const record = (sql: string, args: unknown[]) => {
    if (/FROM json_each\(\?\)$/.test(sql)) {
      for (const row of JSON.parse(args[0] as string) as unknown[][]) stmts.push({ sql, args: row });
      return;
    }
    stmts.push({ sql, args });
  };
  const make = (sql: string, args: unknown[] = []) => ({
    sql,
    args,
    bind: (...a: unknown[]) => make(sql, a),
    run: async () => record(sql, args),
    all: async () => ({ results: [] }),
    first: async () => null,
  });
  const db = {
    prepare: (sql: string) => make(sql),
    batch: async (list: { sql: string; args: unknown[] }[]) => {
      batches.push(list.length);
      for (const s of list) record(s.sql, s.args);
    },
  } as unknown as D1Database;
  return { db, stmts, batches };
}

describe("collectReleases atomicity", () => {
  it("writes a day's snapshot in a single batch, replacing that day, so it is never half-stored", async () => {
    const { db, stmts, batches } = fakeDb();
    const assets = Array.from({ length: 300 }, (_, i) => ({ name: `f${i}.exe`, download_count: i }));
    const f = async () => ok([{ tag_name: "v1.0.0", draft: false, prerelease: false, published_at: "2026-10-01T00:00:00Z", html_url: "u", assets }]);
    await collectReleases({ DB: db, GITHUB_REPO: "amd/gaia", NPM_PACKAGE: "x", PYPI_PACKAGE: "y" }, f, "2026-10-26");
    expect(batches).toHaveLength(1);
    expect(stmts[0]!.sql).toBe("DELETE FROM asset_snapshots WHERE day = ?");
    expect(stmts.filter((s) => s.sql.startsWith("INSERT OR REPLACE INTO asset_snapshots"))).toHaveLength(300);
  });
});

describe("insertMany", () => {
  it("binds rows as one JSON array per statement, keeping every value and its type", () => {
    const { db } = fakeDb();
    const rows = Array.from({ length: 2500 }, (_, i) => [i, `t${i}`, i * 2, null]);
    const stmts = insertMany(db, "x", ["a", "b", "c", "d"], rows) as unknown as { sql: string; args: unknown[] }[];
    expect(stmts).toHaveLength(1);
    expect(stmts[0]!.args).toHaveLength(1);
    expect(JSON.parse(stmts[0]!.args[0] as string)).toEqual(rows);
    expect(stmts[0]!.sql).toBe(
      "INSERT OR REPLACE INTO x (a, b, c, d) SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]'), json_extract(value, '$[2]'), json_extract(value, '$[3]') FROM json_each(?)",
    );
  });

  it("splits into more statements only when one JSON value would get too large", () => {
    const { db } = fakeDb();
    const big = "x".repeat(10_000);
    const stmts = insertMany(db, "x", ["a"], Array.from({ length: 250 }, () => [big]));
    expect(stmts.length).toBe(3);
  });

  it("sizes statements in bytes, so multi-byte text cannot overflow the limit", () => {
    const { db } = fakeDb();
    const wide = "é".repeat(5_000); // 5,000 characters, 10,000 bytes
    const stmts = insertMany(db, "x", ["a"], Array.from({ length: 150 }, () => [wide])) as unknown as { args: string[] }[];
    expect(stmts.length).toBe(2);
    for (const s of stmts) expect(new TextEncoder().encode(s.args[0]).length).toBeLessThanOrEqual(1_000_000);
  });

  it("writes nothing for no rows", () => {
    const { db } = fakeDb();
    expect(insertMany(db, "x", ["a"], [])).toEqual([]);
  });
});

const env = (db: D1Database): CollectEnv => ({
  DB: db,
  GITHUB_REPO: "amd/gaia",
  NPM_PACKAGE: "@amd-gaia/gaia",
  PYPI_PACKAGE: "amd-gaia",
});

const ok = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });

/** A GitHub list served page by page: every page but the last carries a `Link: rel="next"` header, as GitHub sends it. */
function paged(pages: unknown[], calls: string[] = []) {
  return async (u: string) => {
    calls.push(u);
    const url = new URL(u);
    const n = Number(url.searchParams.get("page") ?? 1);
    url.searchParams.set("page", String(n + 1));
    const last = new URL(u);
    last.searchParams.set("page", String(pages.length));
    const link = n < pages.length ? `<${url}>; rel="next", <${last}>; rel="last"` : `<${last}>; rel="prev"`;
    return new Response(JSON.stringify(pages[n - 1]), { status: 200, headers: { link } });
  };
}

describe("GitHub list paging", () => {
  const item = (number: number) => ({ number, user: { login: "ann" }, created_at: "2026-10-01T00:00:00Z", closed_at: null, author_association: "NONE" });
  const items = (from: number, n: number) => Array.from({ length: n }, (_, i) => item(from + i));

  it("keeps reading past a short page that still has a next link", async () => {
    const { db, stmts } = fakeDb();
    const calls: string[] = [];
    const detail = await collectItems(env(db), paged([items(1, 100), items(101, 99), items(200, 100), items(300, 5)], calls));
    expect(detail).toBe("304 issues and PRs (full history)");
    expect(calls).toHaveLength(4);
    expect(stmts.filter((s) => s.sql.startsWith("INSERT OR REPLACE INTO items"))).toHaveLength(304);
  });

  it("stops at a full page with no next link, without asking for another", async () => {
    const { db } = fakeDb();
    const calls: string[] = [];
    expect(await collectItems(env(db), paged([items(1, 100)], calls))).toBe("100 issues and PRs (full history)");
    expect(calls).toHaveLength(1);
  });

  it("reads runs past a short page too", async () => {
    const { db } = fakeDb();
    const run = (id: number) => ({ id, name: "Unit", head_branch: "main", event: "push", status: "queued", conclusion: null, head_sha: "abc", run_attempt: 1, created_at: "2026-10-26T10:00:00Z", run_started_at: null, updated_at: "2026-10-26T10:00:00Z" });
    const f = paged([{ total_count: 5, workflow_runs: [run(1), run(2)] }, { total_count: 5, workflow_runs: [run(3), run(4), run(5)] }]);
    expect(await collectRuns(env(db), f, 1, new Date("2026-10-26T12:00:00Z"))).toBe("5 runs over 1 day(s)");
  });

  it("fails at the page guard instead of returning part of a list", async () => {
    const { db, stmts } = fakeDb();
    const f = async (u: string) => new Response("[]", { headers: { link: `<${u}>; rel="next"` } });
    await expect(collectReleases(env(db), f, "2026-10-26")).rejects.toThrow(/60-page guard/);
    expect(stmts).toEqual([]);
  });

  it("refuses a next link that leads to another host", async () => {
    const res = new Response("[]", { headers: { link: '<https://evil.example/x?page=2>; rel="next"' } });
    expect(() => nextPageUrl(res, "https://api.github.com/repos/amd/gaia/issues")).toThrow(/another host/);
  });
});

describe("collectReleases", () => {
  it("stores releases and per-asset counts, skipping drafts", async () => {
    const { db, stmts } = fakeDb();
    const f = async () =>
      ok([
        { tag_name: "v1.0.0", draft: false, prerelease: false, published_at: "2026-10-01T00:00:00Z", html_url: "u", assets: [{ name: "a.exe", download_count: 5 }] },
        { tag_name: "v2.0.0", draft: true, prerelease: false, published_at: null, html_url: "u", assets: [{ name: "b.exe", download_count: 9 }] },
      ]);
    const detail = await collectReleases(env(db), f, "2026-10-26");
    expect(detail).toBe("1 releases, 1 assets");
    const snaps = stmts.filter((s) => s.sql.startsWith("INSERT OR REPLACE INTO asset_snapshots"));
    expect(snaps).toHaveLength(1);
    expect(snaps[0]!.args).toEqual(["2026-10-26", "v1.0.0", "a.exe", 5]);
  });

  it("fails with an actionable message on a rate-limit response", async () => {
    const { db } = fakeDb();
    const f = async () => new Response("{}", { status: 403 });
    await expect(collectReleases(env(db), f, "2026-10-26")).rejects.toThrow(/GITHUB_TOKEN/);
  });
});

describe("collectRuns", () => {
  const run = (id: number, status = "completed") => ({
    id, name: "Unit", head_branch: "main", event: "push", status, conclusion: status === "completed" ? "success" : null,
    head_sha: "abc", run_attempt: 1, created_at: "2026-10-26T10:00:00Z", run_started_at: "2026-10-26T10:00:00Z", updated_at: "2026-10-26T10:02:00Z",
  });
  const rangeOf = (u: string) => decodeURIComponent(new URL(u).searchParams.get("created")!).split("..");

  it("queries one UTC day per window, newest first", async () => {
    const { db } = fakeDb();
    const urls: string[] = [];
    const f = async (u: string) => {
      urls.push(u);
      return ok({ total_count: 0, workflow_runs: [] });
    };
    await collectRuns(env(db), f, 3, new Date("2026-10-26T12:00:00Z"));
    expect(urls.map((u) => rangeOf(u)[0])).toEqual(["2026-10-26T00:00:00Z", "2026-10-25T00:00:00Z", "2026-10-24T00:00:00Z"]);
  });

  it("can skip recent days so a long backfill can run in chunks", async () => {
    const { db } = fakeDb();
    const urls: string[] = [];
    const f = async (u: string) => {
      urls.push(u);
      return ok({ total_count: 0, workflow_runs: [] });
    };
    await collectRuns(env(db), f, 1, new Date("2026-10-26T12:00:00Z"), 5);
    expect(rangeOf(urls[0]!)[0]).toBe("2026-10-21T00:00:00Z");
  });

  it("derives duration for completed runs and leaves it null for running ones", async () => {
    const { db, stmts } = fakeDb();
    const f = async () => ok({ total_count: 2, workflow_runs: [run(1), run(2, "in_progress")] });
    await collectRuns(env(db), f, 1, new Date("2026-10-26T12:00:00Z"));
    const rows = stmts.filter((s) => s.sql.includes("workflow_runs"));
    expect(rows[0]!.args.at(-1)).toBe(120);
    expect(rows[1]!.args.at(-1)).toBeNull();
  });

  it("splits a window that exceeds the 1,000-run API cap and keeps every run", async () => {
    const { db, stmts } = fakeDb();
    const f = async (u: string) => {
      const [a, b] = rangeOf(u);
      const wide = Date.parse(b!) - Date.parse(a!) > 40_000_000;
      return wide
        ? ok({ total_count: 1500, workflow_runs: [] })
        : ok({ total_count: 3, workflow_runs: [run(Date.parse(a!) / 1000)] });
    };
    await collectRuns(env(db), f, 1, new Date("2026-10-26T12:00:00Z"));
    expect(stmts.filter((s) => s.sql.includes("workflow_runs")).length).toBeGreaterThan(1);
  });

  it("fails when a window cannot be split any further", async () => {
    const { db } = fakeDb();
    const f = async () => ok({ total_count: 5000, workflow_runs: [] });
    await expect(collectRuns(env(db), f, 1, new Date("2026-10-26T12:00:00Z"))).rejects.toThrow(/1,000/);
  });
});

describe("collectAll", () => {
  it("keeps collecting the other sources when one fails, then reports the failure", async () => {
    const { db, stmts } = fakeDb();
    const f = async (u: string) => {
      if (u.includes("/releases")) return new Response("boom", { status: 500 });
      if (u.includes("/actions/runs")) return ok({ total_count: 0, workflow_runs: [] });
      if (new URL(u).host === "api.npmjs.org" && u.includes("/range/")) return ok({ downloads: [{ day: "2026-10-25", downloads: 1 }] });
      if (new URL(u).host === "api.npmjs.org") return ok({ downloads: 3 });
      if (new URL(u).host === "pypistats.org" && u.includes("/overall")) return ok({ data: [{ category: "without_mirrors", date: "2026-10-25", downloads: 2 }] });
      if (new URL(u).host === "pypistats.org") return ok({ data: { last_week: 4 } });
      if (u.includes("/stargazers") || u.includes("/forks") || u.includes("/issues") || u.includes("/comments") || u.includes("/commits")) return ok([]);
      if (u.includes("/actions/workflows/")) return ok({ workflow_runs: [] });
      if (u.includes("/stats/")) return ok([]);
      return ok({ stargazers_count: 1, forks_count: 2, open_issues_count: 3 });
    };
    await expect(collectAll(env(db), { runDays: 1, fetcher: f, now: new Date("2026-10-26T12:00:00Z") })).rejects.toThrow(/collector:releases/);
    const logs = stmts.filter((s) => s.sql.includes("collect_log")).map((s) => [s.args[1], s.args[2]]);
    expect(logs).toEqual([["releases", 0], ["repo", 1], ["stars", 1], ["forks", 1], ["issues", 1], ["comments", 1], ["commits", 1], ["code stats", 1], ["package history", 1], ["runs", 1], ["tests", 1], ["evals", 1], ["eval baselines", 0], ["eval issues", 0], ["coverage", 0], ["alerts", 1]]);
    // This fake GitHub has no eval/ci_tiers.json and no coverage artifacts, which those sources
    // report as failures, and eval issues fails on its eval-finding label search, which needs a token this env lacks.
    // SOURCES is what `only=` is validated against; it must name exactly the sources collected.
    expect(logs.map((l) => l[0])).toEqual([...SOURCES]);
  });

  it("names unknown sources, case- and whitespace-exact, and accepts every real one", () => {
    expect(unknownSources(undefined)).toEqual([]);
    expect(unknownSources([...SOURCES])).toEqual([]);
    expect(unknownSources(["evals", "Evals", "eval", "code-stats", ""])).toEqual(["Evals", "eval", "code-stats", ""]);
  });

  it("re-checks the alerts after collecting a single source, since its numbers just changed", async () => {
    const { db, stmts } = fakeDb();
    const f = async () => ok({ stargazers_count: 1, forks_count: 2, open_issues_count: 3 });
    await collectAll(env(db), { runDays: 1, only: ["repo"], fetcher: f, now: new Date("2026-10-26T12:00:00Z") });
    expect(stmts.filter((s) => s.sql.includes("INTO collect_log")).map((s) => s.args[1])).toEqual(["repo", "alerts"]);
  });

  it("fails the collection, and logs the alerts step as failed, when the alert check cannot finish", async () => {
    const { db, stmts } = fakeDb();
    const half = { ...env(db), ALERT_WEBHOOK_URL: "https://hooks.example/x" };
    await expect(collectAll(half, { runDays: 1, only: ["repo"], fetcher: async () => ok({ stargazers_count: 1, forks_count: 2, open_issues_count: 3 }) })).rejects.toThrow(/ALERT_WEBHOOK_FORMAT/);
    expect(stmts.filter((s) => s.sql.includes("INTO collect_log")).map((s) => [s.args[1], s.args[2]])).toEqual([["repo", 1], ["alerts", 0]]);
  });

  it("refuses an unknown source before collecting anything", async () => {
    const { db, stmts } = fakeDb();
    const f = async () => {
      throw new Error("must not fetch");
    };
    await expect(collectAll(env(db), { runDays: 1, only: ["nope"], fetcher: f })).rejects.toThrow(/Unknown source\(s\): nope/);
    expect(stmts).toEqual([]);
  });
});

describe("workflowName", () => {
  it("groups GitHub's dynamic workflows, which name each run after its PR or package", async () => {
    const { workflowName } = await import("../src/collector");
    expect(workflowName({ name: "PR #5956", event: "dynamic", path: "dynamic/github-code-scanning/codeql" })).toBe("CodeQL (default setup)");
    expect(workflowName({ name: "npm_and_yarn in /src/gaia/apps/webui", event: "dynamic", path: "dynamic/dependabot/dependabot-updates" })).toBe("Dependabot updates");
    expect(workflowName({ name: "Graph Update: pip in /.", event: "dynamic", path: "dynamic/dependabot/update-graph" })).toBe("Dependabot graph update");
    expect(workflowName({ name: "Unit Tests", event: "push", path: ".github/workflows/test_unit.yml" })).toBe("Unit Tests");
    expect(workflowName({ name: null, event: "push" })).toBe("(unnamed)");
  });
});
