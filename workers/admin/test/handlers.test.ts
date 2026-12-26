// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Endpoint tests against real SQLite: the SQL, the joins and the response shape the pages rely on.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { handleApi } from "../src/api";
import { insertMany, writeAtomic } from "../src/collector";
import { memoryD1 } from "./d1";

const DAY = 86_400_000;
// Freeze the clock the API reads too, so a run near midnight UTC can't split "today" between test and code.
const NOW = new Date("2026-06-15T12:00:00.000Z");
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
});
afterEach(() => {
  vi.useRealTimers();
});
const iso = (daysAgo: number) => new Date(Date.now() - daysAgo * DAY).toISOString();
const day = (daysAgo: number) => iso(daysAgo).slice(0, 10);
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const get = async (db: D1Database, path: string, q = ""): Promise<any> =>
  (await handleApi(db, path, new URL(`http://localhost/admin${path}?${q}`))).json();
const put = (db: D1Database, table: string, cols: string[], rows: unknown[][]) => writeAtomic(db, insertMany(db, table, cols, rows));

describe("/api/ci-trend", () => {
  it("echoes the branch and workflow it answered for, and counts only build runs on main", async () => {
    const db = memoryD1();
    await put(db, "workflow_runs", ["id", "workflow", "branch", "event", "status", "conclusion", "head_sha", "run_attempt", "created_at", "duration_s"], [
      [1, "Unit", "main", "push", "completed", "success", "a", 1, iso(1), 60],
      [2, "Unit", "main", "issues", "completed", "failure", "b", 1, iso(1), 60],
      [3, "Lint", "feature", "push", "completed", "failure", "c", 1, iso(1), 60],
    ]);
    const main = await get(db, "/api/ci-trend", "range=7&branch=main&workflow=Unit");
    expect(main).toMatchObject({ branch: "main", workflow: "Unit", workflows: ["Unit"] });
    expect(main.rows).toEqual([expect.objectContaining({ success: 1, failure: 0, total: 1 })]);
    const all = await get(db, "/api/ci-trend", "range=7&branch=all&workflow=");
    expect(all).toMatchObject({ branch: "all", workflow: "" });
    expect(all.rows[0]).toMatchObject({ success: 1, failure: 2, total: 3 });
  });
});

describe("/api/downloads", () => {
  it("says why it is empty before the first snapshot", async () => {
    expect(await get(memoryD1(), "/api/downloads", "range=30")).toMatchObject({ empty: true });
  });

  it("totals installs per release from the latest snapshot, keeps update checks apart, and derives daily downloads", async () => {
    const db = memoryD1();
    await put(db, "releases", ["tag", "published_at", "prerelease", "html_url"], [["v1.0.0", iso(20), 0, "u"]]);
    await put(db, "asset_snapshots", ["day", "tag", "asset", "downloads"], [
      [day(2), "v1.0.0", "gaia-windows-setup.exe", 100],
      [day(2), "v1.0.0", "latest.yml", 500],
      [day(1), "v1.0.0", "gaia-windows-setup.exe", 130],
      [day(1), "v1.0.0", "latest.yml", 900],
    ]);
    const d = await get(db, "/api/downloads", "range=30");
    expect(d.releases).toEqual([expect.objectContaining({ tag: "v1.0.0", install: 130, meta: 900, byOs: { Windows: 130 } })]);
    expect(d.daily).toEqual([expect.objectContaining({ day: day(1), install: 30, meta: 400 })]);
    expect(d.firstSnapshotDay).toBe(day(2));
  });

  it("gives the newest final release's installs per day, from zero on the day it shipped", async () => {
    const db = memoryD1();
    await put(db, "releases", ["tag", "published_at", "prerelease", "html_url"], [
      ["v1.0.0", iso(30), 0, "u"],
      ["v1.1.0", iso(2), 0, "u"],
      ["v1.2.0-rc1", iso(1), 1, "u"],
    ]);
    await put(db, "asset_snapshots", ["day", "tag", "asset", "downloads"], [
      [day(3), "v1.0.0", "gaia-windows-setup.exe", 100],
      [day(2), "v1.0.0", "gaia-windows-setup.exe", 110],
      [day(2), "v1.1.0", "gaia-windows-setup.exe", 40],
      [day(1), "v1.0.0", "gaia-windows-setup.exe", 111],
      [day(1), "v1.1.0", "gaia-windows-setup.exe", 70],
      [day(1), "v1.1.0", "latest.yml", 900],
      [day(1), "v1.2.0-rc1", "gaia-windows-setup.exe", 5],
    ]);
    const d = await get(db, "/api/downloads", "range=30");
    expect(d.latestDaily).toEqual({ tag: "v1.1.0", daily: [{ day: day(2), install: 40 }, { day: day(1), install: 30 }] });
  });

  it("treats a day the release is missing from as a gap, not as zero downloads", async () => {
    const db = memoryD1();
    await put(db, "releases", ["tag", "published_at", "prerelease", "html_url"], [
      ["v1.0.0", iso(30), 0, "u"],
      ["v1.1.0", iso(5), 0, "u"],
    ]);
    await put(db, "asset_snapshots", ["day", "tag", "asset", "downloads"], [
      [day(4), "v1.1.0", "gaia-windows-setup.exe", 100],
      [day(3), "v1.1.0", "gaia-windows-setup.exe", 150],
      [day(2), "v1.0.0", "gaia-windows-setup.exe", 500],
      [day(1), "v1.1.0", "gaia-windows-setup.exe", 170],
    ]);
    const d = await get(db, "/api/downloads", "range=30");
    expect(d.latestDaily.daily).toEqual([{ day: day(3), install: 50 }]);
  });

  it("has no per-day figures before any final release", async () => {
    const db = memoryD1();
    await put(db, "releases", ["tag", "published_at", "prerelease", "html_url"], [["v1.0.0-rc1", iso(2), 1, "u"]]);
    await put(db, "asset_snapshots", ["day", "tag", "asset", "downloads"], [[day(1), "v1.0.0-rc1", "gaia-windows-setup.exe", 3]]);
    expect((await get(db, "/api/downloads", "range=30")).latestDaily).toBeNull();
  });
});

