// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Pulls public data once a day (or on demand) and stores one row per metric
 * per day in D1. A failing source is recorded in `collect_log` and re-thrown so
 * the nightly run reports it; nothing is filled in with a guessed value.
 */

import { checkAlerts, type AlertEnv } from "./alerts";
import { collectCoverage } from "./coverage";
import { RUNNING, UNFINISHED } from "./collectlog";
import { fillCover } from "./downloads";
import { collectTraffic } from "./traffic";
import { collectEvalBaselines } from "./evalbaselines";
import { collectEvalIssues } from "./evalissues";
import { collectEvals, EVAL_ARTIFACT_DAYS } from "./evals";
import { collectTests } from "./tests";
import { collectCodeStats, collectComments, collectCommits, collectForks, collectItems, collectPackageHistory, collectStars } from "./history";

export interface CollectEnv extends AlertEnv {
  DB: D1Database;
  GITHUB_REPO: string;
  NPM_PACKAGE: string;
  PYPI_PACKAGE: string;
  GITHUB_TOKEN?: string;
  /** More eval workflow files to read, comma-separated (for example eval_pc_evals.yml). */
  EXTRA_EVAL_WORKFLOWS?: string;
}

export type Fetcher = (url: string, init?: RequestInit) => Promise<Response>;

interface GhAsset {
  name: string;
  download_count: number;
}
interface GhRelease {
  tag_name: string;
  draft: boolean;
  prerelease: boolean;
  published_at: string | null;
  html_url: string;
  assets: GhAsset[];
}
interface GhRun {
  id: number;
  name: string | null;
  head_branch: string | null;
  event: string;
  status: string;
  conclusion: string | null;
  head_sha: string;
  run_attempt: number;
  created_at: string;
  run_started_at: string | null;
  updated_at: string;
  /** `.github/workflows/x.yml`, or `dynamic/...` for GitHub's own workflows. */
  path?: string;
}

/** Dynamic workflows (CodeQL default setup, Dependabot) name each run after its PR or package; group them. */
export function workflowName(r: { name: string | null; event?: string; path?: string }): string {
  const name = r.name ?? "(unnamed)";
  if (r.event !== "dynamic") return name;
  if (r.path === "dynamic/github-code-scanning/codeql") return "CodeQL (default setup)";
  if (name.startsWith("Graph Update:")) return "Dependabot graph update";
  if (r.path?.startsWith("dynamic/dependabot/")) return "Dependabot updates";
  return name;
}

const MAX_PAGES = 60;

export const utcDay = (d: Date = new Date()): string => d.toISOString().slice(0, 10);

export function ghHeaders(env: CollectEnv): HeadersInit {
  const h: Record<string, string> = {
    Accept: "application/vnd.github+json",
    "User-Agent": "gaia-admin-collector",
  };
  if (env.GITHUB_TOKEN) h.Authorization = `Bearer ${env.GITHUB_TOKEN}`;
  return h;
}

/**
 * GitHub serves job logs and artifact zips through a redirect to signed
 * storage. The token must not follow it (storage rejects it with 401), so the
 * redirect is taken by hand without credentials.
 */
export async function githubDownload(env: CollectEnv, f: Fetcher, url: string): Promise<Response> {
  let res = await f(url, { headers: ghHeaders(env), redirect: "manual" });
  const location = res.headers.get("location");
  if (res.status >= 300 && res.status < 400 && location) res = await f(location);
  return res;
}

/** What a refusal means and what to do, by who refused. */
export function refusal(res: Response, url: string): string {
  const github = new URL(url).hostname === "api.github.com";
  if (!github) return res.status === 429 ? "That registry is limiting requests; the last run of the night tries again." : "Check the package name and that the registry is up.";
  if (res.status === 429 || (res.status === 403 && res.headers.get("x-ratelimit-remaining") === "0")) {
    return "The GitHub rate limit is used up: set the GITHUB_TOKEN secret, or wait an hour (see workers/admin/README.md).";
  }
  if (res.status === 403) return "GITHUB_TOKEN lacks a permission this needs: see the token's permissions in workers/admin/README.md.";
  return "Check the URL and the token's permissions.";
}

async function getOk(f: Fetcher, url: string, init?: RequestInit): Promise<Response> {
  const res = await f(url, init);
  if (!res.ok) {
    throw new Error(`GET ${url} returned HTTP ${res.status}. ${refusal(res, url)}`);
  }
  return res;
}

export async function getJson<T>(f: Fetcher, url: string, init?: RequestInit): Promise<T> {
  return (await (await getOk(f, url, init)).json()) as T;
}

