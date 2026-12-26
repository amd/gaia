// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Agent-eval results from CI. Every finished run of the eval workflows is
 * read once: its artifacts are downloaded, the scorecards inside are parsed,
 * and one row per scenario is stored, tied to the run's commit, branch or tag,
 * and trigger. Eval artifacts expire after 14 days, so collecting nightly is
 * what preserves the history.
 *
 * Two scorecard formats exist:
 *  - `gaia eval agent`: {config, summary, scenarios[]} per category directory.
 *    `config.harness` (gaiacpp or gaiapy) and `config.agent_model` name the
 *    agent measured; one run measures exactly one of each.
 *  - `gaia eval tasks` (SWE-bench and other task suites): {suite, tasks[]}.
 */

import { githubDownload, githubPages, insertMany, refusal, writeAtomic, type CollectEnv, type Fetcher } from "./collector";
import { isPcFile, mergePcRun, parsePcStability, parsePcSummary, parsePcVerdict, type PcRun, type PcStabilityTask, type PcSummary, type PcVerdict } from "./pcevals";
import { listZip, readText, type ZipEntry } from "./zip";

/**
 * Workflows whose artifacts carry eval scorecards, by workflow file. A reusable
 * workflow's runs belong to its caller: release_agent_gaia.yml runs
 * test_gaia_agent_eval.yml for each agent release, eval_flagship_gemma_stx.yml
 * runs eval_scenario_lane.yml. The retrieval benchmarks report retrieval
 * metrics, not scorecards, and are not read.
 */
export const EVAL_WORKFLOWS = [
  "eval_flagship.yml",
  "eval_flagship_gemma_stx.yml",
  "test_gaia_agent_eval.yml",
  "release_agent_gaia.yml",
  "eval_swebench.yml",
];

/** Artifacts that hold scorecards and lane files; a run's other artifacts (release binaries) are never downloaded. */
export const EVAL_ARTIFACT = /^(eval-|flagship-|swebench-|pc-evals-|gaia-agent-eval$)/;

/**
 * Run conclusions that can carry results, listed one query each: a single
 * "completed" query hits GitHub's 1,000-run cap, since SWE-bench alone has
 * hundreds of skipped pull-request runs every two weeks.
 */
const CONCLUSIONS = ["success", "failure", "cancelled", "timed_out"];
/** A night whose every job was skipped is listed too, so it shows as one; pull-request skips are the flood and are left out. */
const SKIPPED_NIGHTS = "skipped&event=schedule";

/** The built-in workflows plus those named in EXTRA_EVAL_WORKFLOWS (comma-separated workflow files). */
export function evalWorkflows(extra: string | undefined): string[] {
  const more = (extra ?? "").split(",").map((x) => x.trim()).filter(Boolean);
  const bad = more.filter((w) => !/^[A-Za-z0-9._-]+\.ya?ml$/.test(w));
  if (bad.length) throw new Error(`EXTRA_EVAL_WORKFLOWS must list workflow files such as eval_pc_evals.yml; not a workflow file: ${bad.join(", ")}.`);
  return [...new Set([...EVAL_WORKFLOWS, ...more])];
}

const WANTED = /(^|\/)(scorecard\.json|lane-status\.json|lane-timing\.json|tier\.json)$/;
// Well under the Worker's 128 MB memory limit: the zip and its inflated files are both held in memory.
const MAX_ARTIFACT_BYTES = 48 * 1024 * 1024;

/** Release tags (vX.Y.Z, vX.Y.Z-rcN) and agent package tags, whatever event started the run. */
export const TAG_REF = /^(v\d+(\.\d+){2,3}(-rc\d+)?|agent-pkg-.+)$/;

export interface ScenarioRow {
  category: string;
  scenario_id: string;
  lane: string | null;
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
  kind: "scenario" | "task" | "pc-evals";
  /** AI PC evals only: the task's time cap, the judge's tokens, which attempt this was, and the task's fingerprint. */
  cap_s?: number | null;
  judge_tokens?: number | null;
  attempt?: number | null;
  fingerprint?: string | null;
}

export interface PcFiles {
  summaries: PcSummary[];
  verdict: PcVerdict | null;
  stability: PcStabilityTask[] | null;
}

