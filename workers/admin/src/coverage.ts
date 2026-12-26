// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Line coverage per area from CI. Each test workflow uploads a
 * `coverage-areas-<lang>` artifact on main pushes and the nightly
 * (util/coverage_areas.py): a list of {lang, area, lines, covered}. Every
 * night the main-branch artifacts not yet stored are read, one run per day
 * per language, and the floor in tests/coverage-baseline.json is refreshed
 * so the page can show each area against it.
 */

import { githubDownload, githubPages, ghHeaders, insertMany, refusal, writeAtomic, type CollectEnv, type Fetcher } from "./collector";
import { listZip, readText } from "./zip";

export const COVERAGE_LANGS = ["python", "go", "jest", "vitest"] as const;
export const BASELINE_PATH = "tests/coverage-baseline.json";

export interface AreaRow {
  lang: string;
  area: string;
  lines: number;
  covered: number;
}

interface GhArtifact {
  id: number;
  name: string;
  expired: boolean;
  created_at: string;
  workflow_run?: { id: number; head_branch: string | null; head_sha: string };
}

/** Downloads per invocation; the rest wait a night (artifacts last 90 days). */
const MAX_DOWNLOADS = 40;
const MAX_ARTIFACT_BYTES = 1024 * 1024;

/** Validate one areas file; anything malformed is an error, never a partial row. */
export function parseAreas(text: string, lang: string): AreaRow[] {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch (e) {
    throw new Error(`coverage-areas-${lang}.json is not JSON: ${(e as Error).message}`, { cause: e });
  }
  if (!Array.isArray(data) || data.length === 0) throw new Error(`coverage-areas-${lang}.json holds no areas.`);
  return data.map((e: Record<string, unknown>) => {
    const ok =
      e && e.lang === lang && typeof e.area === "string" && e.area &&
      Number.isInteger(e.lines) && Number.isInteger(e.covered) && (e.lines as number) > 0 &&
      (e.covered as number) >= 0 && (e.covered as number) <= (e.lines as number);
    if (!ok) throw new Error(`coverage-areas-${lang}.json has a malformed entry: ${JSON.stringify(e).slice(0, 200)}`);
    return { lang, area: e.area as string, lines: e.lines as number, covered: e.covered as number };
  });
}

/** Rows of tests/coverage-baseline.json: {langs: {<lang>: {commit, areas: {<area>: {percent}}}}}. */
export function parseBaseline(text: string): { lang: string; area: string; percent: number; commit: string }[] {
  const data = JSON.parse(text) as { langs?: Record<string, { commit?: string; areas?: Record<string, { percent?: number }> }> };
  if (!data || typeof data.langs !== "object" || data.langs === null) throw new Error(`${BASELINE_PATH} has no "langs" object.`);
  const out = [];
  for (const [lang, entry] of Object.entries(data.langs)) {
    for (const [area, v] of Object.entries(entry.areas ?? {})) {
      if (typeof v.percent !== "number" || !Number.isFinite(v.percent)) throw new Error(`${BASELINE_PATH}: ${lang} ${area} has no percent.`);
      out.push({ lang, area, percent: v.percent, commit: entry.commit ?? "" });
    }
  }
  return out;
}

/** Main-branch artifacts for one language, newest first, one per day, skipping runs already stored. */
export async function pendingArtifacts(env: CollectEnv, f: Fetcher, lang: string, stored: Set<number>): Promise<GhArtifact[]> {
  const url = `https://api.github.com/repos/${env.GITHUB_REPO}/actions/artifacts?name=coverage-areas-${lang}&per_page=100`;
  const found: GhArtifact[] = [];
  for await (const page of githubPages<{ artifacts: GhArtifact[] }>(f, env, url, 5)) found.push(...page.artifacts);
  const days = new Set<string>();
  const out: GhArtifact[] = [];
  for (const a of found.sort((x, y) => y.created_at.localeCompare(x.created_at))) {
    if (a.expired || a.workflow_run?.head_branch !== "main") continue;
    const day = a.created_at.slice(0, 10);
    if (days.has(day)) continue;
    days.add(day);
    if (!stored.has(a.workflow_run.id)) out.push(a);
  }
  return out;
}

