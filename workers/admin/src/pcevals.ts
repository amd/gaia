// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The AI PC evals suite (github.com/amd/ai-pc-evals run in CI). Its answers
 * are secret, and this repository and its artifacts are public, so the
 * workflow hands the dashboard three answer-free files and nothing else:
 *
 *   pc-evals-summary.json    one per machine: what ran and how each task ended
 *   pc-evals-stability.json  per task: how many graded runs, and is it stable
 *   pc-evals-verdict.json    the release gate's verdict, computed by the workflow
 *
 * Every string is a code or an identifier, checked against a pattern that
 * allows no spaces, and an unknown field refuses the file. A sentence from a
 * grader or a judge therefore cannot reach the database.
 */

import type { ScenarioRow } from "./evals";

export const SUMMARY_SCHEMA = "gaia/pc-evals-summary@1";
export const STABILITY_SCHEMA = "gaia/pc-evals-stability@1";
export const VERDICT_SCHEMA = "gaia/pc-evals-verdict@1";

export const PC_FILES = ["pc-evals-summary.json", "pc-evals-stability.json", "pc-evals-verdict.json"] as const;
const baseName = (path: string) => path.split("/").pop()!;
export const isPcFile = (path: string): boolean => (PC_FILES as readonly string[]).includes(baseName(path));

/** How a task can end. SKIPPED_<REASON> is also accepted. */
export const PC_STATUSES = ["PASS", "FAIL", "TIMEOUT", "INFRA_ERROR", "NOT_GRADED", "CONTAMINATED"] as const;
/** Why a whole run measured nothing. */
export const PC_SKIPS = ["POOL_BUSY", "MAIN_UNCHANGED", "NO_JUDGE_QUOTA", "NO_RELEASE", "SETUP_FAILED"] as const;
export const VERDICT_REASONS = ["UNMEASURED", "CONTAMINATED", "STABLE_TASK_FAILED_TWICE", "PROTECTED_TASK_FAILED_TWICE", "NO_FULL_RUN", "BENCHMARK_TOO_NEW"] as const;

const CODE = /^[A-Za-z0-9][A-Za-z0-9._:+@/-]{0,119}$/;
const STATUS = new RegExp(`^(${PC_STATUSES.join("|")}|SKIPPED_[A-Z0-9_]{1,40})$`);

export interface PcSummary {
  leg: string;
  benchVersion: string;
  tasksFingerprint: string;
  tier: string | null;
  harness: string | null;
  agentModel: string | null;
  judgeModel: string | null;
  isolation: string | null;
  audit: string | null;
  skipped: string | null;
  minutes: { queue: number | null; setup: number | null; agent: number | null; grading: number | null };
  tasks: ScenarioRow[];
}
export interface PcStabilityTask {
  id: string;
  suite: string;
  graded_runs: number;
  fails_last_10: number;
  stable: boolean;
  protected: boolean;
}
export interface PcVerdict {
  verdict: "PASS" | "FAIL" | "WAIVED";
  enforced: boolean;
  reasons: { code: string; task: string | null }[];
  waiverBy: string | null;
}

type Obj = Record<string, unknown>;

function object(v: unknown, where: string): Obj {
  if (!v || typeof v !== "object" || Array.isArray(v)) throw new Error(`${where} must be an object.`);
  return v as Obj;
}
/** Refuses a field the contract does not list: that is where free text would arrive. */
function only(o: Obj, allowed: string[], where: string): void {
  const extra = Object.keys(o).filter((k) => !allowed.includes(k));
  if (extra.length) throw new Error(`${where} has fields the contract does not allow: ${extra.join(", ")}. Allowed: ${allowed.join(", ")}.`);
}
function code(v: unknown, where: string): string {
  if (typeof v !== "string" || !CODE.test(v)) throw new Error(`${where} must be an identifier (letters, digits and . _ : + @ / -, no spaces, at most 120 characters).`);
  return v;
}
const optCode = (v: unknown, where: string): string | null => (v == null ? null : code(v, where));
function oneOf<T extends string>(v: unknown, allowed: readonly T[], where: string): T {
  if (typeof v !== "string" || !(allowed as readonly string[]).includes(v)) throw new Error(`${where} must be one of ${allowed.join(", ")}.`);
  return v as T;
}
function optNum(v: unknown, where: string): number | null {
  if (v == null) return null;
  if (typeof v !== "number" || !Number.isFinite(v) || v < 0) throw new Error(`${where} must be a number of zero or more.`);
  return v;
}
function count(v: unknown, where: string): number {
  if (typeof v !== "number" || !Number.isInteger(v) || v < 0) throw new Error(`${where} must be a whole number of zero or more.`);
  return v;
}
function bool(v: unknown, where: string): boolean {
  if (typeof v !== "boolean") throw new Error(`${where} must be true or false.`);
  return v;
}
function list(v: unknown, where: string): unknown[] {
  if (!Array.isArray(v)) throw new Error(`${where} must be a list.`);
  return v;
}
function schema(o: Obj, want: string, where: string): void {
  if (o.schema !== want) throw new Error(`${where} has schema ${JSON.stringify(o.schema)}; expected "${want}".`);
}

