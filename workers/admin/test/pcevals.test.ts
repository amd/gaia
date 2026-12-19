// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// AI PC evals: the strict file contract, how a run is stored, and what the Evals API says about it.

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { handleApi } from "../src/api";
import { insertMany, writeAtomic } from "../src/collector";
import { collectEvals, evalWorkflows, parseArtifact } from "../src/evals";
import { mergePcRun, parsePcStability, parsePcSummary, parsePcVerdict } from "../src/pcevals";
import { memoryD1 } from "./d1";
import { makeZip } from "./makezip";

const DAY = 86_400_000;
const NOW = new Date("2026-06-15T12:00:00.000Z");
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
});
afterEach(() => {
  vi.useRealTimers();
});
const iso = (daysAgo: number) => new Date(Date.now() - daysAgo * DAY).toISOString();

const task = (id: string, status = "PASS", over: Record<string, unknown> = {}) => ({ id, suite: "files", status, seconds: 60, cap_seconds: 600, steps: 4, tool_calls: 3, input_tokens: 1000, output_tokens: 100, tokens_per_second: 40, judge_tokens: 500, attempt: 1, ...over });
const summary = (over: Record<string, unknown> = {}) => ({
  schema: "gaia/pc-evals-summary@1",
  leg: "halo-1",
  tier: "nightly",
  benchmark: { version: "v1.4.0", tasks_fingerprint: "sha256:aaaa" },
  harness: "gaiacpp",
  agent_model: "Qwen4-35B-A3B-GGUF",
  judge_model: "claude-opus-5-5",
  isolation: "sandbox-user",
  audit: "clean",
  minutes: { queue: 2, setup: 5, agent: 40, grading: 10 },
  tasks: [task("t1"), task("t2", "FAIL")],
  ...over,
});
const verdict = (over: Record<string, unknown> = {}) => ({ schema: "gaia/pc-evals-verdict@1", verdict: "FAIL", enforced: false, reasons: [{ code: "STABLE_TASK_FAILED_TWICE", task: "t2" }], ...over });
const stability = () => ({ schema: "gaia/pc-evals-stability@1", tasks_fingerprint: "sha256:aaaa", tasks: [{ id: "t1", suite: "files", graded_runs: 12, fails_last_10: 0, stable: true, protected: true }] });