/** The `rel="next"` URL of a GitHub `Link` header, or null on the last page, where GitHub sends none. */
export function nextPageUrl(res: Response, from: string): string | null {
  const next = /<([^>]*)>\s*;\s*rel="next"/.exec(res.headers.get("link") ?? "")?.[1];
  if (!next) return null;
  // The token goes with the request, so the link may only lead back to the host that sent it.
  if (new URL(next).origin !== new URL(from).origin) throw new Error(`The next-page link from ${from} leads to another host: ${next}`);
  return next;
}

/**
 * Every page of a GitHub list, one response body at a time. Pages are followed
 * by the `Link` header, never by counting entries: GitHub can return a short
 * page in the middle of a list.
 */
export async function* githubPages<T>(f: Fetcher, env: CollectEnv, first: string, maxPages: number, accept?: string): AsyncGenerator<T> {
  const headers = { ...(ghHeaders(env) as Record<string, string>), ...(accept ? { Accept: accept } : {}) };
  let url: string | null = first;
  for (let page = 1; url; page++) {
    if (page > maxPages) throw new Error(`Hit the ${maxPages}-page guard fetching ${first}; raise it deliberately if the list really is this long.`);
    const res = await getOk(f, url, { headers });
    yield (await res.json()) as T;
    url = nextPageUrl(res, url);
  }
}

// One JSON value per statement, kept well under D1's 2 MB limit for a bound value.
const MAX_JSON_BYTES = 1_000_000;

/**
 * Bulk INSERT: rows are bound as one JSON array and expanded with json_each, so
 * thousands of rows cost one statement. That keeps a nightly run to a few dozen
 * statements, far below D1's per-invocation query limit.
 */
export function insertMany(db: D1Database, table: string, cols: string[], rows: unknown[][], verb = "INSERT OR REPLACE", upsert = ""): D1PreparedStatement[] {
  const select = cols.map((_, i) => `json_extract(value, '$[${i}]')`).join(", ");
  // SQLite needs the WHERE before an ON CONFLICT clause on INSERT ... SELECT.
  const sql = `${verb} INTO ${table} (${cols.join(", ")}) SELECT ${select} FROM json_each(?)${upsert ? ` WHERE true ${upsert}` : ""}`;
  const out: D1PreparedStatement[] = [];
  let chunk: string[] = [];
  let size = 2;
  const flush = () => {
    if (chunk.length) out.push(db.prepare(sql).bind(`[${chunk.join(",")}]`));
    chunk = [];
    size = 2;
  };
  const enc = new TextEncoder();
  for (const r of rows) {
    const j = JSON.stringify(r);
    const bytes = enc.encode(j).length;
    if (size + bytes + 1 > MAX_JSON_BYTES) flush();
    chunk.push(j);
    size += bytes + 1;
  }
  flush();
  return out;
}

/** All statements in one D1 batch, which runs as a single transaction: all or nothing. */
export async function writeAtomic(db: D1Database, stmts: D1PreparedStatement[]): Promise<void> {
  if (stmts.length) await db.batch(stmts);
}

/**
 * Start of the incremental window for a source: one day before its last
 * successful collection, so a run of missed nights is caught up instead of
 * leaving changes from the gap unseen. Undefined means read the full history.
 */
export async function sinceLastSuccess(db: D1Database, source: string): Promise<string | undefined> {
  const r = await db
    .prepare("SELECT MAX(finished_at) AS at FROM collect_log WHERE source = ? AND ok = 1")
    .bind(source)
    .first<{ at: string | null }>();
  return r?.at ? utcDay(new Date(Date.parse(r.at) - 86_400_000)) : undefined;
}

/** Logged as unfinished first, so a run the platform kills leaves a failure behind instead of nothing. */
async function step(db: D1Database, source: string, fn: () => Promise<string>): Promise<void> {
  const begun = await db
    .prepare("INSERT INTO collect_log (finished_at, source, ok, detail) VALUES (?, ?, 0, ?) RETURNING id")
    .bind(new Date().toISOString(), source, `${UNFINISHED}: still running, or stopped by Cloudflare's time or memory limit.`)
    .first<{ id: number }>();
  const log = (ok: boolean, detail: string) =>
    db.prepare("UPDATE collect_log SET finished_at = ?, ok = ?, detail = ? WHERE id = ?").bind(new Date().toISOString(), ok ? 1 : 0, detail, begun!.id).run();
  try {
    await log(true, await fn());
  } catch (e) {
    await log(false, (e as Error).message);
    throw new Error(`[collector:${source}] ${(e as Error).message}`, { cause: e });
  }
}