export interface ParsedArtifact {
  scenarios: ScenarioRow[];
  tier: string | null;
  agentModel: string | null;
  harness: string | null;
  /** The model a task suite ran. The flagship's outcomes job pins its own, so it can differ from the agent model. */
  taskModel: string | null;
  judgeModel: string | null;
  ref: string | null;
  laneMinutes: number | null;
  /** Set when the artifact is an AI PC evals artifact; it then holds nothing else. */
  pc: PcFiles | null;
}

const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
// Scorecards sometimes carry the literal string "null" where a value is absent.
const str = (v: unknown): string | null =>
  typeof v === "string" && v.trim() && !/^(null|none|undefined)$/i.test(v.trim()) ? v.trim() : null;
const short = (v: unknown, n = 300): string | null => {
  const s = str(v);
  return s ? (s.length > n ? s.slice(0, n - 1) + "…" : s) : null;
};

interface AgentScorecard {
  config?: { model?: string; agent_model?: string; harness?: string };
  scenarios?: Record<string, unknown>[];
}
interface TasksScorecard {
  suite?: string;
  model?: string;
  tasks?: Record<string, unknown>[];
}

/**
 * What the Claude CLI billed for a scenario, over every role (driver, judge).
 * `cost_estimate.estimated_usd` is not used: the driving model writes that
 * figure into its own answer, so it is a guess, not what was billed.
 */
export function claudeCost(s: Record<string, unknown>): number | null {
  const roles = ((s.claude_usage ?? {}) as { roles?: Record<string, { cost_usd?: unknown }> }).roles;
  const costs = Object.values(roles ?? {}).map((r) => num(r?.cost_usd)).filter((c): c is number => c != null);
  return costs.length ? costs.reduce((a, b) => a + b, 0) : null;
}

/** Rows from one `gaia eval agent` scorecard. */
export function parseAgentScorecard(sc: AgentScorecard, dirCategory: string, lane: string | null): ScenarioRow[] {
  return (sc.scenarios ?? []).map((s) => {
    const perf = (s.performance_summary ?? {}) as Record<string, unknown>;
    const tools = (s.tool_usage ?? {}) as Record<string, unknown>;
    return {
      category: str(s.category) ?? dirCategory,
      scenario_id: String(s.scenario_id),
      lane,
      status: str(s.status) ?? "UNKNOWN",
      score: num(s.overall_score),
      elapsed_s: num(s.elapsed_s),
      cost_usd: claudeCost(s),
      tps: num(perf.avg_tokens_per_second),
      ttft_s: num(perf.avg_time_to_first_token),
      input_tokens: num(perf.total_input_tokens),
      output_tokens: num(perf.total_output_tokens),
      tool_calls: num(perf.total_tool_calls) ?? num(tools.total_tool_calls),
      turns: Array.isArray(s.turns) ? s.turns.length : null,
      root_cause: short(s.root_cause),
      kind: "scenario",
    };
  });
}

/**
 * Rows from one `gaia eval tasks` scorecard. A task that never reached the
 * model (the backend refused or was missing) is an infrastructure error, not a
 * failure of the agent, so it is not counted against the pass rate.
 */
export function parseTasksScorecard(sc: TasksScorecard): ScenarioRow[] {
  const suite = str(sc.suite) ?? "tasks";
  return (sc.tasks ?? []).map((t) => {
    const error = str(t.error);
    const infra = !!error && /backend failed|unavailable|HTTP \d{3}|connection|rate limit/i.test(error) && (num(t.output_tokens) ?? 0) === 0;
    const status = t.passed === true ? "PASS" : t.timed_out === true ? "TIMEOUT" : infra ? "INFRA_ERROR" : "FAIL";
    return {
      category: suite,
      scenario_id: String(t.id),
      lane: null,
      status,
      score: null,
      elapsed_s: num(t.wall_seconds),
      cost_usd: num(t.cost_usd),
      tps: null,
      ttft_s: null,
      input_tokens: num(t.input_tokens),
      output_tokens: num(t.output_tokens),
      tool_calls: num(t.tool_calls),
      turns: num(t.steps),
      root_cause: short(error ?? t.why),
      kind: "task",
    };
  });
}

