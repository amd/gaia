// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Issues the evals found. An issue counts when its body cites a collected eval
 * run by its id (the way eval findings are filed: "Run: 49144778847", or the
 * run's URL), or when it carries the `eval-finding` label, for findings from
 * runs this dashboard does not collect (a local eval, a dispatched lane).
 * GitHub's search finds candidates, then the body is checked for the exact id,
 * since search also matches on other tokens.
 *
 * Read with GraphQL: the REST API does not report the pull requests that close
 * an issue.
 */

import { ghHeaders, insertMany, writeAtomic, type CollectEnv, type Fetcher } from "./collector";

/** Runs this recent are searched for; issues found earlier stay stored and are refreshed by number. */
export const ISSUE_SEARCH_DAYS = 30;
// GitHub search allows five OR operators per query.
const IDS_PER_SEARCH = 6;
const REFRESH_BATCH = 40;
const MAX_SEARCH_PAGES = 10;
export const EVAL_FINDING_LABEL = "eval-finding";

export interface FixPr {
  number: number;
  state: string;
  url: string;
  title: string;
}
export interface EvalIssue {
  number: number;
  title: string;
  state: string;
  state_reason: string | null;
  created_at: string;
  closed_at: string | null;
  html_url: string;
  runs: number[];
  prs: FixPr[];
}

interface GqlIssue {
  number: number;
  title: string;
  state: string;
  stateReason: string | null;
  createdAt: string;
  closedAt: string | null;
  url: string;
  body: string;
  labels?: { nodes: { name: string }[] };
  closedByPullRequestsReferences: { nodes: FixPr[] };
}

const FIELDS = `number title state stateReason createdAt closedAt url body labels(first: 30) { nodes { name } }
  closedByPullRequestsReferences(first: 10, includeClosedPrs: true) { nodes { number state url title } }`;

/** The stored eval runs an issue body cites, by exact id; empty when it cites none. */
export function citedRuns(body: string, runIds: Set<number>): number[] {
  const out = new Set<number>();
  for (const m of body.matchAll(/(?<![\d.])\d{8,12}(?!\d|\.\d)/g)) {
    const id = Number(m[0]);
    if (runIds.has(id)) out.add(id);
  }
  return [...out].sort((a, b) => a - b);
}

export function toEvalIssue(i: GqlIssue, runIds: Set<number>): EvalIssue | null {
  const runs = citedRuns(i.body ?? "", runIds);
  const labelled = (i.labels?.nodes ?? []).some((l) => l.name === EVAL_FINDING_LABEL);
  if (!runs.length && !labelled) return null;
  return {
    number: i.number,
    title: i.title,
    state: i.state,
    state_reason: i.stateReason,
    created_at: i.createdAt,
    closed_at: i.closedAt,
    html_url: i.url,
    runs,
    prs: (i.closedByPullRequestsReferences?.nodes ?? []).map((p) => ({ number: p.number, state: p.state, url: p.url, title: p.title })),
  };
}

interface GqlResponse<T> {
  data?: T;
  errors?: { type?: string; message: string; path?: (string | number)[] }[];
}

async function graphql<T>(env: CollectEnv, f: Fetcher, query: string, variables: Record<string, unknown>): Promise<GqlResponse<T>> {
  if (!env.GITHUB_TOKEN) {
    throw new Error("GitHub's GraphQL API needs a token: set the GITHUB_TOKEN secret (see workers/admin/README.md).");
  }
  const res = await f("https://api.github.com/graphql", {
    method: "POST",
    headers: { ...(ghHeaders(env) as Record<string, string>), "Content-Type": "application/json" },
    body: JSON.stringify({ query, variables }),
  });
  if (!res.ok) {
    throw new Error(
      `GitHub GraphQL returned HTTP ${res.status}. ` +
        (res.status === 401 || res.status === 403 ? "Check the GITHUB_TOKEN secret and its permissions (Issues: read)." : "Retry; if it persists, check githubstatus.com."),
    );
  }
  return (await res.json()) as GqlResponse<T>;
}

/** Every issue GitHub's search returns for one query, across pages (candidates; the caller checks each). */
async function searchIssues(env: CollectEnv, f: Fetcher, q: string): Promise<GqlIssue[]> {
  const out: GqlIssue[] = [];
  const query = `query($q: String!, $after: String) { search(query: $q, type: ISSUE, first: 100, after: $after) {
    pageInfo { hasNextPage endCursor } nodes { ... on Issue { ${FIELDS} } } } }`;
  let after: string | null = null;
  for (let page = 1; ; page++) {
    if (page > MAX_SEARCH_PAGES) throw new Error(`Hit the ${MAX_SEARCH_PAGES}-page guard searching issues for "${q}".`);
    const r: GqlResponse<{ search: { pageInfo: { hasNextPage: boolean; endCursor: string | null }; nodes: (GqlIssue | Record<string, never>)[] } }> =
      await graphql(env, f, query, { q, after });
    if (r.errors?.length || !r.data) throw new Error(`Searching issues for "${q}" failed: ${(r.errors ?? []).map((e) => e.message).join("; ") || "no data"}`);
    out.push(...r.data.search.nodes.filter((n): n is GqlIssue => typeof (n as GqlIssue).number === "number"));
    if (!r.data.search.pageInfo.hasNextPage) return out;
    after = r.data.search.pageInfo.endCursor;
  }
}

/** Issues that cite any of these run ids, plus every issue labelled `eval-finding`. */
async function searchCandidates(env: CollectEnv, f: Fetcher, ids: number[]): Promise<GqlIssue[]> {
  const out: GqlIssue[] = [];
  for (let i = 0; i < ids.length; i += IDS_PER_SEARCH) {
    out.push(...(await searchIssues(env, f, `repo:${env.GITHUB_REPO} is:issue ${ids.slice(i, i + IDS_PER_SEARCH).join(" OR ")}`)));
  }
  out.push(...(await searchIssues(env, f, `repo:${env.GITHUB_REPO} is:issue label:${EVAL_FINDING_LABEL}`)));
  return out;
}

/** Stored issues re-read by number, so a state or fix change shows. Numbers GitHub no longer has come back as `gone`. */
async function refreshByNumber(env: CollectEnv, f: Fetcher, numbers: number[]): Promise<{ issues: GqlIssue[]; gone: number[] }> {
  const [owner, name] = env.GITHUB_REPO.split("/");
  const issues: GqlIssue[] = [];
  const gone: number[] = [];
  for (let i = 0; i < numbers.length; i += REFRESH_BATCH) {
    const batch = numbers.slice(i, i + REFRESH_BATCH);
    const query = `query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) {
      ${batch.map((n) => `i${n}: issue(number: ${n}) { ${FIELDS} }`).join("\n")} } }`;
    const r = await graphql<{ repository: Record<string, GqlIssue | null> }>(env, f, query, { owner, name });
    // A deleted or transferred issue is reported as NOT_FOUND for its alias; anything else is a real failure.
    const other = (r.errors ?? []).filter((e) => e.type !== "NOT_FOUND");
    if (other.length || !r.data?.repository) throw new Error(`Re-reading eval issues failed: ${other.map((e) => e.message).join("; ") || "no data"}`);
    for (const n of batch) {
      const issue = r.data.repository[`i${n}`];
      if (issue) issues.push(issue);
      else gone.push(n);
    }
  }
  return { issues, gone };
}

export async function collectEvalIssues(env: CollectEnv, f: Fetcher, today: Date): Promise<string> {
  const since = new Date(today.getTime() - ISSUE_SEARCH_DAYS * 86_400_000).toISOString();
  const runs = (await env.DB.prepare("SELECT run_id, created_at FROM eval_runs WHERE lanes > 0").all<{ run_id: number; created_at: string }>()).results;
  const runIds = new Set(runs.map((r) => r.run_id));
  const recent = runs.filter((r) => r.created_at >= since).map((r) => r.run_id).sort((a, b) => b - a);
  const stored = (await env.DB.prepare("SELECT number FROM eval_issues").all<{ number: number }>()).results.map((r) => r.number);

  const found = new Map<number, EvalIssue>();
  for (const c of await searchCandidates(env, f, recent)) {
    const e = toEvalIssue(c, runIds);
    if (e) found.set(e.number, e);
  }
  const { issues, gone } = await refreshByNumber(env, f, stored.filter((n) => !found.has(n)));
  const dropped = [...gone];
  for (const c of issues) {
    const e = toEvalIssue(c, runIds);
    if (e) found.set(e.number, e);
    // It no longer cites an eval run or carries the label, so it is no longer counted as one.
    else dropped.push(c.number);
  }
  const at = new Date().toISOString();
  const list = [...found.values()];
  await writeAtomic(env.DB, [
    // One bound JSON array, not one parameter per issue: D1 allows 100 bound parameters.
    ...(dropped.length ? [env.DB.prepare("DELETE FROM eval_issues WHERE number IN (SELECT value FROM json_each(?))").bind(JSON.stringify(dropped))] : []),
    ...insertMany(env.DB, "eval_issues", ["number", "title", "state", "state_reason", "created_at", "closed_at", "html_url", "runs", "prs", "checked_at"],
      list.map((i) => [i.number, i.title, i.state, i.state_reason, i.created_at, i.closed_at, i.html_url, JSON.stringify(i.runs), JSON.stringify(i.prs), at])),
  ]);
  const open = list.filter((i) => i.state === "OPEN").length;
  return (
    `${list.length} eval issues (${open} open), from ${recent.length} runs searched` +
    (gone.length ? `; ${gone.length} no longer on GitHub (#${gone.join(", #")}), removed` : "") +
    (dropped.length > gone.length ? `; ${dropped.length - gone.length} no longer cite an eval run or carry the ${EVAL_FINDING_LABEL} label, removed` : "")
  );
}
