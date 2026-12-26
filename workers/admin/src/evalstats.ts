// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Aggregations behind the Evals page. Pure functions over stored rows. */

import { median } from "./momentum";

export interface EvalRunRow {
  run_id: number;
  workflow: string;
  event: string;
  ref: string | null;
  is_tag: number;
  sha: string;
  created_at: string;
  conclusion: string | null;
  tier: string | null;
  agent_model: string | null;
  /** gaiacpp | gaiapy, as the run's scorecards record it; null when they did not. */
  harness: string | null;
  judge_model: string | null;
  minutes: number | null;
  html_url: string;
  /** AI PC evals facts of the run (from pc_eval_runs); absent on runs without that suite. */
  bench_version?: string | null;
  tasks_fingerprint?: string | null;
  pc_tier?: string | null;
  isolation?: string | null;
  audit?: string | null;
  /** Reason code when the whole AI PC evals run measured nothing. */
  skip_reason?: string | null;
  legs?: number | null;
  queue_min?: number | null;
  setup_min?: number | null;
  agent_min?: number | null;
  grading_min?: number | null;
  verdict?: string | null;
  enforced?: number | null;
  verdict_reasons?: string | null;
  waiver_by?: string | null;
}
export interface EvalScenarioRow {
  run_id: number;
  category: string;
  scenario_id: string;
  status: string;
  score: number | null;
  elapsed_s: number | null;
  cost_usd: number | null;
  tps: number | null;
  ttft_s: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  tool_calls: number | null;
  turns: number | null;
  root_cause: string | null;
  /** "task" rows come from task suites (SWE-bench, outcomes) and are scored separately; "pc-evals" rows are the AI PC evals suite. */
  kind: string;
  cap_s?: number | null;
  judge_tokens?: number | null;
  attempt?: number | null;
  /** The task's version (AI PC evals): results are only compared across the same one. */
  fingerprint?: string | null;
}

export type Suite = "agent" | "swebench" | "pcevals";

/** The rows a suite is measured by: AI PC evals has its own rows, which never count in the other suites. */
export function rowsForSuite<T extends { kind: string }>(rows: T[], suite: Suite): T[] {
  return rows.filter((r) => (r.kind === "pc-evals") === (suite === "pcevals"));
}

/** Statuses that say something went wrong around the agent rather than in it. */
export const INFRA = new Set(["INFRA_ERROR", "SETUP_ERROR", "ERRORED", "BUDGET_EXCEEDED", "BLOCKED_BY_ARCHITECTURE", "NOT_GRADED", "CONTAMINATED"]);
/** Never attempted: skipped for a missing model or document, or NOT_RUN when Claude ran out part-way. */
const skipped = (s: string) => s.startsWith("SKIPPED") || s === "NOT_RUN";

/** The machines a run measured: the Gemma Strix Point workflow, or the Strix Halo pool every other eval runs on. */
export function hardware(r: Pick<EvalRunRow, "workflow">): string {
  return /Strix Point/i.test(r.workflow) ? "Strix Point" : "Strix Halo";
}

/**
 * Harness, agent model and hardware together say which agent a run measured. Runs of
 * two configurations are never pooled or compared with each other.
 */
export function configKey(r: Pick<EvalRunRow, "harness" | "agent_model" | "workflow">): string {
  return `${r.harness ?? ""}|${r.agent_model ?? ""}|${hardware(r)}`;
}

/** What triggered the run, in the words the page uses. */
export function runKind(r: Pick<EvalRunRow, "event" | "is_tag" | "ref" | "tier">): string {
  if (r.is_tag) return /-rc\d+$/.test(r.ref ?? "") ? "Release candidate" : "Release";
  if (r.event === "schedule") return "Nightly";
  if (r.event === "pull_request") return "Pull request";
  if (r.event === "workflow_dispatch") return "Manual";
  return "Other";
}

export function isSweBench(r: Pick<EvalRunRow, "workflow">): boolean {
  return /SWE-bench/i.test(r.workflow);
}