describe("/api/traction", () => {
  it("returns GitHub's headline counts and the dated running totals", async () => {
    const db = memoryD1();
    await put(db, "repo_snapshots", ["day", "stars", "forks", "open_issues"], [[day(0), 12, 3, 1]]);
    await put(db, "star_daily", ["day", "n"], [[day(3), 10], [day(1), 2]]);
    const t = await get(db, "/api/traction", "range=30");
    expect(t).toMatchObject({ starsHeadline: 12, forksHeadline: 3 });
    expect(t.stars.at(-1)).toMatchObject({ day: day(0), total: 12 });
    expect(t.stars.find((r: { day: string }) => r.day === day(1))).toMatchObject({ added: 2, total: 12 });
  });
});

describe("/api/momentum", () => {
  it("leaves hidden people out of every number, and compares with the window before", async () => {
    const db = memoryD1();
    await put(db, "items", ["number", "kind", "created_at", "closed_at", "merged_at", "assoc", "author"], [
      [1, "pr", iso(3), iso(2), iso(2), "MEMBER", "alice"],
      [2, "pr", iso(3), iso(2), iso(2), "NONE", "bob"],
      [3, "pr", iso(40), iso(39), iso(39), "NONE", "bob"],
    ]);
    await put(db, "commits", ["sha", "day", "author", "at"], [["a", day(2), "alice", iso(2)], ["b", day(2), "bob", iso(2)]]);
    const everyone = await get(db, "/api/momentum", "range=30");
    expect(everyone.summary).toMatchObject({ prsMerged: 2, commits: 2, contributors: 2 });
    expect(everyone.previous).toMatchObject({ prsMerged: 1 });
    const noAlice = await get(db, "/api/momentum", "range=30&exclude=Alice");
    expect(noAlice.summary).toMatchObject({ prsMerged: 1, commits: 1, contributors: 1 });
    expect(noAlice.people.exclude).toEqual(["alice"]);
  });
});

describe("windows end at the last collection", () => {
  it("counts the last N days up to when the data was collected, not up to now", async () => {
    const db = memoryD1();
    // Collected 2 days ago; a PR merged 8 days ago is inside "the last 7 days" of that data, though not of the 7 days before now.
    await put(db, "collect_log", ["finished_at", "source", "ok", "detail"], [[iso(2), "issues", 1, "ok"], [iso(2), "commits", 1, "ok"]]);
    await put(db, "items", ["number", "kind", "created_at", "closed_at", "merged_at", "assoc", "author"], [[1, "pr", iso(8.5), iso(8), iso(8), "NONE", "carol"]]);
    expect((await get(db, "/api/momentum", "range=7")).summary.prsMerged).toBe(1);
  });
});