export async function collectReleases(env: CollectEnv, f: Fetcher, day: string): Promise<string> {
  const all: GhRelease[] = [];
  const url = `https://api.github.com/repos/${env.GITHUB_REPO}/releases?per_page=100`;
  for await (const batch of githubPages<GhRelease[]>(f, env, url, MAX_PAGES)) {
    if (!Array.isArray(batch)) throw new Error(`Response from ${url} is not an array of releases.`);
    all.push(...batch);
  }
  const live = all.filter((r) => !r.draft && r.published_at);
  const assets = live.flatMap((r) => r.assets.map((a) => [day, r.tag_name, a.name, a.download_count]));
  // One transaction: a half-written day would show up as a false spike the next day.
  await writeAtomic(env.DB, [
    env.DB.prepare("DELETE FROM asset_snapshots WHERE day = ?").bind(day),
    env.DB.prepare("DELETE FROM download_cover WHERE day = ?").bind(day),
    ...insertMany(env.DB, "releases", ["tag", "published_at", "prerelease", "html_url"], live.map((r) => [r.tag_name, r.published_at, r.prerelease ? 1 : 0, r.html_url])),
    ...insertMany(env.DB, "asset_snapshots", ["day", "tag", "asset", "downloads"], assets),
  ]);
  await fillCover(env.DB);
  return `${live.length} releases, ${assets.length} assets`;
}

export async function collectRepo(env: CollectEnv, f: Fetcher, day: string): Promise<string> {
  const r = await getJson<{ stargazers_count: number; forks_count: number; open_issues_count: number }>(
    f,
    `https://api.github.com/repos/${env.GITHUB_REPO}`,
    { headers: ghHeaders(env) },
  );
  await env.DB.prepare(
    "INSERT OR REPLACE INTO repo_snapshots (day, stars, forks, open_issues) VALUES (?, ?, ?, ?)",
  )
    .bind(day, r.stargazers_count, r.forks_count, r.open_issues_count)
    .run();
  return `${r.stargazers_count} stars, ${r.forks_count} forks`;
}

const MIN_WINDOW_MS = 60_000;
const isoSec = (ms: number): string => new Date(ms).toISOString().slice(0, 19) + "Z";

/**
 * Runs created in [startMs, endMs]. The Actions API returns at most 1,000 runs
 * per query, so a window that reports more is split in half and each half is
 * fetched on its own; a window that cannot be split further is an error rather
 * than a silently truncated day.
 */
async function fetchRunWindow(env: CollectEnv, f: Fetcher, startMs: number, endMs: number): Promise<GhRun[]> {
  const created = encodeURIComponent(`${isoSec(startMs)}..${isoSec(endMs)}`);
  const runs: GhRun[] = [];
  const url = `https://api.github.com/repos/${env.GITHUB_REPO}/actions/runs?per_page=100&created=${created}`;
  let first = true;
  for await (const res of githubPages<{ total_count: number; workflow_runs: GhRun[] }>(f, env, url, 10)) {
    if (first && res.total_count > 1000) {
      if (endMs - startMs <= MIN_WINDOW_MS) {
        throw new Error(
          `More than 1,000 workflow runs between ${isoSec(startMs)} and ${isoSec(endMs)}; the Actions API would truncate.`,
        );
      }
      const mid = Math.floor((startMs + endMs) / 2);
      return [...(await fetchRunWindow(env, f, startMs, mid)), ...(await fetchRunWindow(env, f, mid + 1000, endMs))];
    }
    first = false;
    runs.push(...res.workflow_runs);
  }
  return runs;
}

export async function collectRuns(
  env: CollectEnv,
  f: Fetcher,
  days: number,
  today: Date,
  skipDays = 0,
): Promise<string> {
  const dayStart = Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate());
  let total = 0;
  for (let i = skipDays; i < skipDays + days; i++) {
    const start = dayStart - i * 86_400_000;
    const runs = await fetchRunWindow(env, f, start, start + 86_399_000);
    const rows = runs.map((r) => {
      const begun = Date.parse(r.run_started_at ?? r.created_at);
      const end = Date.parse(r.updated_at);
      const done = r.status === "completed" && Number.isFinite(begun) && Number.isFinite(end);
      return [r.id, workflowName(r), r.head_branch, r.event, r.status, r.conclusion, r.head_sha, r.run_attempt, r.created_at,
        done ? Math.max(0, Math.round((end - begun) / 1000)) : null];
    });
    await writeAtomic(env.DB, insertMany(env.DB, "workflow_runs",
      ["id", "workflow", "branch", "event", "status", "conclusion", "head_sha", "run_attempt", "created_at", "duration_s"], rows));
    total += runs.length;
  }
  return `${total} runs over ${days} day(s)`;
}

export const SOURCES = ["releases", "repo", "stars", "forks", "issues", "comments", "commits", "code stats", "package history", "traffic", "runs", "tests", "evals", "eval baselines", "eval issues", "coverage", "alerts"] as const;

/**
 * The night's runs (wrangler.toml), a few minutes apart. Each gets its own time
 * and memory, so thousands of CI runs cannot stop the evals from being read.
 */
