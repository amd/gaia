// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Adversarial tests for token lookup, the /reindex comparison, download
 * headers, and racing skill publishes.
 */

import { afterEach, describe, expect, it, vi } from "vitest";

import { constantTimeEqual } from "../src/auth";
import worker from "../src/index";
import { handleSkillPublish } from "../src/skill-publish";
import { PUBLISH_LEASE_MS, skillPublishLeaseKey } from "../src/storage";
import type { SkillManifest } from "../src/types";
import {
  makeEnv,
  publishRequest,
  sampleManifest,
  sampleSkill,
  sha256Of,
  skillPublishRequest,
} from "./fake-r2";

type Env = ReturnType<typeof makeEnv>;

const PROTOTYPE_NAMES = [
  "constructor",
  "__proto__",
  "toString",
  "hasOwnProperty",
  "valueOf",
  "isPrototypeOf",
];

function get(path: string) {
  return new Request(`https://hub.amd-gaia.ai${path}`, { method: "GET" });
}

async function readJson<T>(env: Env, key: string): Promise<T | null> {
  const obj = await env.bucket.get(key);
  return obj ? ((await obj.json()) as T) : null;
}

async function stored(env: Env, key: string): Promise<string | null> {
  const obj = await env.bucket.get(key);
  return obj ? obj.text() : null;
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("publish tokens — only the map's own keys authenticate", () => {
  for (const name of PROTOTYPE_NAMES) {
    it(`refuses a bearer token named '${name}' with 401, not a config 500`, async () => {
      const env = makeEnv();
      const agent = await worker.fetch(
        publishRequest({
          token: name,
          manifestYaml: sampleManifest(),
          artifact: "x",
          filename: "a-0.1.0.whl",
        }),
        env as never
      );
      expect(agent.status).toBe(401);
      expect(((await agent.json()) as any).error.code).toBe("unauthorized");

      const skill = await worker.fetch(
        skillPublishRequest({
          token: name,
          skillMarkdown: sampleSkill(),
          artifact: "x",
          filename: "web-research-0.1.0.zip",
        }),
        env as never
      );
      expect(skill.status).toBe(401);
      expect(env.bucket.keys()).toEqual([]);
    });
  }

  it("refuses a token whose map entry is not an object", async () => {
    const env = makeEnv({ tokens: { tok_str: "AMD" } });
    const res = await worker.fetch(
      publishRequest({
        token: "tok_str",
        manifestYaml: sampleManifest(),
        artifact: "x",
        filename: "a-0.1.0.whl",
      }),
      env as never
    );
    expect(res.status).toBe(401);
  });

  it("fails loudly when PUBLISH_TOKENS is an array, so an index can't act as a token", async () => {
    const env = makeEnv({ tokens: [{ publisher: "AMD", authors: ["AMD"] }] });
    const res = await worker.fetch(
      publishRequest({
        token: "0",
        manifestYaml: sampleManifest(),
        artifact: "x",
        filename: "a-0.1.0.whl",
      }),
      env as never
    );
    expect(res.status).toBe(500);
    expect(((await res.json()) as any).error.code).toBe("server_misconfigured");
  });
});

describe("constantTimeEqual", () => {
  it("matches only identical strings", async () => {
    expect(await constantTimeEqual("Bearer abc", "Bearer abc")).toBe(true);
    expect(await constantTimeEqual("Bearer abc", "Bearer abd")).toBe(false);
    expect(await constantTimeEqual("Bearer abc", "Xearer abc")).toBe(false);
    expect(await constantTimeEqual("Bearer ab", "Bearer abc")).toBe(false);
    expect(await constantTimeEqual("Bearer abcd", "Bearer abc")).toBe(false);
    expect(await constantTimeEqual("", "Bearer abc")).toBe(false);
  });
});

describe("POST /reindex — the token comparison", () => {
  function reindex(env: Env, authorization?: string) {
    const headers: Record<string, string> = {};
    if (authorization !== undefined) headers.authorization = authorization;
    return worker.fetch(
      new Request("https://hub.amd-gaia.ai/reindex", { method: "POST", headers }),
      env as never
    );
  }

  function withSecret(): Env {
    const env = makeEnv();
    (env as { REINDEX_TOKEN?: string }).REINDEX_TOKEN = "tok_reindex_secret";
    return env;
  }

  for (const wrong of [
    "Bearer tok_reindex_secreT",
    "Bearer tok_reindex_secre",
    "Bearer tok_reindex_secret_and_more",
    "Bearer x",
    "tok_reindex_secret",
  ]) {
    it(`hashes both sides before comparing, and refuses ${JSON.stringify(wrong)}`, async () => {
      const env = withSecret();
      const digest = vi.spyOn(crypto.subtle, "digest");
      const res = await reindex(env, wrong);
      expect(res.status).toBe(401);
      // The wrong value went through the fixed-length digest compare, not an
      // early-exit string comparison.
      const inputs = digest.mock.calls.map(([, data]) =>
        new TextDecoder().decode(data as Uint8Array)
      );
      expect(inputs).toContain(wrong);
      expect(inputs).toContain("Bearer tok_reindex_secret");
    });
  }

  it("accepts the right token", async () => {
    const env = withSecret();
    const res = await reindex(env, "Bearer tok_reindex_secret");
    expect(res.status).toBe(200);
  });
});

describe("download headers — the hub decides the type, not the publisher", () => {
  async function seedAgent(env: Env, contentType: string, filename: string) {
    const res = await worker.fetch(
      publishRequest({
        token: "tok_amd",
        manifestYaml: sampleManifest(),
        artifact: "<html><script>alert(1)</script></html>",
        filename,
        contentType,
        readme: "# Readme\n",
      }),
      env as never
    );
    expect(res.status).toBe(201);
  }

  it("serves an artifact uploaded as text/html as an octet-stream attachment", async () => {
    const env = makeEnv();
    await seedAgent(env, "text/html", "chat-0.1.0.html");
    const res = await worker.fetch(get("/agents/chat/0.1.0/chat-0.1.0.html"), env as never);
    expect(res.status).toBe(200);
    expect(res.headers.get("content-type")).toBe("application/octet-stream");
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    expect(res.headers.get("content-disposition")).toBe(
      'attachment; filename="chat-0.1.0.html"'
    );
    expect(res.headers.get("content-security-policy")).toContain("sandbox");
    expect(res.headers.get("etag")).toBeTruthy();
  });

  for (const type of ["image/svg+xml", "application/javascript", "text/plain"]) {
    it(`ignores a publisher-chosen ${type} on a wheel`, async () => {
      const env = makeEnv();
      await seedAgent(env, type, "chat-0.1.0-py3-none-any.whl");
      const res = await worker.fetch(
        get("/agents/chat/0.1.0/chat-0.1.0-py3-none-any.whl"),
        env as never
      );
      expect(res.headers.get("content-type")).toBe("application/octet-stream");
      expect(res.headers.get("x-content-type-options")).toBe("nosniff");
      expect(res.headers.get("content-disposition")).toMatch(/^attachment;/);
    });
  }

  it("serves JSON, markdown and YAML inline, with nosniff", async () => {
    const env = makeEnv();
    await seedAgent(env, "text/html", "chat-0.1.0.whl");
    const cases: Array<[string, string]> = [
      ["/index.json", "application/json; charset=utf-8"],
      ["/agents/chat/manifest.json", "application/json; charset=utf-8"],
      ["/agents/chat/0.1.0/README.md", "text/markdown; charset=utf-8"],
      ["/agents/chat/0.1.0/gaia-agent.yaml", "application/x-yaml; charset=utf-8"],
    ];
    for (const [path, type] of cases) {
      const res = await worker.fetch(get(path), env as never);
      expect(res.status, path).toBe(200);
      expect(res.headers.get("content-type"), path).toBe(type);
      expect(res.headers.get("x-content-type-options"), path).toBe("nosniff");
      expect(res.headers.get("content-disposition"), path).toBeNull();
    }
  });

  it("does not treat a prototype-named extension as an inline type", async () => {
    const env = makeEnv();
    await seedAgent(env, "text/html", "chat-0.1.0.constructor");
    const res = await worker.fetch(get("/agents/chat/0.1.0/chat-0.1.0.constructor"), env as never);
    expect(res.headers.get("content-type")).toBe("application/octet-stream");
  });

  it("sends nosniff on JSON API and error responses too", async () => {
    const env = makeEnv();
    for (const path of ["/health", "/agents/missing/manifest.json"]) {
      const res = await worker.fetch(get(path), env as never);
      expect(res.headers.get("x-content-type-options"), path).toBe("nosniff");
    }
  });
});

describe("skill publish — racing publishes leave a consistent catalog", () => {
  const SKILL_DIR = "skills/web-research/0.1.0/";

  function skillReq(artifact: string, body = "# Web Research\n\nSearch.\n", token = "tok_amd") {
    return skillPublishRequest({
      token,
      skillMarkdown: sampleSkill({ body }),
      artifact,
      filename: "web-research-0.1.0.zip",
      changelog: `changelog for ${artifact}`,
    });
  }

  /** The catalog's sha256 for the version must hash the stored bytes, and SKILL.md must match. */
  async function expectConsistent(env: Env, winner: string, winnerBody: string) {
    const manifest = await readJson<SkillManifest>(env, "skills/web-research/manifest.json");
    const entry = manifest!.versions["0.1.0"];
    const bytes = await env.bucket.get(`${SKILL_DIR}web-research-0.1.0.zip`);
    const actual = await sha256Of(new Uint8Array(await bytes.arrayBuffer()));
    expect(entry.artifact.sha256).toBe(actual);
    expect(actual).toBe(await sha256Of(new TextEncoder().encode(winner)));
    expect(await stored(env, `${SKILL_DIR}SKILL.md`)).toContain(winnerBody);
    expect(await stored(env, `${SKILL_DIR}CHANGELOG.md`)).toBe(`changelog for ${winner}`);
    expect(env.bucket.keys().filter((k) => k.startsWith("locks/"))).toEqual([]);
  }

  it("two simultaneous publishes of one version: one wins, the files match its hash", async () => {
    const env = makeEnv();
    const [a, b] = await Promise.all([
      worker.fetch(skillReq("bundle-A", "Body A"), env as never),
      worker.fetch(skillReq("bundle-B", "Body B"), env as never),
    ]);
    const statuses = [a.status, b.status].sort();
    expect(statuses).toEqual([201, 409]);
    const winner = a.status === 201 ? "A" : "B";
    await expectConsistent(env, `bundle-${winner}`, `Body ${winner}`);
  });

  it("a publish that starts while another is writing is refused before it writes", async () => {
    const env = makeEnv();
    let loser: Response | undefined;
    env.bucket.beforePut = async (key) => {
      if (key === `${SKILL_DIR}web-research-0.1.0.zip` && !loser) {
        loser = new Response(null);
        loser = await worker.fetch(skillReq("bundle-B", "Body B"), env as never);
      }
    };
    const winner = await worker.fetch(skillReq("bundle-A", "Body A"), env as never);
    expect(winner.status).toBe(201);
    expect(loser!.status).toBe(409);
    expect(((await loser!.json()) as any).error.code).toBe("publish_in_progress");
    await expectConsistent(env, "bundle-A", "Body A");
  });

  it("a publish arriving after the winner committed can't replace its files", async () => {
    const env = makeEnv();
    expect((await worker.fetch(skillReq("bundle-A", "Body A"), env as never)).status).toBe(201);
    const late = await worker.fetch(skillReq("bundle-B", "Body B"), env as never);
    expect(late.status).toBe(409);
    expect(((await late.json()) as any).error.code).toBe("version_exists");
    await expectConsistent(env, "bundle-A", "Body A");
  });

  it("a publish that stalls past its lease can't overwrite the publish that took over", async () => {
    const env = makeEnv();
    const later = new Date(Date.now() + PUBLISH_LEASE_MS + 60_000);
    let takeover: Response | undefined;
    env.bucket.beforePut = async (key) => {
      // The stalled publish is about to write its bundle; the next one takes
      // over its lease and finishes first.
      if (key === `${SKILL_DIR}web-research-0.1.0.zip` && !takeover) {
        takeover = new Response(null);
        takeover = await handleSkillPublish(skillReq("bundle-B", "Body B"), env as never, later);
      }
    };
    const stalled = await worker.fetch(skillReq("bundle-A", "Body A"), env as never);
    expect(takeover!.status).toBe(201);
    expect(stalled.status).toBe(409);
    expect(((await stalled.json()) as any).error.code).toBe("concurrent_publish_conflict");
    await expectConsistent(env, "bundle-B", "Body B");
  });

  it("a stalled holder that lost its lease is not recorded, even if its writes landed", async () => {
    const env = makeEnv();
    const later = new Date(Date.now() + PUBLISH_LEASE_MS + 60_000);
    let takeover: Response | undefined;
    env.bucket.beforePut = async (key) => {
      // The stalled publish finished writing but not committing; the takeover
      // overwrites its orphaned files and commits.
      if (key === "skills/web-research/manifest.json" && !takeover) {
        takeover = new Response(null);
        takeover = await handleSkillPublish(skillReq("bundle-B", "Body B"), env as never, later);
      }
    };
    const stalled = await worker.fetch(skillReq("bundle-A", "Body A"), env as never);
    expect(takeover!.status).toBe(201);
    expect(stalled.status).toBe(409);
    await expectConsistent(env, "bundle-B", "Body B");
  });

  it("a lease left by a crashed publish blocks until it expires, then is taken over", async () => {
    const env = makeEnv();
    await env.bucket.put(skillPublishLeaseKey("web-research", "0.1.0"), "{}");
    const blocked = await worker.fetch(skillReq("bundle-A", "Body A"), env as never);
    expect(blocked.status).toBe(409);
    const body = (await blocked.json()) as any;
    expect(body.error.code).toBe("publish_in_progress");
    expect(body.error.message).toMatch(/retry after/);

    const later = new Date(Date.now() + PUBLISH_LEASE_MS + 1_000);
    const res = await handleSkillPublish(skillReq("bundle-A", "Body A"), env as never, later);
    expect(res.status).toBe(201);
    await expectConsistent(env, "bundle-A", "Body A");
  });

  it("the lease is never served from the hub", async () => {
    const env = makeEnv();
    await env.bucket.put(skillPublishLeaseKey("web-research", "0.1.0"), "{}");
    const res = await worker.fetch(get("/locks/skills/web-research/0.1.0"), env as never);
    expect(res.status).toBe(404);
  });
});