describe("/api/momentum core and outside split", () => {
  it("splits people's PRs by core team and outside, ignores the people filter, and counts open bot issues", async () => {
    const db = memoryD1();
    await put(db, "items", ["number", "kind", "created_at", "closed_at", "merged_at", "assoc", "author"], [
      [1, "pr", iso(3), iso(2), iso(2), "CONTRIBUTOR", "alice"],
      [2, "pr", iso(4), iso(2), iso(2), "NONE", "carol"],
      [3, "pr", iso(3), iso(2), iso(2), "NONE", "dependabot[bot]"],
      [4, "issue", iso(3), null, null, "NONE", "github-actions[bot]"],
      [5, "issue", iso(3), null, null, "NONE", "carol"],
    ]);
    const m = await get(db, "/api/momentum", "range=30&core=Alice&exclude=alice");
    expect(m.split.core).toMatchObject({ prsMerged: 1, medianDaysToMerge: 1 });
    expect(m.split.outside).toMatchObject({ prsMerged: 1, medianDaysToMerge: 2, openIssues: 1 });
    expect(m.botOpenIssues).toBe(1);
  });

  it("lists pending contributors: people with something open, grouped by core team and outside", async () => {
    const db = memoryD1();
    await put(db, "items", ["number", "kind", "created_at", "closed_at", "merged_at", "assoc", "author", "draft"], [
      [1, "pr", iso(20), null, null, "NONE", "carol", 0],
      [2, "issue", iso(5), null, null, "NONE", "carol", null],
      [3, "issue", iso(4), null, null, "NONE", "dave", null],
      [4, "pr", iso(3), null, null, "NONE", "alice-work", 0],
      [5, "pr", iso(3), iso(2), iso(2), "NONE", "erin", 0],
      [6, "issue", iso(3), null, null, "NONE", "github-actions[bot]", null],
      [7, "pr", iso(6), null, null, "NONE", "fay", 1],
    ]);
    // The people filter hides carol from the page's other numbers; she is still waiting.
    const m = await get(db, "/api/momentum", "range=30&core=" + encodeURIComponent("alice+alice-work") + "&exclude=carol");
    expect(m.pending.people).toEqual([
      { author: "carol", accounts: ["carol"], core: false, openPrs: 1, openIssues: 1, oldestPr: iso(20), oldestIssue: iso(5) },
      { author: "alice", accounts: ["alice-work"], core: true, openPrs: 1, openIssues: 0, oldestPr: iso(3), oldestIssue: null },
      { author: "dave", accounts: ["dave"], core: false, openPrs: 0, openIssues: 1, oldestPr: null, oldestIssue: iso(4) },
    ]);
    expect(m.pending.daily.at(-1)).toEqual({ day: day(0), outsidePr: 1, outsideIssue: 1, corePr: 1, coreIssue: 0 });
    // The core team and outside table still reads the same team from the grouped form.
    expect(m.split.core.openPrs).toBe(1);
  });
});

describe("/api/growth", () => {
  it("counts maintainers as core even when GitHub labels them contributors, and compares with the window before", async () => {
    const db = memoryD1();
    await put(db, "star_daily", ["day", "n"], [[day(10), 100], [day(7), 1000], [day(6), 4], [day(5), 6]]);
    await put(db, "items", ["number", "kind", "created_at", "closed_at", "merged_at", "assoc", "author"], [
      [1, "pr", iso(4), iso(3), iso(3), "CONTRIBUTOR", "alice"],
      [2, "pr", iso(4), iso(3), iso(3), "FIRST_TIME_CONTRIBUTOR", "carol"],
    ]);
    await put(db, "commits", ["sha", "day", "author", "at"], [["a", day(3), "alice", iso(3)]]);
    const g = await get(db, "/api/growth", "range=7&core=Alice");
    // Seven whole days ending today: six days ago is in, seven days ago is not.
    expect(g).toMatchObject({ from: day(6), days: 7 });
    expect(g.current).toMatchObject({ stars: 10, starGrowth: 10 / 1100, prsMerged: 2, externalShare: 0.5, active: 2, newContributors: 2 });
    expect(g.previous).toMatchObject({ stars: 1100, starGrowth: null, active: 0 });
    // Periods reach back before the range (here to the first data, 10 days ago), for the page's momentum baseline.
    expect(g.periods[0].start <= day(10)).toBe(true);
    const all = await get(db, "/api/growth", "range=all");
    expect(all).toMatchObject({ from: day(10), days: 11, previous: null, gran: "month" });
    expect((await get(db, "/api/growth", "range=1")).days).toBe(2);
    expect(g.gran).toBe("week");
    expect((await get(db, "/api/growth", "range=7")).current.externalShare).toBe(1);
  });
});