export const NIGHTLY: Record<string, readonly (typeof SOURCES)[number][] | "retry" | "alerts"> = {
  "17 3 * * *": ["releases", "repo", "stars", "forks", "issues", "comments", "commits", "code stats", "package history", "traffic"],
  "27 3 * * *": ["runs"],
  "37 3 * * *": ["tests", "evals", "eval baselines", "eval issues", "coverage"],
  // Whatever did not succeed tonight. GitHub's line counts are usually ready by now.
  "57 3 * * *": "retry",
  // On their own, so a source that gets its run killed cannot silence the alert about it.
  "17 4 * * *": "alerts",
};

export async function collectNightly(env: CollectEnv, cron: string, opts: { fetcher?: Fetcher; now?: Date } = {}): Promise<void> {
  const plan = NIGHTLY[cron];
  if (!plan) throw new Error(`No sources are planned for the schedule "${cron}": add it to NIGHTLY in src/collector.ts.`);
  if (plan === "alerts") return collectAll(env, { runDays: 3, only: [], ...opts });
  if (plan !== "retry") return collectAll(env, { runDays: 3, only: [...plan], alerts: false, ...opts });
  const since = new Date((opts.now ?? new Date()).getTime() - 3 * 3_600_000).toISOString();
  const done = (await env.DB.prepare(`SELECT DISTINCT source FROM collect_log WHERE (ok = 1 AND finished_at >= ?) OR ${RUNNING}`).bind(since).all<{ source: string }>()).results.map((r) => r.source);
  return collectAll(env, { runDays: 3, only: SOURCES.filter((s) => s !== "alerts" && !done.includes(s)), alerts: false, ...opts });
}

/** Names in `only` that are not a known source; the caller should reject them before collecting. */
export function unknownSources(only: string[] | undefined): string[] {
  return (only ?? []).filter((o) => !(SOURCES as readonly string[]).includes(o));
}

export async function collectAll(
  env: CollectEnv,
  opts: { runDays: number; skipDays?: number; fullHistory?: boolean; only?: string[]; alerts?: boolean; fetcher?: Fetcher; now?: Date } = { runDays: 3 },
): Promise<void> {
  const f = opts.fetcher ?? ((u, i) => fetch(u, i));
  const now = opts.now ?? new Date();
  const day = utcDay(now);
  const errors: string[] = [];
  const steps: [string, () => Promise<string>][] = [
    ["releases", () => collectReleases(env, f, day)],
    ["repo", () => collectRepo(env, f, day)],
    ["stars", () => collectStars(env, f)],
    ["forks", () => collectForks(env, f)],
    ["issues", async () => collectItems(env, f, opts.fullHistory ? undefined : await sinceLastSuccess(env.DB, "issues"))],
    ["comments", async () => collectComments(env, f, opts.fullHistory ? undefined : await sinceLastSuccess(env.DB, "comments"))],
    ["commits", async () => collectCommits(env, f, opts.fullHistory ? undefined : await sinceLastSuccess(env.DB, "commits"))],
    ["code stats", () => collectCodeStats(env, f)],
    ["package history", () => collectPackageHistory(env, f, now)],
    ["traffic", () => collectTraffic(env, f, day)],
    ["runs", () => collectRuns(env, f, opts.runDays, now, opts.skipDays ?? 0)],
    ["tests", () => collectTests(env, f, opts.runDays, now, opts.skipDays ?? 0, opts.fullHistory ?? false)],
    // Eval artifacts expire after 14 days; reading the last 14 every night keeps a missed night recoverable.
    ["evals", () => collectEvals(env, f, EVAL_ARTIFACT_DAYS, now, opts.fullHistory ?? false)],
    ["eval baselines", () => collectEvalBaselines(env, f)],
    // After evals: an issue counts when it cites a stored eval run.
    ["eval issues", () => collectEvalIssues(env, f, now)],
    ["coverage", () => collectCoverage(env, f)],
    // Last, and after any collection, even of one source: the rules read what was just stored.
    // Not a source, but logged like one so a failed check shows.
    ["alerts", () => checkAlerts(env, f, now.getTime())],
  ];
  // Independent sources: one failing must not stop the others from recording.
  const unknown = unknownSources(opts.only);
  if (unknown.length) throw new Error(`Unknown source(s): ${unknown.join(", ")}. Known: ${SOURCES.join(", ")}.`);
  for (const [name, fn] of steps) {
    if (name === "alerts" ? opts.alerts === false : opts.only && !opts.only.includes(name)) continue;
    try {
      await step(env.DB, name, fn);
    } catch (e) {
      errors.push((e as Error).message);
    }
  }
  if (errors.length) throw new Error(errors.join("\n"));
}