export function parsePcSummary(raw: unknown, where: string): PcSummary {
  const o = object(raw, where);
  schema(o, SUMMARY_SCHEMA, where);
  only(o, ["schema", "leg", "tier", "benchmark", "harness", "agent_model", "judge_model", "isolation", "audit", "skipped", "minutes", "tasks"], where);
  const bench = object(o.benchmark, `${where}: benchmark`);
  only(bench, ["version", "tasks_fingerprint"], `${where}: benchmark`);
  const min = object(o.minutes ?? {}, `${where}: minutes`);
  only(min, ["queue", "setup", "agent", "grading"], `${where}: minutes`);
  const runFp = code(bench.tasks_fingerprint, `${where}: benchmark.tasks_fingerprint`);
  const tasks = list(o.tasks, `${where}: tasks`).map((t, i): ScenarioRow => {
    const at = `${where}: tasks[${i}]`;
    const r = object(t, at);
    only(r, ["id", "suite", "status", "seconds", "cap_seconds", "steps", "tool_calls", "input_tokens", "output_tokens", "tokens_per_second", "judge_tokens", "attempt", "fingerprint"], at);
    if (typeof r.status !== "string" || !STATUS.test(r.status)) throw new Error(`${at}.status must be one of ${PC_STATUSES.join(", ")} or SKIPPED_<REASON>.`);
    return {
      category: code(r.suite, `${at}.suite`),
      scenario_id: code(r.id, `${at}.id`),
      lane: null,
      status: r.status,
      score: null,
      elapsed_s: optNum(r.seconds, `${at}.seconds`),
      cost_usd: null,
      tps: optNum(r.tokens_per_second, `${at}.tokens_per_second`),
      ttft_s: null,
      input_tokens: optNum(r.input_tokens, `${at}.input_tokens`),
      output_tokens: optNum(r.output_tokens, `${at}.output_tokens`),
      tool_calls: optNum(r.tool_calls, `${at}.tool_calls`),
      turns: optNum(r.steps, `${at}.steps`),
      root_cause: null,
      kind: "pc-evals",
      cap_s: optNum(r.cap_seconds, `${at}.cap_seconds`),
      judge_tokens: optNum(r.judge_tokens, `${at}.judge_tokens`),
      attempt: optNum(r.attempt, `${at}.attempt`),
      fingerprint: optCode(r.fingerprint, `${at}.fingerprint`) ?? runFp,
    };
  });
  const skipped = o.skipped == null ? null : oneOf(o.skipped, PC_SKIPS, `${where}: skipped`);
  if (skipped && tasks.length) throw new Error(`${where} says the run was skipped (${skipped}) but lists ${tasks.length} task results.`);
  if (!skipped && !tasks.length) throw new Error(`${where} lists no task results and gives no skipped reason; a run that measured nothing must say why (${PC_SKIPS.join(", ")}).`);
  return {
    leg: code(o.leg, `${where}: leg`),
    benchVersion: code(bench.version, `${where}: benchmark.version`),
    tasksFingerprint: runFp,
    tier: optCode(o.tier, `${where}: tier`),
    harness: optCode(o.harness, `${where}: harness`),
    agentModel: optCode(o.agent_model, `${where}: agent_model`),
    judgeModel: optCode(o.judge_model, `${where}: judge_model`),
    isolation: optCode(o.isolation, `${where}: isolation`),
    audit: optCode(o.audit, `${where}: audit`),
    skipped,
    minutes: {
      queue: optNum(min.queue, `${where}: minutes.queue`),
      setup: optNum(min.setup, `${where}: minutes.setup`),
      agent: optNum(min.agent, `${where}: minutes.agent`),
      grading: optNum(min.grading, `${where}: minutes.grading`),
    },
    tasks,
  };
}