describe("/api/growth community engagement", () => {
  it("withholds first-response figures until comments are collected, then times outside items to the core team's first answer", async () => {
    const db = memoryD1();
    await put(db, "items", ["number", "kind", "created_at", "closed_at", "merged_at", "assoc", "author"], [
      [1, "issue", iso(5), null, null, "NONE", "carol"],
      [2, "pr", iso(4), iso(3), iso(3), "CONTRIBUTOR", "carol"],
      [3, "pr", iso(4), iso(3.5), iso(3.5), "CONTRIBUTOR", "dave"],
      [4, "pr", iso(4), iso(3), iso(3), "CONTRIBUTOR", "alice"],
    ]);
    const before = await get(db, "/api/growth", "range=7&core=alice");
    expect(before.responses).toBeNull();
    expect(before.funnel).toMatchObject({ people: 2, openedPr: 2, merged: 2, issueFirst: 1, issueThenPr: 1 });
    expect(before.concentration).toMatchObject({ merged: 2, people: 2, topTwoShare: null });
    await put(db, "item_responses", ["number", "login", "assoc", "at"], [[1, "alice", "CONTRIBUTOR", iso(4.5)]]);
    await put(db, "collect_log", ["finished_at", "source", "ok", "detail"], [[iso(0), "comments", 1, ""], [iso(0), "issues", 1, ""]]);
    const g = await get(db, "/api/growth", "range=7&core=alice");
    expect(g.responses.current.issue).toEqual({ opened: 1, medianHours: 12, within2d: 1, waiting: 0 });
    expect(g.responses.current.pr).toMatchObject({ opened: 2, medianHours: 18 });
    expect(g.responses.periods.length).toBeGreaterThan(0);
  });
});

describe("/api/growth newcomer retention", () => {
  it("does not count a newcomer's own PR landing as a commit as coming back", async () => {
    const db = memoryD1();
    await put(db, "items", ["number", "kind", "created_at", "closed_at", "merged_at", "assoc", "author"], [
      [1, "pr", iso(120), iso(117), iso(117), "NONE", "erin"],
      [2, "pr", iso(130), iso(129), iso(129), "NONE", "finn"],
      [3, "pr", iso(110), null, null, "NONE", "finn"],
    ]);
    await put(db, "commits", ["sha", "day", "author", "at"], [["e", day(117), "erin", iso(117)]]);
    expect((await get(db, "/api/growth", "range=30")).newcomers).toEqual({ cohort: 2, returned: 1, rate: 0.5 });
  });
});