/** The one value every scorecard of a run agrees on; two different values mean the run mixed agents. */
function agree(what: string, a: string | null, b: string | null): string | null {
  if (a && b && a !== b) throw new Error(`Scorecards disagree on the ${what} (${a} and ${b}); one run must measure one ${what}.`);
  return a ?? b;
}

/**
 * An AI PC evals artifact holds the three answer-free files and nothing else.
 * Anything more (a grader's scorecard, a judge's input) could carry an answer,
 * so the whole artifact is refused and none of it is read.
 */
async function parsePcArtifact(zip: Uint8Array, entries: ZipEntry[]): Promise<PcFiles> {
  const stray = entries.filter((e) => !isPcFile(e.name)).map((e) => e.name);
  if (stray.length) {
    throw new Error(
      `It is an AI PC evals artifact but also holds ${stray.slice(0, 5).join(", ")}${stray.length > 5 ? ` and ${stray.length - 5} more` : ""}. ` +
        "Nothing in it was read, because a file beyond the three summary files could carry a secret answer. Upload only pc-evals-summary.json, pc-evals-stability.json and pc-evals-verdict.json.",
    );
  }
  const out: PcFiles = { summaries: [], verdict: null, stability: null };
  for (const e of entries) {
    let raw: unknown;
    try {
      raw = JSON.parse(await readText(zip, e));
    } catch (err) {
      throw new Error(`${e.name} is not valid JSON: ${(err as Error).message}`, { cause: err });
    }
    if (e.name.endsWith("pc-evals-summary.json")) out.summaries.push(parsePcSummary(raw, e.name));
    else if (e.name.endsWith("pc-evals-stability.json")) out.stability = parsePcStability(raw, e.name);
    else out.verdict = parsePcVerdict(raw, e.name);
  }
  return out;
}

/** Parse every scorecard and lane file inside one artifact zip. */
export async function parseArtifact(zip: Uint8Array): Promise<ParsedArtifact> {
  const out: ParsedArtifact = { scenarios: [], tier: null, agentModel: null, harness: null, taskModel: null, judgeModel: null, ref: null, laneMinutes: null, pc: null };
  const files = listZip(zip).filter((e) => !e.name.endsWith("/"));
  if (files.some((e) => isPcFile(e.name))) {
    out.pc = await parsePcArtifact(zip, files);
    return out;
  }
  const entries = files.filter((e) => WANTED.test(e.name));
  let lane: string | null = null;
  const json = async (name: string) => JSON.parse(await readText(zip, entries.find((e) => e.name === name)!)) as Record<string, unknown>;
  for (const e of entries) {
    if (e.name.endsWith("lane-status.json")) {
      const s = await json(e.name);
      lane = str(s.lane);
      out.tier ??= str(s.tier);
      out.agentModel ??= str(s.agent_model);
    } else if (e.name.endsWith("lane-timing.json")) {
      out.laneMinutes = num((await json(e.name)).total_minutes);
    } else if (e.name.endsWith("tier.json")) {
      const t = await json(e.name);
      out.tier = str(t.tier) ?? out.tier;
      out.agentModel ??= str(t.agent_model);
      out.ref = str(t.ref);
    }
  }
  for (const e of entries.filter((x) => x.name.endsWith("scorecard.json"))) {
    const sc = (await json(e.name)) as AgentScorecard & TasksScorecard;
    if (Array.isArray(sc.scenarios)) {
      const dir = e.name.split("/").slice(-2, -1)[0] ?? "uncategorised";
      out.scenarios.push(...parseAgentScorecard(sc, dir, lane));
      out.judgeModel ??= str(sc.config?.model);
      out.agentModel = agree("agent model", out.agentModel, str(sc.config?.agent_model));
      out.harness = agree("harness", out.harness, str(sc.config?.harness));
    } else if (Array.isArray(sc.tasks)) {
      out.scenarios.push(...parseTasksScorecard(sc));
      out.taskModel ??= str(sc.model);
    }
  }
  return out;
}

export interface PcPart {
  run: PcRun;
  rows: ScenarioRow[];
  agentModel: string | null;
  judgeModel: string | null;
}

