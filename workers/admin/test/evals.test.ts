// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from "vitest";
import { parseAgentScorecard, parseArtifact, parseTasksScorecard } from "../src/evals";
import {
  categoryBreakdown,
  filterRuns,
  parseFilter,
  runKind,
  scenarioDetails,
  scenarioReliability,
  summarizeRuns,
  type EvalRunRow,
  type EvalScenarioRow,
} from "../src/evalstats";
import { listZip, readText } from "../src/zip";
import { makeZip } from "./makezip";

const scenario = (over: Record<string, unknown> = {}) => ({
  scenario_id: "files_sandbox_refusal_system",
  status: "PASS",
  overall_score: 8.95,
  elapsed_s: 195.9,
  category: "gaia_files",
  cost_estimate: { turns: 3, estimated_usd: 0.11 },
  claude_usage: { roles: { driver: { cost_usd: 0.2 }, judge: { cost_usd: 0.03 } } },
  turns: [{}, {}, {}],
  root_cause: null,
  performance_summary: { avg_tokens_per_second: 41.6, avg_time_to_first_token: 2.345, total_input_tokens: 24349, total_output_tokens: 895, total_tool_calls: 5 },
  tool_usage: { total_tool_calls: 5 },
  ...over,
});

describe("zip reader", () => {
  it("reads deflated and stored entries", async () => {
    for (const deflate of [true, false]) {
      const z = await makeZip({ "a/scorecard.json": '{"x":1}', "b.txt": "hello" }, deflate);
      const entries = listZip(z);
      expect(entries.map((e) => e.name)).toEqual(["a/scorecard.json", "b.txt"]);
      expect(await readText(z, entries[1]!)).toBe("hello");
    }
  });

  it("rejects something that is not a zip", () => {
    expect(() => listZip(new Uint8Array(100))).toThrow(/Not a zip/);
  });
});

describe("parseAgentScorecard", () => {
  it("maps a real scorecard record", () => {
    const [r] = parseAgentScorecard({ scenarios: [scenario()] }, "gaia_files", "smoke-1");
    expect(r).toEqual({
      category: "gaia_files", scenario_id: "files_sandbox_refusal_system", lane: "smoke-1", status: "PASS", score: 8.95,
      elapsed_s: 195.9, cost_usd: 0.23, tps: 41.6, ttft_s: 2.345, input_tokens: 24349, output_tokens: 895, tool_calls: 5,
      turns: 3, root_cause: null, kind: "scenario",
    });
  });

  it("takes the cost the Claude CLI billed, never the driver's own estimate", () => {
    const [billed] = parseAgentScorecard({ scenarios: [scenario()] }, "gaia_files", null);
    expect(billed!.cost_usd).toBeCloseTo(0.23);
    const [none] = parseAgentScorecard({ scenarios: [scenario({ claude_usage: undefined })] }, "gaia_files", null);
    expect(none!.cost_usd).toBeNull();
  });

  it("reads real gaiacpp and gaiapy scorecards", async () => {
    const { readFileSync } = await import("node:fs");
    const { fileURLToPath } = await import("node:url");
    const { dirname, join } = await import("node:path");
    for (const harness of ["gaiacpp", "gaiapy"]) {
      const sc = JSON.parse(readFileSync(join(dirname(fileURLToPath(import.meta.url)), "fixtures", `scorecard-${harness}.json`), "utf8"));
      const z = await makeZip({ "lane-status.json": JSON.stringify({ lane: "conversation", tier: "targeted", agent_model: "Qwen4-35B-A3B-GGUF" }), "adversarial/scorecard.json": JSON.stringify(sc) });
      const p = await parseArtifact(z);
      expect(p).toMatchObject({ harness, agentModel: "Qwen4-35B-A3B-GGUF", judgeModel: "claude-sonnet-4-6", tier: "targeted" });
      expect(p.scenarios.map((r) => [r.category, r.scenario_id, r.root_cause])).toEqual([["adversarial", "empty_file", null], ["adversarial", "large_document", null]]);
      expect(p.scenarios.every((r) => r.cost_usd != null && r.cost_usd > 0 && r.tps != null && r.turns != null)).toBe(true);
    }
  });

  it("treats a literal \"null\" root cause as no root cause", () => {
    const [r] = parseAgentScorecard({ scenarios: [scenario({ root_cause: "null" })] }, "gaia_files", null);
    expect(r!.root_cause).toBeNull();
  });

  it("falls back to the directory for the category and caps long root causes", () => {
    const [r] = parseAgentScorecard({ scenarios: [scenario({ category: undefined, root_cause: "x".repeat(500) })] }, "dir_cat", null);
    expect(r!.category).toBe("dir_cat");
    expect(r!.root_cause!.length).toBe(300);
  });
});