/** tier.json's tier, else inferred: older runs predate tier.json. */
export function tierLabel(r: Pick<EvalRunRow, "tier" | "event" | "pc_tier">, attempted: number, suite: Suite = "agent"): string {
  // An AI PC evals run names its own tier; the scenario tier of a shared run says nothing about it.
  if (suite === "pcevals") return r.pc_tier ?? "unlabelled";
  return r.tier ?? (r.event === "pull_request" ? "pr" : attempted >= 150 ? "full" : "partial");
}

export interface EvalFilter {
  suite: Suite;
  trig: string;
  tier: string;
  harness: string;
  model: string;
  category: string;
}

export function parseFilter(q: URLSearchParams): EvalFilter {
  return {
    suite: q.get("suite") === "swebench" ? "swebench" : q.get("suite") === "pcevals" ? "pcevals" : "agent",
    trig: q.get("trig") || "main",
    tier: q.get("tier") || "",
    harness: q.get("harness") || "",
    model: q.get("model") || "",
    category: q.get("cat") || "",
  };
}

export function matchesTrigger(kind: string, trig: string): boolean {
  switch (trig) {
    case "main":
      return kind === "Nightly" || kind === "Release" || kind === "Release candidate";
    case "nightly":
      return kind === "Nightly";
    case "release":
      return kind === "Release" || kind === "Release candidate";
    case "pr":
      return kind === "Pull request";
    case "manual":
      return kind === "Manual";
    default:
      return true;
  }
}

export interface RunSummary extends EvalRunRow {
  kind: string;
  tierLabel: string;
  scenarios: number;
  passed: number;
  failed: number;
  timeout: number;
  infra: number;
  /** Results thrown out because the run could have seen an answer, and results nobody graded; both are inside `infra`. */
  contaminated: number;
  notGraded: number;
  judgeTokens: number | null;
  skipped: number;
  other: number;
  passRate: number | null;
  judgedPassRate: number | null;
  avgScore: number | null;
  costUsd: number | null;
  costPerAttempted: number | null;
  avgTps: number | null;
  avgTtft: number | null;
  medianSeconds: number | null;
  categories: number;
  /** What the pass rate measures: judged scenarios, or task-suite tasks when the run has no scenarios. */
  measures: "scenarios" | "tasks";
  /** Task-suite results that ran alongside the scenarios (shown separately). */
  tasks: number;
  tasksPassed: number;
}

const avg = (xs: (number | null)[]): number | null => {
  const v = xs.filter((x): x is number => x != null);
  return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
};
const sum = (xs: (number | null)[]): number | null => {
  const v = xs.filter((x): x is number => x != null);
  return v.length ? v.reduce((a, b) => a + b, 0) : null;
};

function groupBy<T>(xs: T[], key: (x: T) => string | number): Map<string | number, T[]> {
  const m = new Map<string | number, T[]>();
  for (const x of xs) {
    const k = key(x);
    const list = m.get(k);
    if (list) list.push(x);
    else m.set(k, [x]);
  }
  return m;
}

/** The rows a run is measured by: its scenarios, or its tasks when it has no scenarios. */
function measured(all: EvalScenarioRow[]): { rows: EvalScenarioRow[]; tasks: EvalScenarioRow[]; measures: "scenarios" | "tasks" } {
  const scen = all.filter((x) => x.kind !== "task");
  const tasks = all.filter((x) => x.kind === "task");
  return scen.length ? { rows: scen, tasks, measures: "scenarios" } : { rows: tasks, tasks: [], measures: "tasks" };
}

/**
 * Pass rate is PASS over every scenario attempted (the definition behind the
 * committed baseline and the 80% target); skipped scenarios were not attempted.
 * Judged pass rate also leaves out timeouts and infrastructure errors, so it
 * isolates the agent's answers. With `category` set, every number covers that
 * category only.
 */