/** The AI PC evals part of a run, from the artifacts of all its machines; null when the run has none. */
export function pcPartOf(parsed: ParsedArtifact[]): PcPart | null {
  const files = parsed.map((p) => p.pc).filter((x): x is PcFiles => !!x);
  if (!files.length) return null;
  const summaries = files.flatMap((f) => f.summaries);
  const verdicts = files.map((f) => f.verdict).filter((x): x is PcVerdict => !!x);
  const stabilities = files.map((f) => f.stability).filter((x): x is PcStabilityTask[] => !!x);
  if (!summaries.length) throw new Error("Its AI PC evals artifacts hold no pc-evals-summary.json, so nothing says what ran.");
  if (verdicts.length > 1) throw new Error(`It has ${verdicts.length} pc-evals-verdict.json files; a run has one verdict.`);
  if (stabilities.length > 1) throw new Error(`It has ${stabilities.length} pc-evals-stability.json files; a run has one.`);
  const rows = summaries.flatMap((s) => s.tasks);
  const seen = new Set<string>();
  for (const r of rows) {
    const k = `${r.category}/${r.scenario_id}`;
    if (seen.has(k)) throw new Error(`Task ${k} was reported by two machines of the same run.`);
    seen.add(k);
  }
  return {
    run: mergePcRun(summaries, verdicts[0] ?? null, stabilities[0] ?? null),
    rows,
    agentModel: summaries.map((x) => x.agentModel).find((x) => x) ?? null,
    judgeModel: summaries.map((x) => x.judgeModel).find((x) => x) ?? null,
  };
}

interface GhRun {
  id: number;
  event: string;
  head_branch: string | null;
  head_sha: string;
  created_at: string;
  updated_at: string;
  run_started_at?: string;
  status: string;
  conclusion: string | null;
  html_url: string;
  name: string;
  run_attempt: number;
}

/** GitHub deletes eval artifacts after this many days, so older runs can never be read. */
export const EVAL_ARTIFACT_DAYS = 14;

/** New or changed runs downloaded per invocation; the rest wait for the next run (artifacts last 14 days). */
const MAX_RUNS_PER_INVOCATION = 40;

/** A finished run with no results: remembered, so it is not fetched again and the page can show that it measured nothing. */
async function storeEmptyRun(db: D1Database, run: GhRun, tier: string | null = null): Promise<void> {
  await writeAtomic(db, [
    db.prepare("DELETE FROM eval_scenarios WHERE run_id = ?").bind(run.id),
    db.prepare("DELETE FROM pc_eval_runs WHERE run_id = ?").bind(run.id),
    db.prepare(
      "INSERT OR REPLACE INTO eval_runs (run_id, workflow, event, ref, is_tag, sha, created_at, conclusion, tier, agent_model, judge_model, minutes, lanes, html_url, collected_at, run_attempt) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, 0, ?, ?, ?)",
    ).bind(run.id, run.name, run.event, run.head_branch, TAG_REF.test(run.head_branch ?? "") ? 1 : 0, run.head_sha, run.created_at, run.conclusion, tier, run.html_url, new Date().toISOString(), run.run_attempt),
  ]);
}