export function parsePcStability(raw: unknown, where: string): PcStabilityTask[] {
  const o = object(raw, where);
  schema(o, STABILITY_SCHEMA, where);
  only(o, ["schema", "tasks_fingerprint", "tasks"], where);
  code(o.tasks_fingerprint, `${where}: tasks_fingerprint`);
  return list(o.tasks, `${where}: tasks`).map((t, i) => {
    const at = `${where}: tasks[${i}]`;
    const r = object(t, at);
    only(r, ["id", "suite", "graded_runs", "fails_last_10", "stable", "protected"], at);
    return {
      id: code(r.id, `${at}.id`),
      suite: code(r.suite, `${at}.suite`),
      graded_runs: count(r.graded_runs, `${at}.graded_runs`),
      fails_last_10: count(r.fails_last_10, `${at}.fails_last_10`),
      stable: bool(r.stable, `${at}.stable`),
      protected: bool(r.protected, `${at}.protected`),
    };
  });
}

export function parsePcVerdict(raw: unknown, where: string): PcVerdict {
  const o = object(raw, where);
  schema(o, VERDICT_SCHEMA, where);
  only(o, ["schema", "verdict", "enforced", "reasons", "waiver_by"], where);
  const verdict = oneOf(o.verdict, ["PASS", "FAIL", "WAIVED"] as const, `${where}: verdict`);
  const reasons = list(o.reasons ?? [], `${where}: reasons`).map((x, i) => {
    const at = `${where}: reasons[${i}]`;
    const r = object(x, at);
    only(r, ["code", "task"], at);
    return { code: oneOf(r.code, VERDICT_REASONS, `${at}.code`), task: optCode(r.task, `${at}.task`) };
  });
  const waiverBy = optCode(o.waiver_by, `${where}: waiver_by`);
  if (verdict === "WAIVED" && !waiverBy) throw new Error(`${where} is WAIVED but names nobody in waiver_by.`);
  if (verdict === "FAIL" && !reasons.length) throw new Error(`${where} is FAIL but gives no reasons.`);
  return { verdict, enforced: bool(o.enforced, `${where}: enforced`), reasons, waiverBy };
}

export interface PcRun {
  benchVersion: string;
  tasksFingerprint: string;
  tier: string | null;
  harness: string | null;
  isolation: string | null;
  audit: string | null;
  skipped: string | null;
  legs: number;
  minutes: PcSummary["minutes"];
  verdict: PcVerdict | null;
  stability: PcStabilityTask[] | null;
}

const addMin = (a: number | null, b: number | null) => (a == null && b == null ? null : (a ?? 0) + (b ?? 0));
const maxMin = (a: number | null, b: number | null) => (a == null && b == null ? null : Math.max(a ?? 0, b ?? 0));

/**
 * One run from its machines' summaries. Machines of one run must agree on
 * what they measured; a mismatch is an error, not a merge.
 */
export function mergePcRun(summaries: PcSummary[], verdict: PcVerdict | null, stability: PcStabilityTask[] | null): PcRun {
  // A machine that measured nothing knows what it was asked to run, not how it ran.
  const first = summaries.find((s) => !s.skipped) ?? summaries[0]!;
  for (const s of summaries) {
    const keys = s.skipped ? (["benchVersion", "tasksFingerprint", "tier"] as const) : (["benchVersion", "tasksFingerprint", "tier", "harness", "isolation"] as const);
    for (const k of keys) {
      if (s[k] !== first[k]) throw new Error(`Machines of one run disagree on ${k}: "${first[k]}" on ${first.leg}, "${s[k]}" on ${s.leg}.`);
    }
  }
  const legs = new Set(summaries.map((s) => s.leg));
  if (legs.size !== summaries.length) throw new Error(`Two summaries of one run share a leg name (${summaries.map((s) => s.leg).join(", ")}).`);
  const skips = summaries.map((s) => s.skipped).filter((x): x is string => !!x);
  // A run is skipped only when every machine was; one machine failing setup shows as its tasks missing.
  const audits = [...new Set(summaries.map((s) => s.audit).filter((x): x is string => !!x))];
  return {
    benchVersion: first.benchVersion,
    tasksFingerprint: first.tasksFingerprint,
    tier: first.tier,
    harness: first.harness,
    isolation: first.isolation,
    audit: audits.length ? (audits.find((a) => a !== "clean") ?? "clean") : null,
    skipped: skips.length === summaries.length ? skips[0]! : null,
    legs: summaries.length,
    minutes: summaries.reduce(
      (m, s) => ({
        // Machines run side by side: the wait and the setup are the slowest one's, the work is the sum.
        queue: maxMin(m.queue, s.minutes.queue),
        setup: maxMin(m.setup, s.minutes.setup),
        agent: addMin(m.agent, s.minutes.agent),
        grading: addMin(m.grading, s.minutes.grading),
      }),
      { queue: null, setup: null, agent: null, grading: null } as PcSummary["minutes"],
    ),
    verdict,
    stability,
  };
}