describe("parseTasksScorecard", () => {
  it("counts a model backend that never answered as an infrastructure error, not a failure", () => {
    const rows = parseTasksScorecard({
      suite: "swebench",
      tasks: [
        { id: "a", passed: false, error: "model backend failed: The selected cloud model is unavailable (HTTP 404).", output_tokens: 0, wall_seconds: 4, steps: 1 },
        { id: "b", passed: false, error: null, output_tokens: 900, wall_seconds: 400 },
        { id: "c", passed: true, wall_seconds: 300, cost_usd: 0.12 },
        { id: "d", passed: false, timed_out: true },
      ],
    });
    expect(rows.map((r) => [r.scenario_id, r.status])).toEqual([["a", "INFRA_ERROR"], ["b", "FAIL"], ["c", "PASS"], ["d", "TIMEOUT"]]);
    expect(rows[0]!.category).toBe("swebench");
  });
});

describe("parseArtifact", () => {
  it("reads lane, tier, models and every category's scorecard from an artifact", async () => {
    const z = await makeZip({
      "lane-status.json": JSON.stringify({ lane: "smoke-1", tier: "smoke", agent_model: "Qwen3.6-35B-A3B-GGUF" }),
      "lane-timing.json": JSON.stringify({ lane: "smoke-1", total_minutes: 29.7 }),
      "gaia_files/scorecard.json": JSON.stringify({ config: { model: "claude-sonnet-4-6" }, scenarios: [scenario()] }),
      "gaia_files/traces/x.json": "{not json and not read}",
      "gaia_web/scorecard.json": JSON.stringify({ scenarios: [scenario({ scenario_id: "web_fetch", category: "gaia_web", status: "FAIL" })] }),
    });
    const p = await parseArtifact(z);
    expect(p).toMatchObject({ tier: "smoke", agentModel: "Qwen3.6-35B-A3B-GGUF", judgeModel: "claude-sonnet-4-6", laneMinutes: 29.7 });
    expect(p.scenarios.map((s) => [s.category, s.status, s.lane])).toEqual([["gaia_files", "PASS", "smoke-1"], ["gaia_web", "FAIL", "smoke-1"]]);
  });

  it("takes the release tag from tier.json", async () => {
    const z = await makeZip({ "tier.json": JSON.stringify({ tier: "smoke", ref: "refs/tags/v0.25.2-rc1", agent_model: "Q" }) });
    expect(await parseArtifact(z)).toMatchObject({ ref: "refs/tags/v0.25.2-rc1", tier: "smoke", scenarios: [] });
  });

  it("refuses an artifact whose scorecards name two harnesses or two agent models", async () => {
    const card = (harness: string, agent_model = "Q") => JSON.stringify({ config: { harness, agent_model }, scenarios: [scenario()] });
    await expect(parseArtifact(await makeZip({ "a/scorecard.json": card("gaiacpp"), "b/scorecard.json": card("gaiapy") }))).rejects.toThrow(/disagree on the harness \(gaiacpp and gaiapy\)/);
    await expect(parseArtifact(await makeZip({ "lane-status.json": JSON.stringify({ lane: "l", agent_model: "Gemma" }), "a/scorecard.json": card("gaiapy", "Qwen") }))).rejects.toThrow(/agent model/);
  });

  it("names the artifact problem when a scorecard is not valid JSON", async () => {
    const z = await makeZip({ "cat/scorecard.json": "{broken" });
    await expect(parseArtifact(z)).rejects.toThrow();
  });
});

const run = (id: number, at: string, over: Partial<EvalRunRow> = {}): EvalRunRow => ({
  run_id: id, workflow: "Agent Eval — flagship", event: "schedule", ref: "main", is_tag: 0, sha: "abc" + id, created_at: at,
  conclusion: "success", tier: "full", agent_model: "Q", harness: "gaiapy", judge_model: "claude", minutes: 30, html_url: "u", ...over,
});
const row = (runId: number, sid: string, status: string, over: Partial<EvalScenarioRow> = {}): EvalScenarioRow => ({
  run_id: runId, category: "cat", scenario_id: sid, status, score: status === "PASS" ? 9 : 3, elapsed_s: 100, cost_usd: 0.1,
  tps: 40, ttft_s: 2, input_tokens: 10, output_tokens: 5, tool_calls: 2, turns: 3, root_cause: null, kind: "scenario", ...over,
});