export function summarizeRuns(runs: EvalRunRow[], rows: EvalScenarioRow[], category = "", suite: Suite = "agent"): RunSummary[] {
  const by = groupBy(category ? rows.filter((r) => r.category === category) : rows, (r) => r.run_id);
  return runs
    .map((run) => {
      const { rows: s, tasks, measures } = measured(by.get(run.run_id) ?? []);
      const passed = s.filter((x) => x.status === "PASS").length;
      const failed = s.filter((x) => x.status === "FAIL").length;
      const timeout = s.filter((x) => x.status === "TIMEOUT").length;
      const infra = s.filter((x) => INFRA.has(x.status)).length;
      const skip = s.filter((x) => skipped(x.status)).length;
      const attempted = s.length - skip;
      const cost = sum(s.map((x) => x.cost_usd));
      return {
        ...run,
        kind: runKind(run),
        tierLabel: tierLabel(run, attempted, suite),
        scenarios: s.length,
        passed,
        failed,
        timeout,
        infra,
        contaminated: s.filter((x) => x.status === "CONTAMINATED").length,
        notGraded: s.filter((x) => x.status === "NOT_GRADED").length,
        judgeTokens: sum(s.map((x) => x.judge_tokens ?? null)),
        skipped: skip,
        other: s.length - passed - failed - timeout - infra - skip,
        passRate: attempted ? passed / attempted : null,
        judgedPassRate: passed + failed ? passed / (passed + failed) : null,
        avgScore: avg(s.map((x) => x.score)),
        costUsd: cost,
        // Over the scenarios that report a cost: dividing by every attempted one would understate it.
        costPerAttempted: cost != null ? cost / s.filter((x) => x.cost_usd != null).length : null,
        avgTps: avg(s.map((x) => x.tps)),
        avgTtft: avg(s.map((x) => x.ttft_s)),
        medianSeconds: median(s.map((x) => x.elapsed_s).filter((x): x is number => x != null)),
        categories: new Set(s.map((x) => x.category)).size,
        measures,
        tasks: tasks.length,
        tasksPassed: tasks.filter((x) => x.status === "PASS").length,
      };
    })
    // A cancelled run measured only the lanes that finished before it stopped, so its pass rate is not comparable.
    .filter((r) => r.scenarios > 0 && r.conclusion !== "cancelled")
    .sort((a, b) => a.created_at.localeCompare(b.created_at));
}

/** Runs that pass the page's filters (the category filter applies to rows, in summarizeRuns). */
export function filterRuns(summaries: RunSummary[], f: EvalFilter): RunSummary[] {
  return summaries.filter(
    (r) =>
      (f.suite === "pcevals" || (f.suite === "swebench") === isSweBench(r)) &&
      matchesTrigger(r.kind, f.trig) &&
      (!f.tier || r.tierLabel === f.tier) &&
      (!f.harness || r.harness === f.harness) &&
      (!f.model || r.agent_model === f.model),
  );
}

export interface ScenarioDetail extends EvalScenarioRow {
  previous: string | null;
  previousRun: number | null;
  /** The commit the previous result measured, so a regression can link to what changed in between. */
  previousSha: string | null;
}

/** One scenario or task, at one version of itself: results of different versions are never compared. */
const rowKey = (r: Pick<EvalScenarioRow, "category" | "scenario_id" | "fingerprint">) => `${r.category}/${r.scenario_id}@${r.fingerprint ?? ""}`;

/**
 * The selected run's rows, each with its status in the most recent earlier run
 * that included it. The caller passes only comparable earlier runs.
 */
export function scenarioDetails(selected: EvalScenarioRow[], earlierRuns: EvalRunRow[], earlierRows: EvalScenarioRow[]): ScenarioDetail[] {
  const when = new Map(earlierRuns.map((r) => [r.run_id, r]));
  const prev = new Map<string, { status: string; run: number; at: string; sha: string }>();
  for (const r of earlierRows) {
    const run = when.get(r.run_id);
    // A skipped result says nothing, so the comparison reaches past it to the last real one.
    if (!run || skipped(r.status)) continue;
    const key = rowKey(r);
    const cur = prev.get(key);
    if (!cur || run.created_at > cur.at) prev.set(key, { status: r.status, run: r.run_id, at: run.created_at, sha: run.sha });
  }
  return selected
    .map((r) => {
      const p = prev.get(rowKey(r));
      return { ...r, previous: p?.status ?? null, previousRun: p?.run ?? null, previousSha: p?.sha ?? null };
    })
    .sort((a, b) => a.category.localeCompare(b.category) || a.scenario_id.localeCompare(b.scenario_id));
}

