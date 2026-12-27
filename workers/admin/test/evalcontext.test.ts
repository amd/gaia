// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Eval baselines (eval/ci_tiers.json) and eval-found issues, against real SQLite.

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { collectEvalBaselines, parseHarnessBaselines } from "../src/evalbaselines";
import { citedRuns, collectEvalIssues } from "../src/evalissues";
import { insertMany, writeAtomic } from "../src/collector";
import { memoryD1 } from "./d1";

const env = (db: D1Database): { DB: D1Database; GITHUB_REPO: string; NPM_PACKAGE: string; PYPI_PACKAGE: string; GITHUB_TOKEN?: string } =>
  ({ DB: db, GITHUB_REPO: "amd/gaia", NPM_PACKAGE: "x", PYPI_PACKAGE: "y", GITHUB_TOKEN: "t" });
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

describe("migration 0014", () => {
  it("adds the run's harness and the baseline and issue tables", async () => {
    const db = memoryD1();
    const cols = async (t: string) => (await db.prepare(`PRAGMA table_info(${t})`).all<{ name: string }>()).results.map((c) => c.name);
    expect(await cols("eval_runs")).toContain("harness");
    expect(await cols("eval_baselines")).toEqual(["harness", "model", "dir", "scorecards", "eval_model", "source_run", "commit_sha", "captured_on", "checked_at"]);
    expect(await cols("eval_issues")).toEqual(["number", "title", "state", "state_reason", "created_at", "closed_at", "html_url", "runs", "prs", "checked_at"]);
  });
});

describe("parseHarnessBaselines", () => {
  it("reads every harness and model of the repository's own ci_tiers.json", () => {
    const text = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "eval", "ci_tiers.json"), "utf8");
    const refs = parseHarnessBaselines(text);
    expect(refs.map((r) => r.harness).sort()).toEqual(expect.arrayContaining(["gaiacpp", "gaiapy"]));
    for (const r of refs) expect(r.dir).toMatch(/^tests\/fixtures\/eval_baselines\//);
  });

  it("refuses a file without harness_baselines, a malformed entry, or broken JSON", () => {
    expect(() => parseHarnessBaselines("{}")).toThrow(/no harness_baselines/);
    expect(() => parseHarnessBaselines('{"harness_baselines":{"gaiapy":["x"]}}')).toThrow(/must map model ids/);
    expect(() => parseHarnessBaselines('{"harness_baselines":{"gaiapy":{"Q":7}}}')).toThrow(/must be a folder path/);
    expect(() => parseHarnessBaselines('{"harness_baselines":{}}')).toThrow(/empty/);
    expect(() => parseHarnessBaselines("{")).toThrow(/not valid JSON/);
  });
});

describe("collectEvalBaselines", () => {
  const tiers = { harness_baselines: { gaiapy: { Q: "base/py" }, gaiacpp: { Q: "base/cpp/" } } };
  const fake = (folders: Record<string, { name: string; type: string }[] | number>, metas: Record<string, unknown>) => async (url: string) => {
    const path = decodeURIComponent(new URL(url).pathname.replace("/repos/amd/gaia/contents/", ""));
    if (path === "eval/ci_tiers.json") return json(tiers);
    if (path.endsWith("/meta.json")) return json(metas[path.replace("/meta.json", "")]);
    const f = folders[path];
    return typeof f === "number" ? new Response("missing", { status: f }) : json(f);
  };
  const files = (...names: string[]) => names.map((name) => ({ name, type: "file" }));

  it("stores scorecard counts and where each baseline came from, and names the empty ones", async () => {
    const db = memoryD1();
    const f = fake(
      { "base/py": files("meta.json", "scorecard_rag.json", "scorecard_code.json", "README.md"), "base/cpp": files("meta.json") },
      { "base/py": { eval_model: "claude-sonnet-4-6", source_run: "https://github.com/amd/gaia/actions/runs/1", commit: "abc", date: "2026-10-03" }, "base/cpp": { eval_model: "claude-sonnet-4-6", source_run: null } },
    );
    expect(await collectEvalBaselines(env(db), f)).toBe("2 baselines; no scorecards yet for gaiacpp Q");
    const rows = (await db.prepare("SELECT harness, model, dir, scorecards, source_run, captured_on FROM eval_baselines ORDER BY harness").all()).results;
    expect(rows).toEqual([
      { harness: "gaiacpp", model: "Q", dir: "base/cpp", scorecards: 0, source_run: null, captured_on: null },
      { harness: "gaiapy", model: "Q", dir: "base/py", scorecards: 2, source_run: "https://github.com/amd/gaia/actions/runs/1", captured_on: "2026-10-03" },
    ]);
  });

  it("fails, keeping the stored baselines, when a folder is missing or has no meta.json", async () => {
    const db = memoryD1();
    await writeAtomic(db, insertMany(db, "eval_baselines", ["harness", "model", "dir", "scorecards", "checked_at"], [["gaiapy", "Q", "base/py", 3, "t"]]));
    await expect(collectEvalBaselines(env(db), fake({ "base/py": 404, "base/cpp": files("meta.json") }, {}))).rejects.toThrow(/base\/py \(gaiapy, Q\) could not be listed/);
    await expect(collectEvalBaselines(env(db), fake({ "base/py": files("scorecard_a.json"), "base/cpp": files("meta.json") }, {}))).rejects.toThrow(/base\/py has no meta.json/);
    expect((await db.prepare("SELECT scorecards FROM eval_baselines").all()).results).toEqual([{ scorecards: 3 }]);
  });
});