describe("/api/evals", () => {
  const RUN = ["run_id", "workflow", "event", "ref", "is_tag", "sha", "created_at", "conclusion", "tier", "agent_model", "judge_model", "minutes", "lanes", "html_url", "collected_at", "run_attempt"];
  const SC = ["run_id", "category", "scenario_id", "lane", "status", "score", "elapsed_s", "cost_usd", "tps", "ttft_s", "input_tokens", "output_tokens", "tool_calls", "turns", "root_cause", "kind"];
  const run = (id: number, daysAgo: number, conclusion = "success", tier = "smoke") =>
    [id, "Agent Eval", "schedule", "main", 0, "sha" + id, iso(daysAgo), conclusion, tier, "m", "j", 10, 1, "u", iso(0), 1];
  const sc = (id: number, cat: string, scen: string, status: string) => [id, cat, scen, "l1", status, 8, 30, null, null, null, null, null, null, null, null, "scenario"];

  async function seed() {
    const db = memoryD1();
    await put(db, "eval_runs", RUN, [run(1, 5), run(2, 3, "cancelled"), run(3, 1)]);
    await put(db, "eval_scenarios", SC, [
      sc(1, "rag", "a", "PASS"), sc(1, "code", "b", "PASS"),
      sc(2, "rag", "a", "FAIL"),
      sc(3, "rag", "a", "FAIL"), sc(3, "code", "b", "PASS"),
    ]);
    return db;
  }

  it("leaves cancelled runs out, selects the newest shown run, and compares each scenario with the last comparable run", async () => {
    const e = await get(await seed(), "/api/evals", "range=30");
    expect(e.runs.map((r: { run_id: number }) => r.run_id)).toEqual([1, 3]);
    expect(e.selected).toBe(3);
    expect(e.scenarios.find((s: { scenario_id: string }) => s.scenario_id === "a")).toMatchObject({ status: "FAIL", previous: "PASS", previousRun: 1 });
  });

  it("falls back to the newest run when the requested one is not shown", async () => {
    expect((await get(await seed(), "/api/evals", "range=30&run=2")).selected).toBe(3);
    expect((await get(await seed(), "/api/evals", "range=30&run=1")).selected).toBe(1);
  });

  it("narrows counts to a category without changing a run's tier", async () => {
    const e = await get(await seed(), "/api/evals", "range=30&cat=rag");
    expect(e.runs.map((r: { scenarios: number; tierLabel: string }) => [r.scenarios, r.tierLabel])).toEqual([[1, "smoke"], [1, "smoke"]]);
    expect(e.scenarios).toEqual([expect.objectContaining({ category: "rag" })]);
    expect(e.categoriesAvailable).toEqual(["code", "rag"]);
  });

  async function seedHarnesses() {
    const db = memoryD1();
    const cols = [...RUN, "harness"];
    await put(db, "eval_runs", cols, [
      [...run(1, 5), "gaiapy"],
      [...run(2, 3), "gaiacpp"],
      [...run(3, 1), "gaiapy"],
    ]);
    await put(db, "eval_scenarios", SC, [sc(1, "rag", "a", "FAIL"), sc(2, "rag", "a", "PASS"), sc(3, "rag", "a", "PASS")]);
    await put(db, "eval_baselines", ["harness", "model", "dir", "scorecards", "eval_model", "source_run", "commit_sha", "captured_on", "checked_at"], [
      ["gaiapy", "m", "tests/fixtures/eval_baselines/py", 27, "claude-sonnet-4-6", "https://github.com/amd/gaia/actions/runs/1", "abc", "2026-10-03", iso(0)],
      ["gaiacpp", "m", "tests/fixtures/eval_baselines/cpp", 0, "claude-sonnet-4-6", null, null, null, iso(0)],
    ]);
    await put(db, "eval_issues", ["number", "title", "state", "state_reason", "created_at", "closed_at", "html_url", "runs", "prs", "checked_at"], [
      [10, "Found on gaiacpp", "OPEN", null, iso(1), null, "https://github.com/amd/gaia/issues/10", "[2]", '[{"number":11,"state":"OPEN","url":"u","title":"fix"}]', iso(0)],
      [9, "Fixed", "CLOSED", "COMPLETED", iso(2), iso(1), "https://github.com/amd/gaia/issues/9", "[1,3]", "[]", iso(0)],
    ]);
    return db;
  }

  it("compares a run only with earlier runs of the same harness and model", async () => {
    const e = await get(await seedHarnesses(), "/api/evals", "range=30");
    expect(e.selected).toBe(3);
    // Run 2 (gaiacpp) is newer than run 1 but is a different agent; the previous result comes from run 1.
    expect(e.scenarios[0]).toMatchObject({ status: "PASS", previous: "FAIL", previousRun: 1 });
    expect(e.focus).toEqual({ harness: "gaiapy", agent_model: "m", hardware: "Strix Halo" });
  });

  it("filters by harness and says which runs have no baseline to be compared against", async () => {
    const e = await get(await seedHarnesses(), "/api/evals", "range=30&harness=gaiacpp");
    expect(e.runs.map((r: { run_id: number; harness: string; baselineScorecards: number }) => [r.run_id, r.harness, r.baselineScorecards])).toEqual([[2, "gaiacpp", 0]]);
    expect(e.scenarios[0]).toMatchObject({ previous: null });
    expect(e.baselines.map((b: { harness: string; scorecards: number }) => [b.harness, b.scorecards])).toEqual([["gaiacpp", 0], ["gaiapy", 27]]);
  });

  it("lists eval issues open first, with their fix pull requests and the harness and model they were found on", async () => {
    const e = await get(await seedHarnesses(), "/api/evals", "range=30");
    expect(e.issues.map((i: { number: number; state: string; configs: string[]; runs: number[] }) => [i.number, i.state, i.configs, i.runs])).toEqual([
      [10, "OPEN", ["gaiacpp|m|Strix Halo"], [2]],
      [9, "CLOSED", ["gaiapy|m|Strix Halo"], [1, 3]],
    ]);
    expect(e.issues[0].prs).toEqual([{ number: 11, state: "OPEN", url: "u", title: "fix" }]);
  });
});