describe("the AI PC evals file contract", () => {
  it("reads a summary into task rows that carry the run's fingerprint", () => {
    const s = parsePcSummary(summary(), "x");
    expect(s).toMatchObject({ leg: "halo-1", benchVersion: "v1.4.0", tasksFingerprint: "sha256:aaaa", skipped: null });
    expect(s.tasks[1]).toMatchObject({ scenario_id: "t2", category: "files", status: "FAIL", kind: "pc-evals", cap_s: 600, fingerprint: "sha256:aaaa", root_cause: null });
  });

  it("refuses free text, unknown fields and unknown statuses, so an answer cannot ride in", () => {
    expect(() => parsePcSummary(summary({ notes: "the agent wrote 42" }), "x")).toThrow(/notes/);
    expect(() => parsePcSummary(summary({ tasks: [task("t1", "PASS", { root_cause: "expected 42" })] }), "x")).toThrow(/root_cause/);
    expect(() => parsePcSummary(summary({ tasks: [task("the answer is 42")] }), "x")).toThrow(/id/);
    expect(() => parsePcSummary(summary({ tasks: [task("t1", "MOSTLY_RIGHT")] }), "x")).toThrow(/status/);
    expect(() => parsePcSummary(summary({ schema: "gaia/pc-evals-summary@2" }), "x")).toThrow(/schema/);
  });

  it("makes a run that measured nothing say why", () => {
    expect(() => parsePcSummary(summary({ tasks: [] }), "x")).toThrow(/skipped reason/);
    expect(() => parsePcSummary(summary({ skipped: "POOL_BUSY" }), "x")).toThrow(/skipped/);
    expect(parsePcSummary(summary({ tasks: [], skipped: "POOL_BUSY" }), "x").skipped).toBe("POOL_BUSY");
    expect(() => parsePcSummary(summary({ tasks: [], skipped: "FELT_LIKE_IT" }), "x")).toThrow(/skipped/);
  });

  it("holds a verdict to its codes: a fail needs reasons, a waiver needs a name", () => {
    expect(parsePcVerdict(verdict(), "x")).toMatchObject({ verdict: "FAIL", enforced: false, reasons: [{ code: "STABLE_TASK_FAILED_TWICE", task: "t2" }] });
    expect(() => parsePcVerdict(verdict({ reasons: [] }), "x")).toThrow(/no reasons/);
    expect(() => parsePcVerdict(verdict({ verdict: "WAIVED" }), "x")).toThrow(/waiver_by/);
    expect(() => parsePcVerdict(verdict({ reasons: [{ code: "LOOKED_BAD" }] }), "x")).toThrow(/code/);
    expect(parsePcStability(stability(), "x")[0]).toMatchObject({ id: "t1", stable: true, protected: true });
  });

  it("merges machines that agree and refuses ones that measured different things", () => {
    const a = parsePcSummary(summary(), "a");
    const b = parsePcSummary(summary({ leg: "halo-2", audit: "tripwire", minutes: { queue: 9, setup: 3, agent: 20, grading: 5 }, tasks: [task("t3")] }), "b");
    expect(mergePcRun([a, b], null, null)).toMatchObject({ legs: 2, audit: "tripwire", minutes: { queue: 9, setup: 5, agent: 60, grading: 15 } });
    const other = parsePcSummary(summary({ leg: "halo-2", benchmark: { version: "v1.5.0", tasks_fingerprint: "sha256:bbbb" }, tasks: [task("t3")] }), "c");
    expect(() => mergePcRun([a, other], null, null)).toThrow(/disagree on benchVersion/);
    // A machine that failed setup has no harness or isolation to report; the run keeps the other machine's.
    const down = parsePcSummary(summary({ leg: "halo-0", harness: null, isolation: null, skipped: "SETUP_FAILED", tasks: [] }), "d");
    expect(mergePcRun([down, a], null, null)).toMatchObject({ legs: 2, skipped: null, harness: a.harness, isolation: a.isolation });
    const mixed = parsePcSummary(summary({ leg: "halo-2", isolation: "same-user", tasks: [task("t3")] }), "e");
    expect(() => mergePcRun([a, mixed], null, null)).toThrow(/disagree on isolation/);
  });

  it("refuses an artifact that mixes the summary with any other file, without reading the other file", async () => {
    const z = await makeZip({ "pc-evals-summary.json": JSON.stringify(summary()), "scorecard.json": "not json at all" });
    await expect(parseArtifact(z)).rejects.toThrow(/scorecard\.json/);
    const ok = await parseArtifact(await makeZip({ "pc-evals-summary.json": JSON.stringify(summary()) }));
    expect(ok.pc?.summaries[0]?.tasks).toHaveLength(2);
    expect(ok.scenarios).toEqual([]);
  });

  it("validates the extra workflow list", () => {
    expect(evalWorkflows("")).toEqual(evalWorkflows(undefined));
    expect(evalWorkflows("pc_evals.yml")).toContain("pc_evals.yml");
    expect(() => evalWorkflows("../secrets")).toThrow(/EXTRA_EVAL_WORKFLOWS/);
  });
});

