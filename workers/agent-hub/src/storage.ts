// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * R2 key layout and small read/write helpers.
 *
 * Bucket layout (documented in README.md):
 *   index.json                              top-level lightweight catalog
 *   agents/<id>/manifest.json               per-agent aggregate manifest
 *   agents/<id>/<version>/gaia-agent.yaml   raw uploaded manifest, per version
 *   agents/<id>/<version>/README.md         README markdown, per version (optional)
 *   agents/<id>/<version>/CHANGELOG.md      changelog markdown, per version (optional)
 *   agents/<id>/<version>/SPEC.md           spec/reference markdown, per version (optional)
 *   agents/<id>/<version>/SKILL.md          AI-integration playbook markdown (optional)
 *   agents/<id>/<version>/EVALUATION.md     evaluation guide markdown, per version (optional)
 *   agents/<id>/<version>/CAPABILITY_MATRIX.md  capability matrix markdown, per version (optional)
 *   agents/<id>/<version>/<filename>        the artifact (wheel or binary)
 *
 * `agents/tui/` and `agents/terminal-hub/` are one package under two ids (see
 * {@link ID_ALIASES}); a read under either falls back to the other.
 *
 * Skills (#2467) get their own top-level prefix rather than sharing agents/ —
 * they are a separate lane with a separate publish contract, and a shared prefix
 * would make `listAgentIds` return them as agents:
 *   skills/<name>/manifest.json             per-skill aggregate manifest
 *   skills/<name>/<version>/SKILL.md        raw uploaded SKILL.md, per version
 *   skills/<name>/<version>/CHANGELOG.md    changelog markdown, per version (optional)
 *   skills/<name>/<version>/audit.json      security-audit report (#2468), when supplied
 *   skills/<name>/<version>/<filename>      the skill bundle artifact
 */

import { HttpError } from "./http";
import type { AgentManifest, CatalogIndex, SkillManifest } from "./types";

export const INDEX_KEY = "index.json";
export const AGENTS_PREFIX = "agents/";
export const SKILLS_PREFIX = "skills/";

/**
 * Legacy agent id -> the neutral id replacing it. For one release cycle each id
 * of a pair resolves the other's objects, and their manifests read as one.
 */
export const ID_ALIASES: ReadonlyMap<string, string> = new Map([["terminal-hub", "tui"]]);

/** The other id of `id`'s alias pair, or undefined when it has none. */
export function aliasOf(id: string): string | undefined {
  return ID_ALIASES.get(id) ?? [...ID_ALIASES].find(([, canonical]) => canonical === id)?.[0];
}

export function agentManifestKey(id: string): string {
  return `${AGENTS_PREFIX}${id}/manifest.json`;
}

export function versionDir(id: string, version: string): string {
  return `${AGENTS_PREFIX}${id}/${version}/`;
}

export function artifactKey(id: string, version: string, filename: string): string {
  return `${versionDir(id, version)}${filename}`;
}

export function rawManifestKey(id: string, version: string): string {
  return `${versionDir(id, version)}gaia-agent.yaml`;
}

export function readmeKey(id: string, version: string): string {
  return `${versionDir(id, version)}README.md`;
}

export function changelogKey(id: string, version: string): string {
  return `${versionDir(id, version)}CHANGELOG.md`;
}

export function specKey(id: string, version: string): string {
  return `${versionDir(id, version)}SPEC.md`;
}

export function skillKey(id: string, version: string): string {
  return `${versionDir(id, version)}SKILL.md`;
}

export function evaluationKey(id: string, version: string): string {
  return `${versionDir(id, version)}EVALUATION.md`;
}

export function capabilityMatrixKey(id: string, version: string): string {
  return `${versionDir(id, version)}CAPABILITY_MATRIX.md`;
}

export function evalScorecardKey(id: string, version: string): string {
  return `${versionDir(id, version)}SCORECARD.md`;
}

export function packageFilesKey(id: string, version: string): string {
  return `${versionDir(id, version)}package-files.json`;
}

/**
 * Filenames the agent lane writes as per-version docs beside the artifact. An
 * artifact with one of these names would be overwritten by the doc, so the
 * publish lane rejects them. Derived from the key builders so the two can't drift.
 */
export const AGENT_RESERVED_FILENAMES: ReadonlySet<string> = new Set(
  [
    rawManifestKey,
    readmeKey,
    changelogKey,
    specKey,
    skillKey,
    evaluationKey,
    capabilityMatrixKey,
    evalScorecardKey,
    packageFilesKey,
  ].map((key) => key("_", "_").slice(versionDir("_", "_").length))
);

/**
 * Read the README markdown for one published version. Returns "" when no
 * README was published for that version — the catalog's documented default,
 * not an error (the `readme` form part is optional on POST /publish).
 */
export async function readReadme(
  bucket: R2Bucket,
  id: string,
  version: string
): Promise<string> {
  const obj = await bucket.get(readmeKey(id, version));
  if (!obj) return "";
  return obj.text();
}

/**
 * Read the CHANGELOG markdown for one published version. Returns "" when no
 * changelog was published for that version — the catalog's documented default,
 * not an error (the `changelog` form part is optional on POST /publish).
 */
export async function readChangelog(
  bucket: R2Bucket,
  id: string,
  version: string
): Promise<string> {
  const obj = await bucket.get(changelogKey(id, version));
  if (!obj) return "";
  return obj.text();
}

/**
 * Read the SPEC.md (technical reference) markdown for one version. Returns "" when
 * none was published — the `spec` form part on POST /publish is optional.
 */
export async function readSpec(
  bucket: R2Bucket,
  id: string,
  version: string
): Promise<string> {
  const obj = await bucket.get(specKey(id, version));
  if (!obj) return "";
  return obj.text();
}

/**
 * Read the SKILL.md (AI-integration playbook) markdown for one version. Returns ""
 * when none was published — the `skill` form part on POST /publish is optional.
 */
export async function readSkill(
  bucket: R2Bucket,
  id: string,
  version: string
): Promise<string> {
  const obj = await bucket.get(skillKey(id, version));
  if (!obj) return "";
  return obj.text();
}

/**
 * Read the EVALUATION.md (evaluation guide) markdown for one version. Returns ""
 * when none was published — the `evaluation` form part on POST /publish is optional.
 */
export async function readEvaluation(
  bucket: R2Bucket,
  id: string,
  version: string
): Promise<string> {
  const obj = await bucket.get(evaluationKey(id, version));
  if (!obj) return "";
  return obj.text();
}

/**
 * Read the CAPABILITY_MATRIX.md markdown for one version. Returns "" when none
 * was published — the `capability_matrix` form part on POST /publish is optional.
 */
export async function readCapabilityMatrix(
  bucket: R2Bucket,
  id: string,
  version: string
): Promise<string> {
  const obj = await bucket.get(capabilityMatrixKey(id, version));
  if (!obj) return "";
  return obj.text();
}

/**
 * Read the eval scorecard markdown for one published version. Returns null when
 * none was published — the `eval_scorecard` form part is optional, so its
 * absence is not an error.
 */
export async function readEvalScorecard(
  bucket: R2Bucket,
  id: string,
  version: string
): Promise<string | null> {
  const obj = await bucket.get(evalScorecardKey(id, version));
  if (!obj) return null;
  return obj.text();
}

/**
 * Read the whole-package file listing (`{ files: [{name, size_bytes}] }`) for one
 * version, or null when none was published — the `package_files` form part on
 * POST /publish is optional, so its absence is the documented "no package zip"
 * default, not an error.
 */
export async function readPackageFiles(
  bucket: R2Bucket,
  id: string,
  version: string
): Promise<{ files: { name: string; size_bytes: number }[] } | null> {
  const obj = await bucket.get(packageFilesKey(id, version));
  if (!obj) return null;
  return (await obj.json()) as { files: { name: string; size_bytes: number }[] };
}

/** Read and parse the per-agent manifest, or null if the agent doesn't exist. */
export async function readAgentManifest(
  bucket: R2Bucket,
  id: string
): Promise<AgentManifest | null> {
  const obj = await bucket.get(agentManifestKey(id));
  if (!obj) return null;
  return (await obj.json()) as AgentManifest;
}

/** How many times a catalog write re-reads and retries after losing a race. */
export const CATALOG_WRITE_ATTEMPTS = 5;

/**
 * Write `key` only if it still holds the object `basis` was read from (or is
 * still absent when `basis` is null). Returns false when another writer got
 * there first, so the caller can re-read and recompute.
 */
async function putIfUnchanged(
  bucket: R2Bucket,
  key: string,
  basis: { etag: string } | null,
  body: string
): Promise<boolean> {
  const written = await bucket.put(key, body, {
    httpMetadata: { contentType: "application/json; charset=utf-8" },
    onlyIf: basis ? { etagMatches: basis.etag } : { etagDoesNotMatch: "*" },
  });
  return written !== null;
}

function catalogConflict(key: string): HttpError {
  return new HttpError(
    503,
    "catalog_conflict",
    `${key} kept changing under concurrent writes, so it was not updated after ` +
      `${CATALOG_WRITE_ATTEMPTS} attempts. Retry the request; a retry is safe and ` +
      `picks up where this one stopped.`
  );
}

/**
 * Read-modify-write a JSON catalog object with an etag precondition, re-reading
 * and re-applying `update` when a concurrent writer wins. `update` may throw to
 * abort (e.g. when the re-read shows the change already landed).
 */
async function updateJsonObject<T>(
  bucket: R2Bucket,
  key: string,
  update: (current: T | null) => T
): Promise<T> {
  for (let attempt = 0; attempt < CATALOG_WRITE_ATTEMPTS; attempt++) {
    const obj = await bucket.get(key);
    const next = update(obj ? ((await obj.json()) as T) : null);
    if (await putIfUnchanged(bucket, key, obj, JSON.stringify(next, null, 2))) return next;
  }
  throw catalogConflict(key);
}

/** Apply `update` to the per-agent manifest at `id` without losing a concurrent write. */
export function updateAgentManifest(
  bucket: R2Bucket,
  id: string,
  update: (current: AgentManifest | null) => AgentManifest
): Promise<AgentManifest> {
  return updateJsonObject(bucket, agentManifestKey(id), update);
}

/** Equal apart from `generated_at`, which every rebuild restamps. */
function sameIndex(a: CatalogIndex, b: CatalogIndex): boolean {
  return (
    JSON.stringify({ ...a, generated_at: "" }) === JSON.stringify({ ...b, generated_at: "" })
  );
}

/**
 * Write the top-level catalog index from `derive`, which is re-run when another
 * writer replaces index.json first. The index is fully derived from the
 * manifests, so re-deriving after a lost race picks up the other writer's change.
 * An index whose entries haven't changed is left alone.
 */
export async function writeIndex(
  bucket: R2Bucket,
  derive: () => Promise<CatalogIndex>
): Promise<CatalogIndex> {
  for (let attempt = 0; attempt < CATALOG_WRITE_ATTEMPTS; attempt++) {
    const basis = await bucket.get(INDEX_KEY);
    const current = basis ? ((await basis.json()) as CatalogIndex) : null;
    const index = await derive();
    if (current && sameIndex(current, index)) {
      return current;
    }
    if (await putIfUnchanged(bucket, INDEX_KEY, basis, JSON.stringify(index, null, 2))) {
      return index;
    }
  }
  throw catalogConflict(INDEX_KEY);
}

// ── Skills lane (#2467) ─────────────────────────────────────────────────────

export function skillManifestKey(name: string): string {
  return `${SKILLS_PREFIX}${name}/manifest.json`;
}

export function skillVersionDir(name: string, version: string): string {
  return `${SKILLS_PREFIX}${name}/${version}/`;
}

export function skillArtifactKey(name: string, version: string, filename: string): string {
  return `${skillVersionDir(name, version)}${filename}`;
}

/** The raw uploaded SKILL.md (front matter + body) for one published version. */
export function skillDocKey(name: string, version: string): string {
  return `${skillVersionDir(name, version)}SKILL.md`;
}

export function skillChangelogKey(name: string, version: string): string {
  return `${skillVersionDir(name, version)}CHANGELOG.md`;
}

/** The security-audit report (#2468) recorded against one published version. */
export function skillAuditKey(name: string, version: string): string {
  return `${skillVersionDir(name, version)}audit.json`;
}

/** The skills lane's per-version doc filenames — see AGENT_RESERVED_FILENAMES. */
export const SKILL_RESERVED_FILENAMES: ReadonlySet<string> = new Set(
  [skillDocKey, skillChangelogKey, skillAuditKey].map((key) =>
    key("_", "_").slice(skillVersionDir("_", "_").length)
  )
);

/**
 * The lease one skill-version publish holds while it writes. It lives outside
 * `skills/` so it is never served and never listed as a skill.
 */
export function skillPublishLeaseKey(name: string, version: string): string {
  return `locks/skills/${name}/${version}`;
}

/** A lease older than this belongs to a publish that died, and may be taken over. */
export const PUBLISH_LEASE_MS = 5 * 60 * 1000;

export interface PublishLease {
  key: string;
  etag: string;
}

function publishInProgress(what: string, since: Date): HttpError {
  const retryAt = new Date(since.getTime() + PUBLISH_LEASE_MS).toISOString();
  return new HttpError(
    409,
    "publish_in_progress",
    `Another publish of ${what} started at ${since.toISOString()} and has not ` +
      `finished. Publish one job at a time; if that job failed, retry after ${retryAt}.`
  );
}

/**
 * Claim the publish lease at `key` with a create-only write, or take over one
 * that outlived {@link PUBLISH_LEASE_MS}. Throws 409 while another publish holds it.
 */
export async function acquirePublishLease(
  bucket: R2Bucket,
  key: string,
  what: string,
  holder: string,
  now: Date
): Promise<PublishLease> {
  const body = JSON.stringify({ holder, acquired_at: now.toISOString() });
  const claim = (onlyIf: R2Conditional) =>
    bucket.put(key, body, {
      httpMetadata: { contentType: "application/json; charset=utf-8" },
      onlyIf,
    });
  let written = await claim({ etagDoesNotMatch: "*" });
  if (!written) {
    const held = await bucket.head(key);
    if (held && now.getTime() - held.uploaded.getTime() < PUBLISH_LEASE_MS) {
      throw publishInProgress(what, held.uploaded);
    }
    written = await claim(held ? { etagMatches: held.etag } : { etagDoesNotMatch: "*" });
    if (!written) throw publishInProgress(what, now);
  }
  return { key, etag: written.etag };
}

/** Throw 409 unless `lease` is still the one stored, i.e. nobody took it over. */
export async function assertLeaseHeld(
  bucket: R2Bucket,
  lease: PublishLease,
  what: string
): Promise<void> {
  const held = await bucket.head(lease.key);
  if (held?.etag !== lease.etag) {
    throw new HttpError(
      409,
      "concurrent_publish_conflict",
      `This publish of ${what} stalled past its lease and another publish took ` +
        `over, so it was not recorded. Check the published version before retrying.`
    );
  }
}

/** Drop `lease` if it is still ours; a lease another publish took over is left alone. */
export async function releasePublishLease(bucket: R2Bucket, lease: PublishLease): Promise<void> {
  const held = await bucket.head(lease.key);
  if (held?.etag === lease.etag) await bucket.delete(lease.key);
}

/** Read and parse the per-skill manifest, or null if the skill doesn't exist. */
export async function readSkillManifest(
  bucket: R2Bucket,
  name: string
): Promise<SkillManifest | null> {
  const obj = await bucket.get(skillManifestKey(name));
  if (!obj) return null;
  return (await obj.json()) as SkillManifest;
}

/** Apply `update` to the per-skill manifest at `name` without losing a concurrent write. */
export function updateSkillManifest(
  bucket: R2Bucket,
  name: string,
  update: (current: SkillManifest | null) => SkillManifest
): Promise<SkillManifest> {
  return updateJsonObject(bucket, skillManifestKey(name), update);
}

/**
 * Read the SKILL.md markdown body for one published version. Returns "" when
 * none is stored — a catalog rebuild must not fail on a partially-written skill.
 */
export async function readSkillDoc(
  bucket: R2Bucket,
  name: string,
  version: string
): Promise<string> {
  const obj = await bucket.get(skillDocKey(name, version));
  if (!obj) return "";
  return obj.text();
}

/**
 * Read the CHANGELOG markdown for one published skill version. Returns "" when
 * none was published — the `changelog` part is optional, as in the agent lane.
 */
export async function readSkillChangelog(
  bucket: R2Bucket,
  name: string,
  version: string
): Promise<string> {
  const obj = await bucket.get(skillChangelogKey(name, version));
  if (!obj) return "";
  return obj.text();
}

/** List every skill name present under `skills/` (same paging as agents). */
export async function listSkillNames(bucket: R2Bucket): Promise<string[]> {
  const names: string[] = [];
  let cursor: string | undefined;
  do {
    const res = await bucket.list({ prefix: SKILLS_PREFIX, delimiter: "/", cursor });
    for (const prefix of res.delimitedPrefixes) {
      const name = prefix.slice(SKILLS_PREFIX.length, -1);
      if (name) names.push(name);
    }
    cursor = res.truncated ? res.cursor : undefined;
  } while (cursor);
  return names;
}

/**
 * List every agent id present under `agents/`. Uses a delimited list so only
 * the directory prefixes are returned regardless of how many versions/artifacts
 * each agent has, paging through truncated results.
 */
export async function listAgentIds(bucket: R2Bucket): Promise<string[]> {
  const ids: string[] = [];
  let cursor: string | undefined;
  do {
    const res = await bucket.list({ prefix: AGENTS_PREFIX, delimiter: "/", cursor });
    for (const prefix of res.delimitedPrefixes) {
      // prefix looks like "agents/chat/" -> extract "chat"
      const id = prefix.slice(AGENTS_PREFIX.length, -1);
      if (id) ids.push(id);
    }
    cursor = res.truncated ? res.cursor : undefined;
  } while (cursor);
  return ids;
}
