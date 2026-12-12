// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * POST /publish/skill handler — the skills marketplace lane (#2467).
 *
 * Flow: authenticate -> parse multipart -> validate SKILL.md against the
 * skill-format grammar -> **security-audit gate (#2468)** -> enforce the single
 * cross-lane id namespace -> generate server-side SHA-256 -> take the version's
 * publish lease -> enforce ownership + version immutability -> store artifact +
 * raw SKILL.md + optional CHANGELOG + audit report + per-skill manifest ->
 * rebuild index.json.
 *
 * It is a sibling of `publish.ts`, not a fork of it: auth, artifact hashing,
 * size limits, and the index rebuild are shared. Skills are published from a
 * `SKILL.md`, not a `gaia-agent.yaml`, which is why the two lanes validate
 * different manifests behind different routes.
 */

import { authenticate } from "./auth";
import { assertAuditGate, manifestDigest, parseAuditReport } from "./audit";
import { rebuildIndex, upsertSkillVersion } from "./catalog";
import { HttpError, json } from "./http";
import {
  assertArtifactFilename,
  maxBytes,
  optionalTextPart,
  requiredTextPart,
  sha256Hex,
} from "./multipart";
import { parseSkillManifest } from "./skill-manifest";
import {
  acquirePublishLease,
  agentManifestKey,
  assertLeaseHeld,
  readSkillManifest,
  releasePublishLease,
  skillArtifactKey,
  skillAuditKey,
  skillChangelogKey,
  skillDocKey,
  skillPublishLeaseKey,
  SKILL_RESERVED_FILENAMES,
  updateSkillManifest,
} from "./storage";
import type { ArtifactInfo, Env, SkillManifest, VersionEntry } from "./types";

export async function handleSkillPublish(
  request: Request,
  env: Env,
  now: Date = new Date()
): Promise<Response> {
  const publisher = authenticate(request, env);

  const contentType = request.headers.get("content-type") ?? "";
  if (!contentType.toLowerCase().includes("multipart/form-data")) {
    throw new HttpError(
      415,
      "unsupported_media_type",
      "POST /publish/skill expects multipart/form-data with 'skill' (the SKILL.md " +
        "text), 'artifact' (the packaged skill directory), and optionally " +
        "'changelog' and 'audit' (the security-audit report JSON) parts."
    );
  }

  let form: FormData;
  try {
    form = await request.formData();
  } catch (e) {
    throw new HttpError(
      400,
      "invalid_request",
      `Could not parse multipart body: ${(e as Error).message}.`
    );
  }

  const skillMarkdown = await requiredTextPart(
    form,
    "skill",
    "the full SKILL.md: YAML front matter plus the instruction body"
  );
  const changelogText = await optionalTextPart(form, "changelog", "CHANGELOG.md");
  const auditText = await optionalTextPart(form, "audit", "security-audit report JSON");

  const artifactPart = form.get("artifact");
  if (artifactPart == null || typeof artifactPart === "string") {
    throw new HttpError(
      400,
      "invalid_request",
      "Missing 'artifact' file part (the packaged skill directory, e.g. " +
        "'web-research-0.1.0.zip')."
    );
  }
  const artifactFile = artifactPart as File;

  const { manifest } = parseSkillManifest(skillMarkdown);

  // ── Security-audit gate (#2468) ────────────────────────────────────────────
  // Runs BEFORE anything is written, so a BLOCKed or REVIEW-held skill leaves no
  // trace in R2. `assertAuditGate` refuses a tier that requires a cleared audit
  // and arrives without one — there is no permissive default. See `audit.ts`.
  // The binding argument is what lets the gate CHECK the report instead of
  // trusting it: the report must name this skill, this version, and the bytes of
  // the SKILL.md actually uploaded (#2468).
  const auditRecord = assertAuditGate(
    parseAuditReport(auditText),
    manifest.security_tier,
    {
      skill: manifest.name,
      version: manifest.version,
      manifestDigest: await manifestDigest(skillMarkdown),
    }
  );

  const filename = artifactFile.name;
  assertArtifactFilename(filename, SKILL_RESERVED_FILENAMES, "web-research-0.1.0.zip");

  // One id namespace across every catalog lane: hub URLs, install commands, and
  // the catalog are keyed by id, so a skill may not shadow an agent package.
  if (await env.BUCKET.head(agentManifestKey(manifest.name))) {
    throw new HttpError(
      409,
      "id_conflict",
      `'${manifest.name}' is already published as an agent package. Skill names ` +
        `share one namespace with agent ids — rename the skill.`
    );
  }

  // A skill's provenance is its publisher identity (SKILL.md has no `author`
  // field), so ownership compares against the token's publisher.
  // A skill version is one bundle plus the SKILL.md and audit that vouch for it;
  // a second post under the same version would restamp its tier and verdict.
  const assertCanPublish = (current: SkillManifest | null): void => {
    if (current && current.author !== publisher.publisher) {
      throw new HttpError(
        403,
        "forbidden_scope",
        `Skill '${manifest.name}' is owned by publisher '${current.author}'. A publish ` +
          `from '${publisher.publisher}' cannot update it.`
      );
    }
    if (current?.versions[manifest.version]) {
      throw new HttpError(
        409,
        "version_exists",
        `Skill '${manifest.name}@${manifest.version}' is already published and is ` +
          `immutable. Bump the skill's version to publish a change.`
      );
    }
  };
  const bytes = new Uint8Array(await artifactFile.arrayBuffer());
  const limit = maxBytes(env);
  if (bytes.byteLength === 0) {
    throw new HttpError(400, "invalid_artifact", "Artifact is empty (0 bytes).");
  }
  if (bytes.byteLength > limit) {
    throw new HttpError(
      413,
      "artifact_too_large",
      `Artifact is ${bytes.byteLength} bytes, over the ${limit}-byte limit.`
    );
  }

  const key = skillArtifactKey(manifest.name, manifest.version, filename);
  const sha256 = await sha256Hex(bytes);
  const artifact: ArtifactInfo = {
    filename,
    path: key,
    size_bytes: bytes.byteLength,
    sha256,
    content_type: artifactFile.type || "application/octet-stream",
  };

  // The version's files sit at fixed keys the installer reads, so two racing
  // publishes would write the same objects. One lease per version serialises
  // them: a loser is refused before it writes, not after the catalog commits.
  const what = `skill '${manifest.name}@${manifest.version}'`;
  const lease = await acquirePublishLease(
    env.BUCKET,
    skillPublishLeaseKey(manifest.name, manifest.version),
    what,
    publisher.publisher,
    now
  );
  let updated: SkillManifest;
  try {
    // Read under the lease, so a publish that committed and released just
    // before is seen here rather than overwritten.
    const existing = await readSkillManifest(env.BUCKET, manifest.name);
    if (existing?.versions[manifest.version] && existing.author === publisher.publisher) {
      // A retry whose first attempt committed the manifest but failed writing the
      // index lands here; re-derive the index so the 409 doesn't leave it stale.
      await rebuildIndex(env.BUCKET, now, new URL(request.url).origin);
    }
    assertCanPublish(existing);

    // An object the skill manifest doesn't list is the orphan of a failed
    // publish, which this retry overwrites (#3538). Each write is conditional on
    // the object seen now, so a stalled publish whose lease was taken over can't
    // replace the files the new holder wrote.
    const writes: Array<{
      key: string;
      body: Uint8Array | string;
      contentType: string;
      sha256?: string;
    }> = [
      { key, body: bytes, contentType: artifact.content_type, sha256 },
      {
        key: skillDocKey(manifest.name, manifest.version),
        body: skillMarkdown,
        contentType: "text/markdown; charset=utf-8",
      },
    ];
    if (changelogText != null) {
      writes.push({
        key: skillChangelogKey(manifest.name, manifest.version),
        body: changelogText,
        contentType: "text/markdown; charset=utf-8",
      });
    }
    if (auditText != null) {
      writes.push({
        key: skillAuditKey(manifest.name, manifest.version),
        body: auditText,
        contentType: "application/json; charset=utf-8",
      });
    }
    const seen = await Promise.all(writes.map((w) => env.BUCKET.head(w.key)));
    for (const [i, w] of writes.entries()) {
      const prior = seen[i];
      const written = await env.BUCKET.put(w.key, w.body, {
        httpMetadata: { contentType: w.contentType },
        ...(w.sha256 ? { sha256: w.sha256 } : {}),
        onlyIf: prior ? { etagMatches: prior.etag } : { etagDoesNotMatch: "*" },
      });
      if (!written) {
        throw new HttpError(
          409,
          "concurrent_publish_conflict",
          `Another publish of ${what} wrote ${w.key} while this one was writing, so ` +
            `this one stopped and recorded nothing. Check the published version ` +
            `before retrying.`
        );
      }
    }

    // A skill has no deprecation field in the format yet, so every version entry
    // is published un-deprecated.
    const versionEntry: VersionEntry = {
      version: manifest.version,
      published_at: now.toISOString(),
      publisher: publisher.publisher,
      deprecated: false,
      artifact,
      artifacts: [artifact],
    };
    await assertLeaseHeld(env.BUCKET, lease, what);
    // The manifest write is the commit point; re-checked against the re-read
    // manifest so a concurrent publish is merged, not overwritten.
    updated = await updateSkillManifest(env.BUCKET, manifest.name, (current) => {
      assertCanPublish(current);
      return upsertSkillVersion(current, manifest, publisher.publisher, auditRecord, versionEntry);
    });
  } finally {
    await releasePublishLease(env.BUCKET, lease);
  }

  const baseUrl = new URL(request.url).origin;
  const index = await rebuildIndex(env.BUCKET, now, baseUrl);

  return json(
    {
      published: {
        name: manifest.name,
        version: manifest.version,
        security_tier: manifest.security_tier,
        audit: auditRecord,
        artifact,
        latest_version: updated.latest_version,
      },
      catalog_entries: index.agents.length,
    },
    201
  );
}