describe("runKind", () => {
  it("names triggers", () => {
    expect(runKind({ event: "push", is_tag: 1, ref: "v0.25.2-rc1", tier: "smoke" })).toBe("Release candidate");
    expect(runKind({ event: "push", is_tag: 1, ref: "v0.25.1", tier: null })).toBe("Release");
    expect(runKind({ event: "schedule", is_tag: 0, ref: "main", tier: "full" })).toBe("Nightly");
    expect(runKind({ event: "pull_request", is_tag: 0, ref: "x", tier: null })).toBe("Pull request");
  });
});

describe("summarizeRuns", () => {
  it("computes pass rate over everything attempted and judged pass rate without infra noise", () => {
    const [s] = summarizeRuns(
      [run(1, "2026-10-01T00:00:00Z")],
      [row(1, "a", "PASS"), row(1, "b", "FAIL"), row(1, "c", "TIMEOUT"), row(1, "d", "INFRA_ERROR")],
    );
    expect(s).toMatchObject({ scenarios: 4, passed: 1, failed: 1, timeout: 1, infra: 1, passRate: 0.25, judgedPassRate: 0.5, kind: "Nightly" });
    expect(s!.costUsd).toBeCloseTo(0.4);
  });

  it("leaves skipped scenarios out of the pass rate and infers the tier of older runs", () => {
    const rows = [row(1, "a", "PASS"), row(1, "b", "SKIPPED_NO_MODEL")];
    const [s] = summarizeRuns([run(1, "2026-10-01T00:00:00Z", { tier: null })], rows);
    expect(s).toMatchObject({ passRate: 1, skipped: 1, other: 0, tierLabel: "partial" });
  });

  it("counts NOT_RUN scenarios as never attempted, like skipped ones", () => {
    const [s] = summarizeRuns([run(1, "2026-10-01T00:00:00Z")], [row(1, "a", "PASS"), row(1, "b", "FAIL"), row(1, "c", "NOT_RUN")]);
    expect(s).toMatchObject({ passRate: 0.5, skipped: 1, other: 0 });
  });

  it("keeps task-suite results out of a scenario run's pass rate (the v0.25.1-rc2 case)", () => {
    const rows = [row(1, "a", "PASS"), row(1, "b", "FAIL"), row(1, "t1", "PASS", { kind: "task", category: "everyday" }), row(1, "t2", "PASS", { kind: "task", category: "therock" })];
    const [s] = summarizeRuns([run(1, "2026-10-01T00:00:00Z")], rows);
    expect(s).toMatchObject({ scenarios: 2, passed: 1, passRate: 0.5, measures: "scenarios", tasks: 2, tasksPassed: 2 });
  });

  it("measures a task-only run (SWE-bench) by its tasks", () => {
    const [s] = summarizeRuns([run(1, "2026-10-01T00:00:00Z")], [row(1, "t1", "FAIL", { kind: "task" }), row(1, "t2", "INFRA_ERROR", { kind: "task" })]);
    expect(s).toMatchObject({ scenarios: 2, measures: "tasks", tasks: 0, infra: 1 });
  });

  it("drops runs with no scenarios and orders by time", () => {
    const out = summarizeRuns([run(2, "2026-10-02T00:00:00Z"), run(1, "2026-10-01T00:00:00Z"), run(3, "2026-10-03T00:00:00Z")], [row(2, "a", "PASS"), row(1, "a", "FAIL")]);
    expect(out.map((r) => r.run_id)).toEqual([1, 2]);
  });
});

describe("scenarioDetails", () => {
  it("shows each scenario's status in the latest earlier comparable run that ran it", () => {
    const earlier = [run(1, "2026-10-01T00:00:00Z"), run(2, "2026-10-02T00:00:00Z")];
    const earlierRows = [row(1, "a", "PASS"), row(2, "a", "FAIL"), row(1, "b", "PASS")];
    const sel = [row(3, "a", "PASS"), row(3, "new", "FAIL"), row(3, "b", "FAIL")];
    expect(scenarioDetails(sel, earlier, earlierRows).map((x) => [x.scenario_id, x.status, x.previous, x.previousRun])).toEqual([
      ["a", "PASS", "FAIL", 2],
      ["b", "FAIL", "PASS", 1],
      ["new", "FAIL", null, null],
    ]);
  });

  it("ignores rows from runs the caller did not pass as comparable", () => {
    const d = scenarioDetails([row(3, "a", "FAIL")], [run(1, "2026-10-01T00:00:00Z")], [row(1, "a", "PASS"), row(2, "a", "FAIL")]);
    expect(d[0]!.previousRun).toBe(1);
  });
});