export interface ScenarioReliability {
  scenario_id: string;
  category: string;
  harness: string | null;
  agent_model: string | null;
  hardware: string;
  runs: number;
  passed: number;
  failed: number;
  notJudged: number;
  passRate: number | null;
  flaky: boolean;
  lastStatus: string;
  lastRun: number;
  avgScore: number | null;
  avgSeconds: number | null;
}

/**
 * Per-scenario record across the given runs, worst first, kept apart per
 * harness and agent model. Only PASS and FAIL count toward the pass rate and
 * flakiness; infrastructure errors and skips are counted separately, since they
 * say nothing about the agent.
 */
export function scenarioReliability(runs: EvalRunRow[], rows: EvalScenarioRow[]): ScenarioReliability[] {
  const order = new Map(runs.map((r) => [r.run_id, r.created_at]));
  const config = new Map(runs.map((r) => [r.run_id, r]));
  const mine = rows.filter((r) => order.has(r.run_id));
  const idOf = (r: EvalScenarioRow) => `${configKey(config.get(r.run_id)!)}|${r.category}/${r.scenario_id}`;
  // Only a task's newest version counts: results of an older version describe a different task.
  const newest = new Map<string, { at: string; key: string }>();
  for (const r of mine) {
    const at = order.get(r.run_id)!;
    const cur = newest.get(idOf(r));
    if (!cur || at > cur.at) newest.set(idOf(r), { at, key: rowKey(r) });
  }
  const by = groupBy(mine.filter((r) => newest.get(idOf(r))!.key === rowKey(r)), idOf);
  const out: ScenarioReliability[] = [];
  for (const list of by.values()) {
    list.sort((a, b) => order.get(a.run_id)!.localeCompare(order.get(b.run_id)!));
    const passed = list.filter((x) => x.status === "PASS").length;
    const failed = list.filter((x) => x.status === "FAIL").length;
    const last = list[list.length - 1]!;
    const cfg = config.get(last.run_id)!;
    out.push({
      scenario_id: last.scenario_id,
      category: last.category,
      harness: cfg.harness,
      agent_model: cfg.agent_model,
      hardware: hardware(cfg),
      runs: list.length,
      passed,
      failed,
      notJudged: list.length - passed - failed,
      passRate: passed + failed ? passed / (passed + failed) : null,
      flaky: passed > 0 && failed > 0,
      lastStatus: last.status,
      lastRun: last.run_id,
      avgScore: avg(list.map((x) => x.score)),
      avgSeconds: avg(list.map((x) => x.elapsed_s)),
    });
  }
  return out.sort(
    (a, b) => (a.passRate ?? 2) - (b.passRate ?? 2) || b.failed - a.failed || a.scenario_id.localeCompare(b.scenario_id),
  );
}

export interface CategoryRow {
  category: string;
  scenarios: number;
  passed: number;
  passRate: number | null;
  avgScore: number | null;
  prevPassRate: number | null;
}

/**
 * Pass rate per category for one run (skipped scenarios left out, as for the
 * run), against the most recent earlier comparable run that measured it.
 */
export function categoryBreakdown(selected: EvalScenarioRow[], earlierRuns: EvalRunRow[], earlierRows: EvalScenarioRow[]): CategoryRow[] {
  const rate = (list: EvalScenarioRow[]) => {
    const att = list.filter((x) => !skipped(x.status));
    return att.length ? att.filter((x) => x.status === "PASS").length / att.length : null;
  };
  const newestFirst = [...earlierRuns].sort((a, b) => b.created_at.localeCompare(a.created_at));
  const byRunCat = groupBy(earlierRows, (r) => `${r.run_id}/${r.category}`);
  return [...groupBy(selected, (r) => r.category).entries()]
    .map(([category, list]) => {
      let prevPassRate: number | null = null;
      for (const r of newestFirst) {
        const p = byRunCat.get(`${r.run_id}/${category}`);
        if (p) {
          prevPassRate = rate(p);
          break;
        }
      }
      return {
        category: String(category),
        scenarios: list.filter((x) => !skipped(x.status)).length,
        passed: list.filter((x) => x.status === "PASS").length,
        passRate: rate(list),
        avgScore: avg(list.map((x) => x.score)),
        prevPassRate,
      };
    })
    .sort((a, b) => (a.passRate ?? 2) - (b.passRate ?? 2) || a.category.localeCompare(b.category));
}