export async function collectEvals(env: CollectEnv, f: Fetcher, days: number, today: Date, refresh = false): Promise<string> {
  const since = new Date(today.getTime() - days * 86_400_000).toISOString().slice(0, 10);
  // Stored attempt per run: a re-run of failed lanes keeps the run id but bumps the attempt.
  const stored = (await env.DB.prepare("SELECT run_id, run_attempt, collected_at FROM eval_runs").all<{ run_id: number; run_attempt: number; collected_at: string }>()).results;
  const known = new Map(stored.map((r) => [r.run_id, r.run_attempt]));
  const readAt = new Map(stored.map((r) => [r.run_id, r.collected_at]));
  let deferred = 0;
  let attempted = 0;
  let runsRead = 0;
  let scenarios = 0;
  let noArtifacts = 0;
  let skippedRuns = 0;
  let kept = 0;
  const failures: string[] = [];
  const todo: GhRun[] = [];
  for (const wf of evalWorkflows(env.EXTRA_EVAL_WORKFLOWS)) {
    for (const conclusion of [...CONCLUSIONS, SKIPPED_NIGHTS]) {
      const runs: GhRun[] = [];
      const url = `https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/${wf}/runs?status=${conclusion}&per_page=100&created=%3E%3D${since}`;
      // The Actions API lists at most 1,000 runs per query; the page guard fails past that rather than cut the list off.
      for await (const res of githubPages<{ workflow_runs: GhRun[] }>(f, env, url, 10)) runs.push(...res.workflow_runs);
      todo.push(...runs.filter((r) => refresh || known.get(r.id) !== r.run_attempt));
    }
  }
  // Newest first across all workflows, so the cap never holds recent results back for old ones.
  // A refresh starts with the runs read longest ago, so repeated refreshes work through every run.
  todo.sort((a, b) => (refresh ? (readAt.get(a.id) ?? "").localeCompare(readAt.get(b.id) ?? "") : 0) || b.created_at.localeCompare(a.created_at));
  for (const run of todo) {
    if (attempted >= MAX_RUNS_PER_INVOCATION) {
      deferred++;
      continue;
    }
    try {
      if (run.conclusion === "skipped") {
        // Nothing ran, so there is nothing to download; it is stored so a skipped night shows as one.
        await storeEmptyRun(env.DB, run);
        skippedRuns++;
        continue;
      }
      attempted++;
      const arts: { artifacts: { id: number; name: string; size_in_bytes: number; expired: boolean }[] } = { artifacts: [] };
      const artsUrl = `https://api.github.com/repos/${env.GITHUB_REPO}/actions/runs/${run.id}/artifacts?per_page=100`;
      for await (const p of githubPages<typeof arts>(f, env, artsUrl, 10)) arts.artifacts.push(...p.artifacts.filter((a) => EVAL_ARTIFACT.test(a.name)));
      const unusable = arts.artifacts.filter((a) => a.expired || a.size_in_bytes > MAX_ARTIFACT_BYTES);
      if (unusable.length && known.get(run.id) === run.run_attempt) {
        // Already stored from when its artifacts were readable; a refresh keeps that data.
        kept++;
        continue;
      }
      if (unusable.length) {
        // A run stored without some of its artifacts would show a wrong pass rate forever.
        throw new Error(
          `Run ${run.id} has artifacts that cannot be read (${unusable.map((a) => `${a.name}: ${a.expired ? "expired" : `${Math.round(a.size_in_bytes / 1e6)} MB`}`).join(", ")}). ` +
            `Expired artifacts cannot be recovered; raise MAX_ARTIFACT_BYTES in src/evals.ts only if the Worker's memory allows it.`,
        );
      }
      const parsed: ParsedArtifact[] = [];
      for (const a of arts.artifacts) {
        const res = await githubDownload(env, f, `https://api.github.com/repos/${env.GITHUB_REPO}/actions/artifacts/${a.id}/zip`);
        if (!res.ok) throw new Error(`Downloading artifact "${a.name}" of run ${run.id} returned HTTP ${res.status}. ${refusal(res, `https://api.github.com/repos/${env.GITHUB_REPO}/actions/artifacts/${a.id}/zip`)}`);
        try {
          parsed.push(await parseArtifact(new Uint8Array(await res.arrayBuffer())));
        } catch (e) {
          throw new Error(`Artifact "${a.name}" of run ${run.id} could not be read: ${(e as Error).message}`, { cause: e });
        }
      }
      const pc = pcPartOf(parsed);
      const rows = [...parsed.flatMap((p) => p.scenarios), ...(pc?.rows ?? [])];
      if (rows.length === 0 && !pc) {
        // Remembered as having no scorecards, so it is not downloaded again every night. The tier
        // says what the run was for: a final tag's "verify" run is not meant to measure anything.
        await storeEmptyRun(env.DB, run, parsed.map((p) => p.tier).find((t) => t != null) ?? null);
        noArtifacts++;
        continue;
      }
      const pick = <K extends keyof ParsedArtifact>(k: K) => parsed.map((p) => p[k]).find((v) => v != null) ?? null;
      let harness: string | null = null;
      let agentModel: string | null = null;
      try {
        for (const p of parsed) {
          harness = agree("harness", harness, p.harness);
          agentModel = agree("agent model", agentModel, p.agentModel);
        }
        // A task-only run (SWE-bench) is described by the model its tasks ran.
        agentModel ??= pick("taskModel") as string | null;
      } catch (e) {
        throw new Error(`Run ${run.id}: ${(e as Error).message}`, { cause: e });
      }
      const tagRef = pick("ref") as string | null;
      const ref = tagRef ? tagRef.replace(/^refs\/(tags|heads)\//, "") : run.head_branch;
      // A dispatch on a tag (how RCs are often re-measured) is still a release eval.
      const isTag = tagRef?.startsWith("refs/tags/") || TAG_REF.test(ref ?? "");
      const tier = (pick("tier") as string | null) ?? (run.event === "pull_request" ? "pr" : null);
      const minutes = Math.max(0, ...parsed.map((p) => p.laneMinutes ?? 0)) || null;
      // One transaction, run row included: a run is either fully stored or not at all (and retried next night).
      await writeAtomic(env.DB, [
        env.DB.prepare("DELETE FROM eval_scenarios WHERE run_id = ?").bind(run.id),
        env.DB.prepare("DELETE FROM pc_eval_runs WHERE run_id = ?").bind(run.id),
        ...insertMany(env.DB, "eval_scenarios",
          ["run_id", "category", "scenario_id", "lane", "status", "score", "elapsed_s", "cost_usd", "tps", "ttft_s", "input_tokens", "output_tokens", "tool_calls", "turns", "root_cause", "kind", "cap_s", "judge_tokens", "attempt", "fingerprint"],
          rows.map((r) => [run.id, r.category, r.scenario_id, r.lane, r.status, r.score, r.elapsed_s, r.cost_usd, r.tps, r.ttft_s, r.input_tokens, r.output_tokens, r.tool_calls, r.turns, r.root_cause, r.kind,
            r.cap_s ?? null, r.judge_tokens ?? null, r.attempt ?? null, r.fingerprint ?? null])),
        ...(pc
          ? [
              env.DB.prepare(
                "INSERT INTO pc_eval_runs (run_id, bench_version, tasks_fingerprint, tier, harness, isolation, audit, skipped, legs, queue_min, setup_min, agent_min, grading_min, verdict, enforced, verdict_reasons, waiver_by, stability) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
              ).bind(
                run.id, pc.run.benchVersion, pc.run.tasksFingerprint, pc.run.tier, pc.run.harness, pc.run.isolation, pc.run.audit, pc.run.skipped, pc.run.legs,
                pc.run.minutes.queue, pc.run.minutes.setup, pc.run.minutes.agent, pc.run.minutes.grading,
                pc.run.verdict?.verdict ?? null, pc.run.verdict ? (pc.run.verdict.enforced ? 1 : 0) : null,
                pc.run.verdict ? JSON.stringify(pc.run.verdict.reasons) : null, pc.run.verdict?.waiverBy ?? null,
                pc.run.stability ? JSON.stringify(pc.run.stability) : null,
              ),
            ]
          : []),
        env.DB.prepare(
          "INSERT OR REPLACE INTO eval_runs (run_id, workflow, event, ref, is_tag, sha, created_at, conclusion, tier, agent_model, harness, judge_model, minutes, lanes, html_url, collected_at, run_attempt) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ).bind(
          run.id, run.name, run.event, ref, isTag ? 1 : 0, run.head_sha, run.created_at, run.conclusion, tier,
          agentModel ?? pc?.agentModel ?? null, harness ?? pc?.run.harness ?? null, pick("judgeModel") ?? pc?.judgeModel ?? null, minutes, parsed.length, run.html_url, new Date().toISOString(), run.run_attempt,
        ),
      ]);
      runsRead++;
      scenarios += rows.length;
    } catch (e) {
      // One unreadable run must not stop the others; it is retried next night and reported below.
      failures.push((e as Error).message);
    }
  }
  const summary =
    `${runsRead} eval runs, ${scenarios} scenario results` +
    (noArtifacts ? `; ${noArtifacts} finished runs had no scorecards` : "") +
    (skippedRuns ? `; ${skippedRuns} skipped runs recorded` : "") +
    (kept ? `; ${kept} stored runs kept as stored (their artifacts have expired)` : "") +
    (deferred ? `; ${deferred} more runs left for the next collection (at most ${MAX_RUNS_PER_INVOCATION} per run)` : "");
  if (failures.length) throw new Error(`${summary}; ${failures.length} run(s) could not be read: ${failures.join(" | ")}`);
  return summary;
}