describe("scenarioReliability", () => {
  it("ranks the least reliable scenarios first and marks flaky ones", () => {
    const runs = [run(1, "2026-10-01T00:00:00Z"), run(2, "2026-10-02T00:00:00Z")];
    const out = scenarioReliability(runs, [row(1, "a", "PASS"), row(2, "a", "FAIL"), row(1, "b", "FAIL"), row(2, "b", "FAIL"), row(1, "c", "PASS"), row(2, "c", "PASS")]);
    expect(out.map((r) => [r.scenario_id, r.passRate, r.flaky, r.lastStatus])).toEqual([["b", 0, false, "FAIL"], ["a", 0.5, true, "FAIL"], ["c", 1, false, "PASS"]]);
  });

  it("keeps each harness and model apart, so gaiacpp and gaiapy are never pooled", () => {
    const runs = [run(1, "2026-10-01T00:00:00Z", { harness: "gaiacpp" }), run(2, "2026-10-02T00:00:00Z"), run(3, "2026-10-03T00:00:00Z", { agent_model: "Gemma" })];
    const out = scenarioReliability(runs, [row(1, "a", "FAIL"), row(2, "a", "PASS"), row(3, "a", "PASS")]);
    expect(out.map((r) => [r.harness, r.agent_model, r.runs, r.passRate, r.flaky])).toEqual([["gaiacpp", "Q", 1, 0, false], ["gaiapy", "Q", 1, 1, false], ["gaiapy", "Gemma", 1, 1, false]]);
  });

  it("does not count infrastructure errors as failures or as flakiness", () => {
    const runs = [run(1, "2026-10-01T00:00:00Z"), run(2, "2026-10-02T00:00:00Z")];
    const [r] = scenarioReliability(runs, [row(1, "a", "PASS"), row(2, "a", "INFRA_ERROR")]);
    expect(r).toMatchObject({ passRate: 1, flaky: false, failed: 0, notJudged: 1, lastStatus: "INFRA_ERROR" });
  });
});

describe("categoryBreakdown", () => {
  it("compares each category with the previous run that measured it", () => {
    const earlier = [run(1, "2026-10-01T00:00:00Z"), run(2, "2026-10-02T00:00:00Z")];
    const earlierRows = [row(1, "a", "PASS", { category: "x" }), row(2, "b", "FAIL", { category: "y" })];
    const sel = [row(3, "a", "FAIL", { category: "x" }), row(3, "b", "PASS", { category: "y" })];
    expect(categoryBreakdown(sel, earlier, earlierRows).map((c) => [c.category, c.passRate, c.prevPassRate])).toEqual([["x", 0, 1], ["y", 1, 0]]);
  });

  it("leaves skipped scenarios out of a category's pass rate, as for the run", () => {
    const [c] = categoryBreakdown([row(3, "a", "PASS"), row(3, "b", "SKIPPED_NO_MODEL")], [], []);
    expect(c).toMatchObject({ passRate: 1, scenarios: 1 });
  });
});