export async function collectCoverage(env: CollectEnv, f: Fetcher): Promise<string> {
  const stored = new Set(
    (await env.DB.prepare("SELECT DISTINCT run_id FROM coverage").all<{ run_id: number }>()).results.map((r) => r.run_id),
  );
  const failures: string[] = [];
  const missing: string[] = [];
  let runs = 0;
  let rows = 0;
  let deferred = 0;

  const baseRes = await f(`https://api.github.com/repos/${env.GITHUB_REPO}/contents/${BASELINE_PATH}?ref=main`, {
    headers: { ...(ghHeaders(env) as Record<string, string>), Accept: "application/vnd.github.raw+json" },
  });
  if (!baseRes.ok) {
    failures.push(`Reading ${BASELINE_PATH} on main returned HTTP ${baseRes.status}; the coverage ratchet needs that file.`);
  } else {
    try {
      const base = parseBaseline(await baseRes.text());
      await writeAtomic(env.DB, [
        env.DB.prepare("DELETE FROM coverage_baseline"),
        ...insertMany(env.DB, "coverage_baseline", ["lang", "area", "percent", "commit_sha"], base.map((b) => [b.lang, b.area, b.percent, b.commit])),
      ]);
    } catch (e) {
      failures.push((e as Error).message);
    }
  }

  for (const lang of COVERAGE_LANGS) {
    let todo: GhArtifact[];
    try {
      todo = await pendingArtifacts(env, f, lang, stored);
    } catch (e) {
      failures.push((e as Error).message);
      continue;
    }
    const known = (await env.DB.prepare("SELECT COUNT(*) AS n FROM coverage WHERE lang = ?").bind(lang).first<{ n: number }>())?.n ?? 0;
    if (todo.length === 0 && known === 0) missing.push(lang);
    for (const a of todo) {
      if (runs >= MAX_DOWNLOADS) {
        deferred++;
        continue;
      }
      try {
        const res = await githubDownload(env, f, `https://api.github.com/repos/${env.GITHUB_REPO}/actions/artifacts/${a.id}/zip`);
        if (!res.ok) throw new Error(`Downloading ${a.name} of run ${a.workflow_run!.id} returned HTTP ${res.status}. ${refusal(res, `https://api.github.com/repos/${env.GITHUB_REPO}/actions/artifacts/${a.id}/zip`)}`);
        const zip = new Uint8Array(await res.arrayBuffer());
        if (zip.length > MAX_ARTIFACT_BYTES) throw new Error(`${a.name} of run ${a.workflow_run!.id} is ${zip.length} bytes; an areas file is a few kB.`);
        const entry = listZip(zip).find((e) => e.name === `coverage-areas-${lang}.json`);
        if (!entry) throw new Error(`${a.name} of run ${a.workflow_run!.id} holds no coverage-areas-${lang}.json.`);
        const areas = parseAreas(await readText(zip, entry), lang);
        const day = a.created_at.slice(0, 10);
        // One transaction: a day holds one run's areas, never a mix of two.
        await writeAtomic(env.DB, [
          env.DB.prepare("DELETE FROM coverage WHERE day = ? AND lang = ?").bind(day, lang),
          ...insertMany(env.DB, "coverage", ["day", "run_id", "lang", "area", "lines", "covered"],
            areas.map((r) => [day, a.workflow_run!.id, lang, r.area, r.lines, r.covered])),
        ]);
        runs++;
        rows += areas.length;
      } catch (e) {
        failures.push((e as Error).message);
      }
    }
  }

  const summary =
    `${runs} coverage runs, ${rows} area rows` +
    (deferred ? `; ${deferred} more left for the next collection (at most ${MAX_DOWNLOADS} per run)` : "");
  if (missing.length) {
    failures.push(
      `No main-branch coverage-areas artifact for ${missing.join(", ")} yet; the test workflows upload one on every main push (see util/coverage_areas.py).`,
    );
  }
  if (failures.length) throw new Error(`${summary}; ${failures.join(" | ")}`);
  return summary;
}