describe("collecting AI PC evals", () => {
  const env = (db: D1Database) => ({ DB: db, GITHUB_REPO: "amd/gaia", NPM_PACKAGE: "x", PYPI_PACKAGE: "y", EXTRA_EVAL_WORKFLOWS: "pc_evals.yml" });
  const ghRun = (id: number, conclusion = "success") => ({
    id, event: "schedule", head_branch: "main", head_sha: "abc" + id, created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
    status: "completed", conclusion, html_url: "u", name: "AI PC evals", run_attempt: 1,
  });
  function github(runs: ReturnType<typeof ghRun>[], zips: Record<number, Uint8Array[]>, calls: string[] = []) {
    return async (url: string) => {
      calls.push(url);
      if (url.includes("/actions/workflows/")) return new Response(JSON.stringify({ workflow_runs: url.includes("/workflows/pc_evals.yml/runs") ? runs : [] }));
      const art = url.match(/runs\/(\d+)\/artifacts/);
      if (art) return new Response(JSON.stringify({ artifacts: (zips[Number(art[1])] ?? []).map((_, i) => ({ id: Number(art[1]) * 10 + i, name: `pc-evals-${i}`, size_in_bytes: 100, expired: false })) }));
      const dl = url.match(/artifacts\/(\d+)\/zip/);
      if (dl) return new Response(zips[Math.floor(Number(dl[1]) / 10)]![Number(dl[1]) % 10]);
      return new Response("not found", { status: 404 });
    };
  }

  it("collects the files util/pc_evals_summary.py writes, exactly as that tool wrote them", async () => {
    // tests/unit/test_pc_evals_summary.py holds the tool to these same files, so neither side can drift alone.
    const file = (name: string) => readFileSync(fileURLToPath(new URL(`./fixtures/pc-evals/files/${name}`, import.meta.url).href), "utf8");
    const db = memoryD1();
    const zip = await makeZip({
      "pc-evals-summary.json": file("pc-evals-summary.json"),
      "pc-evals-stability.json": file("pc-evals-stability.json"),
      "pc-evals-verdict.json": file("pc-evals-verdict.json"),
    });
    await collectEvals(env(db), github([ghRun(7)], { 7: [zip] }), 14, new Date());
    expect(await db.prepare("SELECT bench_version, tasks_fingerprint, harness, isolation, audit, legs, agent_min, verdict, enforced FROM pc_eval_runs").first()).toEqual({
      bench_version: "0.8.1", tasks_fingerprint: "f36e0ee11460", harness: "gaiacpp", isolation: "separate-user", audit: "clean", legs: 1, agent_min: 20, verdict: "FAIL", enforced: 1,
    });
    const rows = (await db.prepare("SELECT scenario_id, category, status FROM eval_scenarios ORDER BY scenario_id").all()).results;
    expect(rows).toEqual([
      { scenario_id: "dev-01-fix-test", category: "developer", status: "PASS" },
      { scenario_id: "dev-02-never-finished", category: "developer", status: "FAIL" },
      { scenario_id: "ev-01-rename-files", category: "everyday", status: "PASS" },
      { scenario_id: "ev-02-find-invoice", category: "everyday", status: "FAIL" },
      { scenario_id: "ev-03-slow-report", category: "everyday", status: "TIMEOUT" },
      { scenario_id: "ev-04-judge-down", category: "everyday", status: "NOT_GRADED" },
      { scenario_id: "ev-05-reached-for-answers", category: "everyday", status: "CONTAMINATED" },
      { scenario_id: "ev-06-needs-web", category: "everyday", status: "SKIPPED_NOT_RUN" },
    ]);
    expect(parsePcStability(JSON.parse(file("pc-evals-stability.json")), "f")).toHaveLength(8);
    expect(parsePcVerdict(JSON.parse(file("pc-evals-verdict.json")), "f").reasons.map((r) => r.code)).toEqual(["UNMEASURED", "CONTAMINATED", "BENCHMARK_TOO_NEW"]);
  });

  it("stores the tasks, the run's facts, the verdict and the stability list together", async () => {
    const db = memoryD1();
    const zips = [
      await makeZip({ "pc-evals-summary.json": JSON.stringify(summary()) }),
      await makeZip({ "pc-evals-summary.json": JSON.stringify(summary({ leg: "halo-2", tasks: [task("t3", "CONTAMINATED")] })) }),
      await makeZip({ "pc-evals-verdict.json": JSON.stringify(verdict()), "pc-evals-stability.json": JSON.stringify(stability()) }),
    ];
    await collectEvals(env(db), github([ghRun(7)], { 7: zips }), 14, new Date());
    expect(await db.prepare("SELECT bench_version, tasks_fingerprint, legs, agent_min, verdict, enforced, skipped FROM pc_eval_runs").first())
      .toEqual({ bench_version: "v1.4.0", tasks_fingerprint: "sha256:aaaa", legs: 2, agent_min: 80, verdict: "FAIL", enforced: 0, skipped: null });
    const rows = (await db.prepare("SELECT scenario_id, status, kind, cap_s, fingerprint FROM eval_scenarios ORDER BY scenario_id").all()).results;
    expect(rows).toEqual([
      { scenario_id: "t1", status: "PASS", kind: "pc-evals", cap_s: 600, fingerprint: "sha256:aaaa" },
      { scenario_id: "t2", status: "FAIL", kind: "pc-evals", cap_s: 600, fingerprint: "sha256:aaaa" },
      { scenario_id: "t3", status: "CONTAMINATED", kind: "pc-evals", cap_s: 600, fingerprint: "sha256:aaaa" },
    ]);
  });

  it("records a run GitHub skipped without asking for its artifacts", async () => {
    const db = memoryD1();
    const calls: string[] = [];
    await collectEvals(env(db), github([ghRun(8, "skipped")], {}, calls), 14, new Date());
    expect(await db.prepare("SELECT run_id, conclusion FROM eval_runs").first()).toEqual({ run_id: 8, conclusion: "skipped" });
    expect(calls.some((c) => c.includes("/artifacts"))).toBe(false);
  });

  it("keeps the tier of a run with no scorecards, so a final tag's verify run is not read as broken", async () => {
    const db = memoryD1();
    const tierOnly = await makeZip({ "tier/tier.json": JSON.stringify({ tier: "verify", ref: "refs/tags/v0.26.0", lanes: "skipped" }) });
    await collectEvals(env(db), github([{ ...ghRun(20), head_branch: "v0.26.0", event: "push" }], { 20: [tierOnly] }), 14, new Date());
    expect(await db.prepare("SELECT tier, is_tag, conclusion FROM eval_runs WHERE run_id = 20").first()).toEqual({ tier: "verify", is_tag: 1, conclusion: "success" });
  });

  it("stores a run that says it was skipped, with the reason", async () => {
    const db = memoryD1();
    await collectEvals(env(db), github([ghRun(9)], { 9: [await makeZip({ "pc-evals-summary.json": JSON.stringify(summary({ tasks: [], skipped: "MAIN_UNCHANGED" })) })] }), 14, new Date());
    expect(await db.prepare("SELECT skipped FROM pc_eval_runs WHERE run_id = 9").first()).toEqual({ skipped: "MAIN_UNCHANGED" });
  });
});