describe("filters", () => {
  it("classifies a tag dispatched by hand as a release candidate, not Manual", async () => {
    const { TAG_REF } = await import("../src/evals");
    expect(TAG_REF.test("v0.25.1-rc3")).toBe(true);
    expect(TAG_REF.test("v0.25.0")).toBe(true);
    expect(TAG_REF.test("main")).toBe(false);
    expect(TAG_REF.test("v0.25-fix")).toBe(false);
    expect(runKind({ event: "workflow_dispatch", is_tag: 1, ref: "v0.25.1-rc3", tier: null })).toBe("Release candidate");
  });

  it("filters runs by suite, trigger, tier and model, and a category narrows the counts", () => {
    const runs = [
      run(1, "2026-10-01T00:00:00Z", { event: "schedule" }),
      run(2, "2026-10-02T00:00:00Z", { event: "pull_request" }),
      run(3, "2026-10-03T00:00:00Z", { workflow: "SWE-bench (flagship)", event: "schedule" }),
    ];
    const rows = [row(1, "a", "PASS", { category: "x" }), row(1, "b", "FAIL", { category: "y" }), row(2, "a", "PASS"), row(3, "t", "FAIL", { kind: "task" })];
    const f = parseFilter(new URLSearchParams("trig=main"));
    expect(filterRuns(summarizeRuns(runs, rows), f).map((r) => r.run_id)).toEqual([1]);
    expect(filterRuns(summarizeRuns(runs, rows), parseFilter(new URLSearchParams("suite=swebench&trig=all"))).map((r) => r.run_id)).toEqual([3]);
    const [onlyX] = filterRuns(summarizeRuns(runs, rows, "x"), f);
    expect(onlyX).toMatchObject({ scenarios: 1, passRate: 1 });
  });

  it("filters runs by harness", () => {
    const runs = [run(1, "2026-10-01T00:00:00Z", { harness: "gaiacpp" }), run(2, "2026-10-02T00:00:00Z")];
    const rows = [row(1, "a", "PASS"), row(2, "a", "PASS")];
    expect(filterRuns(summarizeRuns(runs, rows), parseFilter(new URLSearchParams("harness=gaiacpp"))).map((r) => r.run_id)).toEqual([1]);
    expect(filterRuns(summarizeRuns(runs, rows), parseFilter(new URLSearchParams(""))).map((r) => r.run_id)).toEqual([1, 2]);
  });

  it("finds a run's baseline by harness and model, and none for an unmapped run", async () => {
    const { baselineFor } = await import("../src/evalstats");
    const b = (harness: string, model: string, scorecards: number) => ({ harness, model, dir: "d", scorecards, eval_model: null, source_run: null, commit_sha: null, captured_on: null, checked_at: "t" });
    const list = [b("gaiapy", "Q", 27), b("gaiacpp", "Q", 0)];
    const halo = "Agent Eval — flagship";
    expect(baselineFor({ harness: "gaiacpp", agent_model: "Q", workflow: halo }, list)?.scorecards).toBe(0);
    expect(baselineFor({ harness: "gaiapy", agent_model: "Q", workflow: halo }, list)?.scorecards).toBe(27);
    expect(baselineFor({ harness: null, agent_model: "fireworks.x", workflow: halo }, list)).toBeNull();
    // Same harness and model on Strix Point: the Strix Halo baseline does not apply.
    expect(baselineFor({ harness: "gaiapy", agent_model: "Q", workflow: "Agent Eval - flagship (Gemma, Strix Point)" }, list)).toBeNull();
  });

  it("never pools a Strix Point run with a Strix Halo run of the same harness and model", async () => {
    const { configKey } = await import("../src/evalstats");
    const stx = { workflow: "Agent Eval - flagship (Gemma, Strix Point)" };
    const runs = [run(1, "2026-10-01T00:00:00Z", { harness: "gaiapy" }), run(2, "2026-10-02T00:00:00Z", { harness: "gaiapy", ...stx })];
    expect(configKey(runs[0]!)).not.toBe(configKey(runs[1]!));
    const out = scenarioReliability(runs, [row(1, "a", "PASS"), row(2, "a", "FAIL")]);
    expect(out.map((r) => [r.hardware, r.runs, r.flaky])).toEqual([["Strix Point", 1, false], ["Strix Halo", 1, false]]);
  });
});

