// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The committed baseline each harness and agent model is compared against.
 * eval/ci_tiers.json maps harness -> model -> baseline folder; a folder with
 * meta.json and no scorecard_<category>.json files is "no baseline yet", and
 * every run of that harness and model reports NOT CHECKED instead of a verdict.
 * Read from the default branch at collect time, since that is what CI compares against.
 */

import { getJson, ghHeaders, insertMany, writeAtomic, type CollectEnv, type Fetcher } from "./collector";

export const TIERS_PATH = "eval/ci_tiers.json";

export interface BaselineRef {
  harness: string;
  model: string;
  dir: string;
}

export interface BaselineRow extends BaselineRef {
  scorecards: number;
  eval_model: string | null;
  source_run: string | null;
  commit_sha: string | null;
  captured_on: string | null;
}

/** Every harness -> model -> folder entry of ci_tiers.json's `harness_baselines`. */
export function parseHarnessBaselines(text: string): BaselineRef[] {
  let tiers: unknown;
  try {
    tiers = JSON.parse(text);
  } catch (e) {
    throw new Error(`${TIERS_PATH} is not valid JSON: ${(e as Error).message}`, { cause: e });
  }
  const hb = (tiers as { harness_baselines?: unknown })?.harness_baselines;
  if (!hb || typeof hb !== "object" || Array.isArray(hb)) {
    throw new Error(`${TIERS_PATH} has no harness_baselines object; the Evals page reads baselines from it.`);
  }
  const out: BaselineRef[] = [];
  for (const [harness, models] of Object.entries(hb)) {
    if (!models || typeof models !== "object" || Array.isArray(models)) {
      throw new Error(`${TIERS_PATH}: harness_baselines.${harness} must map model ids to baseline folders.`);
    }
    for (const [model, dir] of Object.entries(models)) {
      if (typeof dir !== "string" || !dir.trim()) throw new Error(`${TIERS_PATH}: harness_baselines.${harness}.${model} must be a folder path.`);
      out.push({ harness, model, dir: dir.replace(/\/+$/, "") });
    }
  }
  if (!out.length) throw new Error(`${TIERS_PATH}: harness_baselines is empty.`);
  return out;
}

const str = (v: unknown): string | null => (typeof v === "string" && v.trim() ? v.trim() : null);

/** One folder's listing and meta.json, as the baseline the page shows. */
export function baselineRow(ref: BaselineRef, files: string[], meta: Record<string, unknown>): BaselineRow {
  return {
    ...ref,
    scorecards: files.filter((n) => /^scorecard_.+\.json$/.test(n)).length,
    eval_model: str(meta.eval_model),
    source_run: str(meta.source_run),
    commit_sha: str(meta.commit),
    captured_on: str(meta.date),
  };
}

export async function collectEvalBaselines(env: CollectEnv, f: Fetcher): Promise<string> {
  const contents = (path: string) => `https://api.github.com/repos/${env.GITHUB_REPO}/contents/${path}`;
  const raw = { headers: { ...(ghHeaders(env) as Record<string, string>), Accept: "application/vnd.github.raw+json" } };
  const tiersRes = await f(contents(TIERS_PATH), raw);
  if (!tiersRes.ok) throw new Error(`Reading ${TIERS_PATH} returned HTTP ${tiersRes.status}; it maps each harness and model to its baseline.`);
  const refs = parseHarnessBaselines(await tiersRes.text());
  const rows: BaselineRow[] = [];
  for (const ref of refs) {
    const listing = await getJson<{ name: string; type: string }[]>(f, contents(ref.dir), { headers: ghHeaders(env) }).catch((e: Error) => {
      throw new Error(`Baseline folder ${ref.dir} (${ref.harness}, ${ref.model}) could not be listed: ${e.message}`, { cause: e });
    });
    if (!Array.isArray(listing)) throw new Error(`${ref.dir} is not a folder, but ${TIERS_PATH} names it as the ${ref.harness} baseline for ${ref.model}.`);
    const files = listing.filter((x) => x.type === "file").map((x) => x.name);
    if (!files.includes("meta.json")) {
      throw new Error(`${ref.dir} has no meta.json. Every baseline folder declares the model it measures, even before it has scorecards (see its README).`);
    }
    const metaRes = await f(contents(`${ref.dir}/meta.json`), raw);
    if (!metaRes.ok) throw new Error(`Reading ${ref.dir}/meta.json returned HTTP ${metaRes.status}.`);
    let meta: Record<string, unknown>;
    try {
      meta = JSON.parse(await metaRes.text()) as Record<string, unknown>;
    } catch (e) {
      throw new Error(`${ref.dir}/meta.json is not valid JSON: ${(e as Error).message}`, { cause: e });
    }
    rows.push(baselineRow(ref, files, meta));
  }
  const at = new Date().toISOString();
  await writeAtomic(env.DB, [
    env.DB.prepare("DELETE FROM eval_baselines"),
    ...insertMany(env.DB, "eval_baselines", ["harness", "model", "dir", "scorecards", "eval_model", "source_run", "commit_sha", "captured_on", "checked_at"],
      rows.map((r) => [r.harness, r.model, r.dir, r.scorecards, r.eval_model, r.source_run, r.commit_sha, r.captured_on, at])),
  ]);
  const empty = rows.filter((r) => r.scorecards === 0);
  return `${rows.length} baselines` + (empty.length ? `; no scorecards yet for ${empty.map((r) => `${r.harness} ${r.model}`).join(", ")}` : "");
}