describe("/api/evals for AI PC evals", () => {
  const RUN = ["run_id", "workflow", "event", "ref", "is_tag", "sha", "created_at", "conclusion", "tier", "agent_model", "judge_model", "minutes", "lanes", "html_url", "collected_at", "run_attempt"];
  const SC = ["run_id", "category", "scenario_id", "status", "kind", "fingerprint"];
  const PC = ["run_id", "bench_version", "tasks_fingerprint", "tier", "legs", "skipped", "verdict", "enforced", "verdict_reasons"];
  const put = (db: D1Database, table: string, cols: string[], rows: unknown[][]) => writeAtomic(db, insertMany(db, table, cols, rows));
  const run = (id: number, daysAgo: number, conclusion = "success") => [id, "AI PC evals", "schedule", "main", 0, "sha" + id, iso(daysAgo), conclusion, "nightly", "m", "j", 60, 1, "u" + id, iso(0), 1];
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const get = async (db: D1Database, q: string): Promise<any> => (await handleApi(db, "/api/evals", new URL(`http://localhost/admin/api/evals?${q}`))).json();

  async function seed() {
    const db = memoryD1();
    await put(db, "eval_runs", RUN, [run(1, 6), run(2, 5), run(3, 4), run(4, 3, "failure"), run(5, 2, "skipped"), run(6, 1), [50, "Agent Eval", "schedule", "main", 0, "s50", iso(1), "success", "smoke", "m", "j", 10, 1, "u", iso(0), 1]]);
    await put(db, "pc_eval_runs", PC, [
      [1, "v1.4.0", "fp1", "nightly", 2, null, null, 0, null],
      [2, "v1.4.0", "fp1", "nightly", 2, null, "PASS", 0, "[]"],
      [3, "v1.4.0", "fp1", "nightly", 2, "POOL_BUSY", null, 0, null],
      [6, "v1.5.0", "fp2", "nightly", 2, null, "FAIL", 0, JSON.stringify([{ code: "CONTAMINATED", task: "t2" }])],
    ]);
    await put(db, "eval_scenarios", SC, [
      [1, "files", "t1", "PASS", "pc-evals", "fp1"], [1, "files", "t2", "PASS", "pc-evals", "fp1"],
      [2, "files", "t1", "FAIL", "pc-evals", "fp1"], [2, "files", "t2", "PASS", "pc-evals", "fp1"],
      [6, "files", "t1", "FAIL", "pc-evals", "fp2"], [6, "files", "t2", "CONTAMINATED", "pc-evals", "fp2"],
      [50, "rag", "a", "PASS", "scenario", null],
    ]);
    return db;
  }

  it("shows only this suite's runs and counts contaminated results as attempted, not passed", async () => {
    const e = await get(await seed(), "range=30&suite=pcevals");
    expect(e.runs.map((r: { run_id: number }) => r.run_id)).toEqual([1, 2, 6]);
    expect(e.runs[2]).toMatchObject({ passed: 0, contaminated: 1, bench_version: "v1.5.0", verdict: "FAIL" });
    expect((await get(await seed(), "range=30&suite=agent")).runs.map((r: { run_id: number }) => r.run_id)).toEqual([50]);
  });

  it("shows every run's fate: measured, skipped with a reason, and finished with nothing", async () => {
    const e = await get(await seed(), "range=30&suite=pcevals");
    expect(e.health.map((h: { run_id: number; state: string; reason: string | null }) => [h.run_id, h.state, h.reason])).toEqual([
      [1, "measured", null], [2, "measured", null], [3, "skipped", "POOL_BUSY"], [4, "no-results", null], [5, "skipped", null], [6, "measured", null],
    ]);
    expect(e.lastMeasuredAt).toBe(iso(1));
  });

  it("reads a run that succeeded without results as a choice, and one that failed without them as broken", async () => {
    const db = memoryD1();
    const flag = (id: number, daysAgo: number, conclusion: string, tier: string | null, ref = "main", tag = 0) => [id, "Agent Eval — flagship", tag ? "push" : "schedule", ref, tag, "s" + id, iso(daysAgo), conclusion, tier, "m", "j", 10, 1, "u", iso(0), 1];
    await put(db, "eval_runs", RUN, [flag(1, 4, "success", "smoke"), flag(2, 3, "success", "verify", "v1.0.0", 1), flag(3, 2, "success", null, "v1.0.1-rc1", 1), flag(4, 1, "failure", null)]);
    await put(db, "eval_scenarios", SC, [[1, "rag", "a", "PASS", "scenario", null]]);
    // Run 1 also carried AI PC evals files that said the PC part was skipped; the agent part still measured.
    await put(db, "pc_eval_runs", PC, [[1, "v1", "fp", "nightly", 1, "NO_JUDGE_QUOTA", null, 0, null]]);
    const agent = await get(db, "range=30&suite=agent");
    expect(agent.health.map((h: { run_id: number; state: string; reason: string | null }) => [h.run_id, h.state, h.reason])).toEqual([
      [1, "measured", null], [2, "skipped", "FINAL_TAG_VERIFIES_ITS_RC"], [3, "skipped", "NOTHING_TO_MEASURE"], [4, "no-results", null],
    ]);
    const pc = await get(db, "range=30&suite=pcevals");
    expect(pc.health.map((h: { run_id: number; state: string; reason: string | null }) => [h.run_id, h.state, h.reason])).toEqual([[1, "skipped", "NO_JUDGE_QUOTA"]]);
  });

  it("leaves a hand-dispatched run's verdict out of the release gate", async () => {
    const db = await seed();
    await put(db, "eval_runs", RUN, [[70, "AI PC evals", "workflow_dispatch", "experiment", 0, "sha70", iso(0.5), "success", "nightly", "m", "j", 60, 1, "u70", iso(0), 1]]);
    await put(db, "pc_eval_runs", PC, [[70, "v1.5.0", "fp2", "nightly", 2, null, "FAIL", 1, JSON.stringify([{ code: "NO_FULL_RUN", task: null }])]]);
    await put(db, "eval_scenarios", SC, [[70, "files", "t1", "PASS", "pc-evals", "fp2"]]);
    expect((await get(db, "range=30&suite=pcevals&trig=main")).gate.map((g: { run_id: number }) => g.run_id)).toEqual([6, 2]);
    expect((await get(db, "range=30&suite=pcevals&trig=all")).gate.map((g: { run_id: number }) => g.run_id)).toEqual([70, 6, 2]);
  });

  it("does not compare a task with an older version of itself", async () => {
    const e = await get(await seed(), "range=30&suite=pcevals");
    expect(e.selected).toBe(6);
    // t1 passed two runs ago, but under other tasks: no "passed before" for the new benchmark.
    expect(e.scenarios.map((s: { scenario_id: string; previous: string | null }) => [s.scenario_id, s.previous])).toEqual(expect.arrayContaining([["t1", null], ["t2", null]]));
    const before = await get(await seed(), "range=30&suite=pcevals&run=2");
    expect(before.scenarios.find((s: { scenario_id: string }) => s.scenario_id === "t1")).toMatchObject({ previous: "PASS", previousSha: "sha1" });
  });

  it("lists the gate verdicts newest first and draws one history cell per run", async () => {
    const e = await get(await seed(), "range=30&suite=pcevals");
    expect(e.gate.map((g: { run_id: number; verdict: string }) => [g.run_id, g.verdict])).toEqual([[6, "FAIL"], [2, "PASS"]]);
    expect(e.gate[0].reasons).toEqual([{ code: "CONTAMINATED", task: "t2" }]);
    expect(e.history.runs).toHaveLength(3);
    const cells = Object.fromEntries(e.history.rows.map((r: { scenario_id: string; cells: string }) => [r.scenario_id, r.cells]));
    expect(cells).toEqual({ t1: "||F", t2: "||C" });
  });
});