export interface BaselineInfo {
  harness: string;
  model: string;
  dir: string;
  scorecards: number;
  eval_model: string | null;
  source_run: string | null;
  commit_sha: string | null;
  captured_on: string | null;
  checked_at: string;
}

/**
 * The baseline a run of this harness and model is compared against, or null
 * when ci_tiers.json maps none (SWE-bench, a run whose scorecards record no
 * harness, or a Strix Point run: those baselines measure the Strix Halo pool).
 * A baseline with no scorecards means the run was not compared.
 */
export function baselineFor(r: Pick<EvalRunRow, "harness" | "agent_model" | "workflow">, baselines: BaselineInfo[]): BaselineInfo | null {
  if (hardware(r) !== "Strix Halo") return null;
  return baselines.find((b) => b.harness === r.harness && b.model === r.agent_model) ?? null;
}

export type RunState = "measured" | "no-results" | "cancelled" | "skipped";

export interface RunHealth {
  run_id: number;
  created_at: string;
  kind: string;
  ref: string | null;
  sha: string;
  html_url: string;
  conclusion: string | null;
  state: RunState;
  /** Why a skipped run skipped, when the workflow said. */
  reason: string | null;
  passRate: number | null;
  results: number;
}

/**
 * Every run of a suite, including the ones that measured nothing: a night
 * that was skipped, cancelled or broke before its first result must show as
 * a gap with a reason, not vanish from the page.
 */
export function runHealth(runs: (EvalRunRow & { results: number; passed: number })[], suite: Suite): RunHealth[] {
  return runs
    .map((r): RunHealth => {
      // The skip reason is the AI PC evals summary's; a run that carries it may still have measured the other suites.
      const said = suite === "pcevals" ? (r.skip_reason ?? null) : null;
      // A run that ended in success with no results chose not to measure (a final tag only verifies its
      // release candidate's sweep; a [skip eval] tag runs nothing). One that failed with none is broken.
      const chose = r.results === 0 && r.conclusion === "success";
      const state: RunState =
        said || r.conclusion === "skipped" || chose ? "skipped" : r.conclusion === "cancelled" ? "cancelled" : r.results === 0 ? "no-results" : "measured";
      const reason = said ?? (state === "skipped" && chose ? (r.tier === "verify" ? "FINAL_TAG_VERIFIES_ITS_RC" : "NOTHING_TO_MEASURE") : null);
      return {
        run_id: r.run_id,
        created_at: r.created_at,
        kind: runKind(r),
        ref: r.ref,
        sha: r.sha,
        html_url: r.html_url,
        conclusion: r.conclusion,
        state,
        reason,
        passRate: state === "measured" ? r.passed / r.results : null,
        results: r.results,
      };
    })
    .sort((a, b) => a.created_at.localeCompare(b.created_at));
}

/**
 * Whether a run with no results for a suite belongs to it; one with results is placed by its rows.
 * A flagship run can carry AI PC evals files too, so an empty one may belong to two suites.
 */
export function emptyRunInSuite(r: Pick<EvalRunRow, "workflow" | "tier" | "tasks_fingerprint" | "skip_reason">, suite: Suite): boolean {
  const pcFiles = !!(r.tasks_fingerprint || r.skip_reason);
  const pcOnly = /pc.?evals/i.test(r.workflow) || (pcFiles && r.tier == null);
  if (suite === "pcevals") return pcFiles || pcOnly;
  return !pcOnly && (suite === "swebench") === isSweBench(r);
}