describe("collectEvals against real SQLite", () => {
  const evalEnv = (db: D1Database) => ({ DB: db, GITHUB_REPO: "amd/gaia", NPM_PACKAGE: "x", PYPI_PACKAGE: "y" });
  const ghRun = (id: number, attempt = 1, conclusion = "success") => ({
    id, event: "schedule", head_branch: "main", head_sha: "abc" + id, created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
    status: "completed", conclusion, html_url: "u", name: "Agent Eval — flagship", run_attempt: attempt,
  });
  async function github(
    runs: Record<string, ReturnType<typeof ghRun>[]>,
    zips: Record<number, Uint8Array | "gone">,
    calls: string[],
    extra: Record<number, { id: number; name: string; size_in_bytes: number; expired: boolean }[]> = {},
  ) {
    return async (url: string) => {
      calls.push(url);
      const wf = Object.keys(runs).find((w) => url.includes(`/workflows/${w}/runs`));
      if (url.includes("/actions/workflows/")) {
        // GitHub filters by conclusion when `status` names one, and by trigger when `event` does.
        const q = new URL(url).searchParams;
        const event = q.get("event");
        return new Response(JSON.stringify({ workflow_runs: (wf ? runs[wf]! : []).filter((r) => r.conclusion === q.get("status") && (!event || r.event === event)) }));
      }
      const art = url.match(/runs\/(\d+)\/artifacts/);
      if (art) {
        const z = zips[Number(art[1])];
        const own = z === undefined ? [] : [{ id: Number(art[1]), name: "eval-lane", size_in_bytes: 100, expired: z === "gone" }];
        return new Response(JSON.stringify({ artifacts: [...own, ...(extra[Number(art[1])] ?? [])] }));
      }
      const dl = url.match(/artifacts\/(\d+)\/zip/);
      if (dl) return new Response(zips[Number(dl[1])] as Uint8Array);
      return new Response("not found", { status: 404 });
    };
  }
  const zipWith = (status: string) =>
    makeZip({ "lane-status.json": JSON.stringify({ lane: "l1", tier: "smoke" }), "cat/scorecard.json": JSON.stringify({ scenarios: [scenario({ status })] }) });

  it("re-reads a run when GitHub reports a newer attempt, and skips it otherwise", async () => {
    const { memoryD1 } = await import("./d1");
    const { collectEvals } = await import("../src/evals");
    const db = memoryD1();
    const calls: string[] = [];
    await collectEvals(evalEnv(db), await github({ "eval_flagship.yml": [ghRun(1, 1)] }, { 1: await zipWith("FAIL") }, calls), 14, new Date());
    expect((await db.prepare("SELECT status FROM eval_scenarios").first())).toEqual({ status: "FAIL" });
    calls.length = 0;
    await collectEvals(evalEnv(db), await github({ "eval_flagship.yml": [ghRun(1, 1)] }, { 1: await zipWith("FAIL") }, calls), 14, new Date());
    expect(calls.some((c) => c.includes("/artifacts"))).toBe(false);
    await collectEvals(evalEnv(db), await github({ "eval_flagship.yml": [ghRun(1, 2)] }, { 1: await zipWith("PASS") }, calls), 14, new Date());
    expect((await db.prepare("SELECT e.status, r.run_attempt FROM eval_scenarios e JOIN eval_runs r USING(run_id)").first())).toEqual({ status: "PASS", run_attempt: 2 });
  });

  it("keeps going past an unreadable run, stores the readable ones, and reports the failure", async () => {
    const { memoryD1 } = await import("./d1");
    const { collectEvals } = await import("../src/evals");
    const db = memoryD1();
    const runs = { "eval_flagship.yml": [ghRun(1), ghRun(2)] };
    await expect(collectEvals(evalEnv(db), await github(runs, { 1: "gone", 2: await zipWith("PASS") }, []), 14, new Date())).rejects.toThrow(/1 run\(s\) could not be read/);
    expect((await db.prepare("SELECT run_id FROM eval_runs").all()).results).toEqual([{ run_id: 2 }]);
  });

  it("counts failed downloads toward the per-collection cap, so broken runs cannot run past it", async () => {
    const { memoryD1 } = await import("./d1");
    const { collectEvals } = await import("../src/evals");
    const db = memoryD1();
    const runs = Array.from({ length: 45 }, (_, i) => ghRun(i + 1));
    const zips = Object.fromEntries(runs.map((r) => [r.id, "gone" as const]));
    const calls: string[] = [];
    await expect(collectEvals(evalEnv(db), await github({ "eval_flagship.yml": runs }, zips, calls), 14, new Date())).rejects.toThrow(/5 more runs left/);
    expect(calls.filter((c) => /runs\/\d+\/artifacts/.test(c)).length).toBe(40);
  });

  it("reads the newest runs first across workflows, so old expired runs cannot hold back new results", async () => {
    const { memoryD1 } = await import("./d1");
    const { collectEvals } = await import("../src/evals");
    const db = memoryD1();
    const at = (d: number) => ({ created_at: new Date(Date.now() - d * 86_400_000).toISOString() });
    const old = Array.from({ length: 40 }, (_, i) => ({ ...ghRun(100 + i), ...at(12) }));
    const fresh = { ...ghRun(7), ...at(1) };
    const zips: Record<number, Uint8Array | "gone"> = Object.fromEntries(old.map((r) => [r.id, "gone" as const]));
    zips[7] = await zipWith("PASS");
    await expect(collectEvals(evalEnv(db), await github({ "eval_flagship.yml": old, "eval_swebench.yml": [fresh] }, zips, []), 14, new Date())).rejects.toThrow(/1 more runs left/);
    expect((await db.prepare("SELECT run_id FROM eval_runs").all()).results).toEqual([{ run_id: 7 }]);
  });

  it("works through every stored run over repeated full refreshes, oldest-read first", async () => {
    const { memoryD1 } = await import("./d1");
    const { collectEvals } = await import("../src/evals");
    const db = memoryD1();
    const runs = Array.from({ length: 45 }, (_, i) => ghRun(i + 1));
    const zips = Object.fromEntries(await Promise.all(runs.map(async (r) => [r.id, await zipWith("PASS")] as const)));
    const gh = await github({ "eval_flagship.yml": runs }, zips, []);
    await collectEvals(evalEnv(db), gh, 14, new Date());
    await collectEvals(evalEnv(db), gh, 14, new Date());
    const before = new Map((await db.prepare("SELECT run_id, collected_at FROM eval_runs").all<{ run_id: number; collected_at: string }>()).results.map((r) => [r.run_id, r.collected_at]));
    expect(before.size).toBe(45);
    await new Promise((r) => setTimeout(r, 5));
    await collectEvals(evalEnv(db), gh, 14, new Date(), true);
    await new Promise((r) => setTimeout(r, 5));
    await collectEvals(evalEnv(db), gh, 14, new Date(), true);
    const after = (await db.prepare("SELECT run_id, collected_at FROM eval_runs").all<{ run_id: number; collected_at: string }>()).results;
    expect(after.filter((r) => r.collected_at === before.get(r.run_id))).toEqual([]);
  });

  it("keeps a stored run's data on a full refresh after its artifacts expire, without reporting a failure", async () => {
    const { memoryD1 } = await import("./d1");
    const { collectEvals } = await import("../src/evals");
    const db = memoryD1();
    await collectEvals(evalEnv(db), await github({ "eval_flagship.yml": [ghRun(1)] }, { 1: await zipWith("PASS") }, []), 14, new Date());
    const summary = await collectEvals(evalEnv(db), await github({ "eval_flagship.yml": [ghRun(1)] }, { 1: "gone" }, []), 14, new Date(), true);
    expect(summary).toMatch(/1 stored runs kept/);
    expect((await db.prepare("SELECT status FROM eval_scenarios WHERE run_id = 1").all()).results).toEqual([{ status: "PASS" }]);
  });

  it("still reports a newer attempt whose artifacts are unreadable, keeping the old attempt's data", async () => {
    const { memoryD1 } = await import("./d1");
    const { collectEvals } = await import("../src/evals");
    const db = memoryD1();
    await collectEvals(evalEnv(db), await github({ "eval_flagship.yml": [ghRun(1, 1)] }, { 1: await zipWith("FAIL") }, []), 14, new Date());
    await expect(
      collectEvals(evalEnv(db), await github({ "eval_flagship.yml": [ghRun(1, 2)] }, { 1: "gone" }, []), 14, new Date(), true),
    ).rejects.toThrow(/1 run\(s\) could not be read/);
    expect((await db.prepare("SELECT e.status, r.run_attempt FROM eval_scenarios e JOIN eval_runs r USING(run_id)").all()).results).toEqual([{ status: "FAIL", run_attempt: 1 }]);
  });

  it("lists each result-bearing conclusion on its own, so skipped pull-request runs cannot hit the 1,000-run cap", async () => {
    const { memoryD1 } = await import("./d1");
    const { collectEvals } = await import("../src/evals");
    const db = memoryD1();
    const calls: string[] = [];
    const prSkip = { ...ghRun(1, 1, "skipped"), event: "pull_request" };
    const nightSkip = ghRun(4, 1, "skipped");
    await collectEvals(evalEnv(db), await github({ "eval_swebench.yml": [prSkip, ghRun(2, 1, "action_required"), ghRun(3, 1, "timed_out"), nightSkip] }, { 3: await zipWith("PASS") }, calls), 14, new Date());
    const listed = calls.filter((c) => c.includes("/workflows/eval_swebench.yml/runs")).map((c) => new URL(c).searchParams);
    expect(listed.map((q) => [q.get("status"), q.get("event")])).toEqual([["success", null], ["failure", null], ["cancelled", null], ["timed_out", null], ["skipped", "schedule"]]);
    // A skipped night is recorded so it shows as a gap; a skipped pull-request run is never listed.
    expect((await db.prepare("SELECT run_id, conclusion FROM eval_runs ORDER BY run_id").all()).results).toEqual([{ run_id: 3, conclusion: "timed_out" }, { run_id: 4, conclusion: "skipped" }]);
  });

  it("downloads only eval artifacts, so a release run's large binaries never block its scorecards", async () => {
    const { memoryD1 } = await import("./d1");
    const { collectEvals } = await import("../src/evals");
    const db = memoryD1();
    const calls: string[] = [];
    const binaries = [{ id: 901, name: "gaia-agent-win32-x64", size_in_bytes: 151_000_000, expired: false }, { id: 902, name: "terminal-hub-metas", size_in_bytes: 1822, expired: false }];
    await collectEvals(evalEnv(db), await github({ "release_agent_gaia.yml": [ghRun(4)] }, { 4: await zipWith("PASS") }, calls, { 4: binaries }), 14, new Date());
    expect(calls.some((c) => /artifacts\/90[12]\/zip/.test(c))).toBe(false);
    expect((await db.prepare("SELECT status FROM eval_scenarios WHERE run_id = 4").all()).results).toEqual([{ status: "PASS" }]);
  });

  it("stores the harness each run measured, and refuses a run whose lanes measured two", async () => {
    const { memoryD1 } = await import("./d1");
    const { collectEvals } = await import("../src/evals");
    const db = memoryD1();
    const lane = (harness: string) =>
      makeZip({ "lane-status.json": JSON.stringify({ lane: "l", tier: "smoke" }), "cat/scorecard.json": JSON.stringify({ config: { harness, agent_model: "Q" }, scenarios: [scenario()] }) });
    await collectEvals(evalEnv(db), await github({ "eval_flagship.yml": [ghRun(5)] }, { 5: await lane("gaiacpp") }, []), 14, new Date());
    expect(await db.prepare("SELECT harness, agent_model FROM eval_runs WHERE run_id = 5").first()).toEqual({ harness: "gaiacpp", agent_model: "Q" });
    const mixed = await github({ "eval_flagship.yml": [ghRun(6)] }, { 6: await lane("gaiacpp") }, [], { 6: [{ id: 61, name: "eval-other", size_in_bytes: 100, expired: false }] });
    const zips: Record<number, Uint8Array> = { 6: await lane("gaiacpp"), 61: await lane("gaiapy") };
    const f = async (url: string) => {
      const dl = url.match(/artifacts\/(\d+)\/zip/);
      return dl ? new Response(zips[Number(dl[1])]) : mixed(url);
    };
    await expect(collectEvals(evalEnv(db), f as never, 14, new Date())).rejects.toThrow(/Run 6: Scorecards disagree on the harness/);
    expect(await db.prepare("SELECT run_id FROM eval_runs WHERE run_id = 6").first()).toBeNull();
  });

  it("names a run by its lanes' agent model when the outcomes tasks ran another (a Gemma dispatch, whose outcomes job pins Qwen4)", async () => {
    const { memoryD1 } = await import("./d1");
    const { collectEvals } = await import("../src/evals");
    const db = memoryD1();
    const lanes = await makeZip({ "lane-status.json": JSON.stringify({ lane: "conversation", tier: "full", agent_model: "Gemma-4-E4B-it-GGUF" }), "adversarial/scorecard.json": JSON.stringify({ config: { harness: "gaiacpp", agent_model: "Gemma-4-E4B-it-GGUF" }, scenarios: [scenario()] }) });
    const outcomes = await makeZip({ "core/scorecard.json": JSON.stringify({ suite: "core", model: "Qwen4-35B-A3B-GGUF", tasks: [{ id: "t", passed: true }] }) });
    const zips: Record<number, Uint8Array> = { 8: lanes, 81: outcomes };
    const gh = await github({ "eval_flagship.yml": [ghRun(8)] }, { 8: lanes }, [], { 8: [{ id: 81, name: "eval-outcomes", size_in_bytes: 100, expired: false }] });
    const f = async (url: string) => {
      const dl = url.match(/artifacts\/(\d+)\/zip/);
      return dl ? new Response(zips[Number(dl[1])]) : gh(url);
    };
    await collectEvals(evalEnv(db), f as never, 14, new Date());
    expect(await db.prepare("SELECT harness, agent_model FROM eval_runs WHERE run_id = 8").first()).toEqual({ harness: "gaiacpp", agent_model: "Gemma-4-E4B-it-GGUF" });
    // A task-only run is still named by the model its tasks ran.
    expect((await parseArtifact(outcomes)).taskModel).toBe("Qwen4-35B-A3B-GGUF");
  });

  it("remembers a run with no scorecards so it is not fetched again", async () => {
    const { memoryD1 } = await import("./d1");
    const { collectEvals } = await import("../src/evals");
    const db = memoryD1();
    const calls: string[] = [];
    await collectEvals(evalEnv(db), await github({ "eval_flagship.yml": [ghRun(3)] }, {}, calls), 14, new Date());
    calls.length = 0;
    await collectEvals(evalEnv(db), await github({ "eval_flagship.yml": [ghRun(3)] }, {}, calls), 14, new Date());
    expect(calls.some((c) => c.includes("/runs/3/artifacts"))).toBe(false);
  });
});

describe("cancelled eval runs", () => {
  it("are left out of the run summaries, since they only measured the lanes that finished", () => {
    const out = summarizeRuns([run(1, "2026-10-01T00:00:00Z", { conclusion: "cancelled" }), run(2, "2026-10-02T00:00:00Z")], [row(1, "a", "PASS"), row(2, "a", "FAIL")]);
    expect(out.map((r) => r.run_id)).toEqual([2]);
  });

  it("cost per scenario counts only scenarios that report a cost", () => {
    const [s] = summarizeRuns([run(1, "2026-10-01T00:00:00Z")], [row(1, "a", "PASS", { cost_usd: 0.4 }), row(1, "b", "PASS", { cost_usd: null })]);
    expect(s!.costPerAttempted).toBeCloseTo(0.4);
  });
});