describe("citedRuns", () => {
  const ids = new Set([49144778847, 49067152078]);
  it("finds a stored run id cited as text or in a run URL, and nothing that merely contains its digits", () => {
    expect(citedRuns("**Run:** 49144778847 (v0.28.1-rc2), gaiapy.", ids)).toEqual([49144778847]);
    expect(citedRuns("see https://github.com/amd/gaia/actions/runs/49067152078/job/1 and run 49144778847.", ids)).toEqual([49067152078, 49144778847]);
    expect(citedRuns("149144778847 and 491447788470 and 4.9144778847 are other numbers", ids)).toEqual([]);
    expect(citedRuns("an eval scenario failed", ids)).toEqual([]);
  });
});

describe("collectEvalIssues", () => {
  const issue = (number: number, body: string, over: Record<string, unknown> = {}) => ({
    number, title: `Issue ${number}`, state: "OPEN", stateReason: null, createdAt: "2026-12-13T20:00:00Z", closedAt: null,
    url: `https://github.com/amd/gaia/issues/${number}`, body, closedByPullRequestsReferences: { nodes: [] }, ...over,
  });
  async function seeded(ids: number[]) {
    const db = memoryD1();
    const cols = ["run_id", "workflow", "event", "ref", "is_tag", "sha", "created_at", "conclusion", "lanes", "html_url", "collected_at"];
    await writeAtomic(db, insertMany(db, "eval_runs", cols, ids.map((id, i) => [id, "Agent Eval", "push", "main", 0, "s", new Date().toISOString(), "success", i === 0 ? 0 : 1, "u", "t"])));
    return db;
  }
  type Gql = { query: string; variables: Record<string, unknown> };
  const graphql = (answer: (q: Gql) => unknown, calls: Gql[] = []) => async (url: string, init?: RequestInit) => {
    expect(url).toBe("https://api.github.com/graphql");
    const q = JSON.parse(String(init!.body)) as Gql;
    calls.push(q);
    return json(answer(q));
  };
  const search = (nodes: unknown[]) => ({ data: { search: { pageInfo: { hasNextPage: false, endCursor: null }, nodes } } });

  it("keeps the issues whose body cites a stored eval run, with their fix pull requests", async () => {
    const db = await seeded([11111111110, 49144778847, 49067152078]);
    const calls: Gql[] = [];
    const pr = { number: 10551, state: "MERGED", url: "https://github.com/amd/gaia/pull/10551", title: "fix" };
    const f = graphql(() =>
      search([
        issue(10540, "Run 49144778847 and run 49067152078.", { closedByPullRequestsReferences: { nodes: [pr] } }),
        issue(8383, "unrelated, mentions 4914 only"),
        {},
      ]), calls);
    expect(await collectEvalIssues(env(db), f, new Date())).toBe("1 eval issues (1 open), from 2 runs searched");
    // The run with no scorecards (lanes = 0) is not searched for.
    expect(calls[0]!.variables.q).toBe("repo:amd/gaia is:issue 49144778847 OR 49067152078");
    const row = await db.prepare("SELECT number, state, runs, prs FROM eval_issues").first<{ runs: string; prs: string }>();
    expect(row).toMatchObject({ number: 10540, state: "OPEN" });
    expect(JSON.parse(row!.runs)).toEqual([49067152078, 49144778847]);
    expect(JSON.parse(row!.prs)).toEqual([pr]);
  });

  it("searches six run ids per query, the most GitHub search allows", async () => {
    const db = await seeded([1, ...Array.from({ length: 8 }, (_, i) => 49000000000 + i)]);
    const calls: Gql[] = [];
    await collectEvalIssues(env(db), graphql(() => search([]), calls), new Date());
    expect(calls.map((c) => String(c.variables.q).split(" OR ").length)).toEqual([6, 2, 1]);
  });

  it("keeps an eval-finding issue that cites no collected run, and drops it once the label is removed", async () => {
    const db = await seeded([1, 49144778847]);
    const calls: Gql[] = [];
    const labelled = (n: number, names: string[]) => issue(n, "Found in a local eval run.", { labels: { nodes: names.map((name) => ({ name })) } });
    const f = graphql(
      (q) =>
        String(q.variables.q).includes("label:eval-finding")
          ? search([labelled(10534, ["bug", "eval-finding"]), labelled(10535, ["bug"])])
          : search([]),
      calls,
    );
    expect(await collectEvalIssues(env(db), f, new Date())).toBe("1 eval issues (1 open), from 1 runs searched");
    expect(calls.map((c) => c.variables.q)).toEqual(["repo:amd/gaia is:issue 49144778847", "repo:amd/gaia is:issue label:eval-finding"]);
    expect(await db.prepare("SELECT number, runs FROM eval_issues").all()).toMatchObject({ results: [{ number: 10534, runs: "[]" }] });

    const unlabelled = graphql((q) =>
      q.query.includes("search(") ? search([]) : { data: { repository: { i10534: labelled(10534, ["bug"]) } } },
    );
    expect(await collectEvalIssues(env(db), unlabelled, new Date())).toBe(
      "0 eval issues (0 open), from 1 runs searched; 1 no longer cite an eval run or carry the eval-finding label, removed",
    );
  });

  it("re-reads stored issues by number, and drops ones GitHub no longer has", async () => {
    const db = await seeded([1, 49144778847]);
    await collectEvalIssues(env(db), graphql(() => search([issue(10541, "Run: 49144778847"), issue(10542, "Run: 49144778847")])), new Date());
    const f = graphql((q) =>
      q.query.includes("search(")
        ? search([])
        : {
            data: { repository: { i10541: issue(10541, "Run: 49144778847", { state: "CLOSED", stateReason: "COMPLETED", closedAt: "2026-12-14T00:00:00Z" }), i10542: null } },
            errors: [{ type: "NOT_FOUND", message: "Could not resolve to an Issue with the number of 10542." }],
          },
    );
    expect(await collectEvalIssues(env(db), f, new Date())).toBe("1 eval issues (0 open), from 1 runs searched; 1 no longer on GitHub (#10542), removed");
    expect((await db.prepare("SELECT number, state, state_reason FROM eval_issues").all()).results).toEqual([{ number: 10541, state: "CLOSED", state_reason: "COMPLETED" }]);
  });

  it("fails loudly without a token or on a GraphQL error", async () => {
    const db = await seeded([1, 49144778847]);
    await expect(collectEvalIssues({ ...env(db), GITHUB_TOKEN: undefined }, graphql(() => search([])), new Date())).rejects.toThrow(/needs a token: set the GITHUB_TOKEN secret/);
    await expect(collectEvalIssues(env(db), graphql(() => ({ errors: [{ message: "rate limited" }] })), new Date())).rejects.toThrow(/rate limited/);
    await expect(collectEvalIssues(env(db), async () => new Response("no", { status: 401 }), new Date())).rejects.toThrow(/HTTP 401.*GITHUB_TOKEN/);
  });
});