export interface HistoryGrid {
  runs: { run_id: number; created_at: string; label: string; bench: string | null }[];
  rows: { scenario_id: string; category: string; cells: string; fails: number }[];
  /** Tasks left out because they passed every time, when the grid would otherwise be too long. */
  hidden: number;
}

const CELL: Record<string, string> = { PASS: "P", FAIL: "F", TIMEOUT: "T", CONTAMINATED: "C", NOT_GRADED: "N" };
const cellOf = (status: string): string => CELL[status] ?? (skipped(status) ? "S" : INFRA.has(status) ? "I" : "O");

/**
 * One row per scenario or task, one cell per run (oldest first), for the last
 * `maxRuns` runs: P pass, F fail, T timeout, I infrastructure, C contaminated,
 * N not graded, S skipped, O other, "-" not in that run, "|" in it as another
 * version of the task. Worst first.
 */
export function taskHistory(runs: RunSummary[], rows: EvalScenarioRow[], maxRuns = 30, maxRows = 150): HistoryGrid {
  const cols = runs.slice(-maxRuns);
  const col = new Map(cols.map((r, i) => [r.run_id, i]));
  const latestFp = new Map<string, { i: number; fp: string }>();
  for (const r of rows) {
    const i = col.get(r.run_id);
    if (i == null) continue;
    const id = `${r.category}/${r.scenario_id}`;
    const cur = latestFp.get(id);
    if (!cur || i > cur.i) latestFp.set(id, { i, fp: r.fingerprint ?? "" });
  }
  const grid = new Map<string, { scenario_id: string; category: string; cells: string[] }>();
  for (const r of rows) {
    const i = col.get(r.run_id);
    if (i == null) continue;
    const id = `${r.category}/${r.scenario_id}`;
    let g = grid.get(id);
    if (!g) grid.set(id, (g = { scenario_id: r.scenario_id, category: r.category, cells: cols.map(() => "-") }));
    g.cells[i] = (r.fingerprint ?? "") === latestFp.get(id)!.fp ? cellOf(r.status) : "|";
  }
  const all = [...grid.values()].map((g) => ({ scenario_id: g.scenario_id, category: g.category, cells: g.cells.join(""), fails: g.cells.filter((c) => c === "F" || c === "T").length }));
  const bad = (r: { cells: string }) => /[^P\-|S]/.test(r.cells);
  const shown = all.length <= maxRows ? all : all.filter(bad);
  shown.sort((a, b) => b.fails - a.fails || Number(bad(b)) - Number(bad(a)) || a.category.localeCompare(b.category) || a.scenario_id.localeCompare(b.scenario_id));
  return {
    runs: cols.map((r) => ({ run_id: r.run_id, created_at: r.created_at, label: r.is_tag ? (r.ref ?? "") : r.created_at.slice(5, 10), bench: r.bench_version ?? null })),
    rows: shown.slice(0, maxRows),
    hidden: all.length - Math.min(shown.length, maxRows),
  };
}

export interface GateRow {
  run_id: number;
  created_at: string;
  ref: string | null;
  kind: string;
  sha: string;
  html_url: string;
  verdict: string;
  enforced: boolean;
  reasons: { code: string; task: string | null }[];
  waiverBy: string | null;
  bench: string | null;
}

/** Release-gate verdicts the workflow computed, newest first. The dashboard shows them; it never works one out. */
export function gateRows(runs: EvalRunRow[]): GateRow[] {
  return runs
    .filter((r) => r.verdict)
    .map((r) => ({
      run_id: r.run_id,
      created_at: r.created_at,
      ref: r.ref,
      kind: runKind(r),
      sha: r.sha,
      html_url: r.html_url,
      verdict: r.verdict!,
      enforced: r.enforced === 1,
      reasons: r.verdict_reasons ? (JSON.parse(r.verdict_reasons) as { code: string; task: string | null }[]) : [],
      waiverBy: r.waiver_by ?? null,
      bench: r.bench_version ?? null,
    }))
    .sort((a, b) => b.created_at.localeCompare(a.created_at));
}
