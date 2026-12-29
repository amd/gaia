// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from "vitest";

import worker from "../src/index";
import { makeEnv, publishRequest, sampleManifest } from "./fake-r2";

function get(path: string) {
  return new Request(`https://hub.amd-gaia.ai${path}`, { method: "GET" });
}

async function seed(env: ReturnType<typeof makeEnv>) {
  await worker.fetch(
    publishRequest({
      token: "tok_amd",
      manifestYaml: sampleManifest({ id: "chat", version: "0.1.0" }),
      artifact: "chat-wheel",
      filename: "gaia_agent_chat-0.1.0-py3-none-any.whl",
    }),
    env as never
  );
}

describe("GET routes", () => {
  it("serves /health without auth", async () => {
    const env = makeEnv();
    const res = await worker.fetch(get("/health"), env as never);
    expect(res.status).toBe(200);
    expect(((await res.json()) as any).status).toBe("ok");
  });

  it("reports the deployed build on /health so a stale Worker is detectable", async () => {
    // The release workflow greps this for the commit it just deployed. A fixed
    // "ok" would let a months-old Worker pass the post-deploy check, which is
    // how an outdated manifest validator broke every publish unnoticed.
    const env = { ...makeEnv(), WORKER_BUILD: "abc123" };
    const res = await worker.fetch(get("/health"), env as never);
    expect(((await res.json()) as any).build).toBe("abc123");
  });

  it("says 'unknown' rather than omitting the build when it is unset", async () => {
    const env = makeEnv();
    const res = await worker.fetch(get("/health"), env as never);
    expect(((await res.json()) as any).build).toBe("unknown");
  });

  it("serves /index.json after a publish", async () => {
    const env = makeEnv();
    await seed(env);
    const res = await worker.fetch(get("/index.json"), env as never);
    expect(res.status).toBe(200);
    const body = (await res.json()) as any;
    expect(body.agents[0].id).toBe("chat");
  });

  it("serves the per-agent manifest.json", async () => {
    const env = makeEnv();
    await seed(env);
    const res = await worker.fetch(get("/agents/chat/manifest.json"), env as never);
    expect(res.status).toBe(200);
    const body = (await res.json()) as any;
    expect(body.id).toBe("chat");
    expect(body.versions["0.1.0"].artifact.sha256).toMatch(/^[0-9a-f]{64}$/);
  });

  it("serves the artifact bytes", async () => {
    const env = makeEnv();
    await seed(env);
    const res = await worker.fetch(
      get("/agents/chat/0.1.0/gaia_agent_chat-0.1.0-py3-none-any.whl"),
      env as never
    );
    expect(res.status).toBe(200);
    expect(await res.text()).toBe("chat-wheel");
  });

  it("404s an unknown object", async () => {
    const env = makeEnv();
    const res = await worker.fetch(get("/agents/nope/manifest.json"), env as never);
    expect(res.status).toBe(404);
  });

  it("does not let path traversal escape the agents/ prefix", async () => {
    const env = makeEnv();
    // URL normalization collapses ../ so the request can never resolve to an
    // object outside agents/ — it falls through to a 404 rather than serving
    // an arbitrary key.
    const res = await worker.fetch(get("/agents/%2e%2e/secrets"), env as never);
    expect(res.status).toBe(404);
  });

  it("400s malformed percent-encoding under /agents/", async () => {
    const env = makeEnv();
    const res = await worker.fetch(get("/agents/100%zz"), env as never);
    expect(res.status).toBe(400);
    const body = (await res.json()) as { error: { code: string } };
    expect(body.error.code).toBe("invalid_path");
  });

  it("405s a GET to /publish", async () => {
    const env = makeEnv();
    const res = await worker.fetch(get("/publish"), env as never);
    expect(res.status).toBe(405);
  });
});

// Minimal YAML front matter matching a hub agent's scorecard shape.
const SAMPLE_SCORECARD = [
  "---",
  "schema_version: 1",
  "agent:",
  "  name: Test Agent",
  "  version: 0.1.0",
  "aggregate:",
  "  name: weighted_accuracy",
  "  value: 87.5",
  "generated_at: '2026-06-26T00:00:00Z'",
  "---",
  "# Test Agent — Eval Scorecard v0.1.0",
  "",
  "**Aggregate score: 87.5** (out of 100)",
].join("\n");

describe("eval scorecard in catalog", () => {
  it("exposes eval_score and eval_scorecard_url when a scorecard is published", async () => {
    const env = makeEnv();
    await worker.fetch(
      publishRequest({
        token: "tok_amd",
        manifestYaml: sampleManifest({ id: "chat", version: "0.1.0" }),
        artifact: "chat-wheel",
        filename: "gaia_agent_chat-0.1.0-py3-none-any.whl",
        evalScorecard: SAMPLE_SCORECARD,
      }),
      env as never
    );

    const res = await worker.fetch(get("/index.json"), env as never);
    expect(res.status).toBe(200);
    const body = (await res.json()) as any;
    const entry = body.agents[0];
    expect(entry.eval_score).toBe(87.5);
    expect(entry.eval_score_version).toBe("0.1.0");
    expect(entry.eval_scorecard_url).toMatch(/\/agents\/chat\/0\.1\.0\/SCORECARD\.md$/);
    // The render-ready `scorecard` field carries the body with the YAML front
    // matter stripped, so the hub tab shows prose, not raw `schema_version:` etc.
    expect(entry.scorecard).toContain("# Test Agent — Eval Scorecard v0.1.0");
    expect(entry.scorecard).toContain("**Aggregate score: 87.5**");
    expect(entry.scorecard).not.toContain("schema_version:");
    expect(entry.scorecard.startsWith("---")).toBe(false);
  });

  it("strips front matter and parses the score from a CRLF scorecard", async () => {
    const env = makeEnv();
    await worker.fetch(
      publishRequest({
        token: "tok_amd",
        manifestYaml: sampleManifest({ id: "chat", version: "0.1.0" }),
        artifact: "chat-wheel",
        filename: "gaia_agent_chat-0.1.0-py3-none-any.whl",
        // A Windows-authored scorecard: CRLF line endings must not defeat the
        // front-matter strip or the score parse.
        evalScorecard: SAMPLE_SCORECARD.replace(/\n/g, "\r\n"),
      }),
      env as never
    );

    const res = await worker.fetch(get("/index.json"), env as never);
    const entry = ((await res.json()) as any).agents[0];
    expect(entry.eval_score).toBe(87.5);
    expect(entry.scorecard).not.toContain("schema_version:");
    expect(entry.scorecard.startsWith("---")).toBe(false);
    expect(entry.scorecard).toContain("# Test Agent — Eval Scorecard v0.1.0");
  });

  it.each([150, -1])("rejects a scorecard whose aggregate score is %s", async (value) => {
    const env = makeEnv();
    const res = await worker.fetch(
      publishRequest({
        token: "tok_amd",
        manifestYaml: sampleManifest({ id: "chat", version: "0.1.0" }),
        artifact: "chat-wheel",
        filename: "gaia_agent_chat-0.1.0-py3-none-any.whl",
        evalScorecard: SAMPLE_SCORECARD.replace("value: 87.5", `value: ${value}`),
      }),
      env as never
    );
    expect(res.status).toBe(400);
    const body = (await res.json()) as any;
    expect(body.error.code).toBe("invalid_eval_score");
    expect(body.error.message).toContain(`aggregate.value is ${value}`);
    // Nothing was written, so the catalog stays valid against its schema.
    const index = (await (await worker.fetch(get("/index.json"), env as never)).json()) as any;
    expect(index.agents ?? []).toEqual([]);
  });

  it.each([0, 100])("accepts the boundary score %s", async (value) => {
    const env = makeEnv();
    const res = await worker.fetch(
      publishRequest({
        token: "tok_amd",
        manifestYaml: sampleManifest({ id: "chat", version: "0.1.0" }),
        artifact: "chat-wheel",
        filename: "gaia_agent_chat-0.1.0-py3-none-any.whl",
        evalScorecard: SAMPLE_SCORECARD.replace("value: 87.5", `value: ${value}`),
      }),
      env as never
    );
    expect(res.status).toBe(201);
    const index = (await (await worker.fetch(get("/index.json"), env as never)).json()) as any;
    expect(index.agents[0].eval_score).toBe(value);
  });

  it("omits eval_score and eval_scorecard_url when no scorecard is published", async () => {
    const env = makeEnv();
    await worker.fetch(
      publishRequest({
        token: "tok_amd",
        manifestYaml: sampleManifest({ id: "chat", version: "0.1.0" }),
        artifact: "chat-wheel",
        filename: "gaia_agent_chat-0.1.0-py3-none-any.whl",
        // no evalScorecard
      }),
      env as never
    );

    const res = await worker.fetch(get("/index.json"), env as never);
    expect(res.status).toBe(200);
    const body = (await res.json()) as any;
    const entry = body.agents[0];
    expect(entry.eval_score).toBeUndefined();
    expect(entry.eval_score_version).toBeUndefined();
    expect(entry.eval_scorecard_url).toBeUndefined();
    // No scorecard published → the render-ready field defaults to "".
    expect(entry.scorecard).toBe("");
  });

  it("surfaces the scorecard's own version even when it lags the published package version (#2965)", async () => {
    // Mirrors a real drift: package.json/pyproject at 0.2.0,
    // SCORECARD.md still front-matter-stamped 0.1.0 because no fresh eval ran
    // for the new release. eval_score_version must report the MEASURED
    // version, not the package's latest_version, so a UI caption can't imply
    // the score covers a release it was never run against.
    const env = makeEnv();
    await worker.fetch(
      publishRequest({
        token: "tok_amd",
        manifestYaml: sampleManifest({ id: "chat", version: "0.2.0" }),
        artifact: "chat-wheel",
        filename: "gaia_agent_chat-0.2.0-py3-none-any.whl",
        evalScorecard: SAMPLE_SCORECARD, // still stamped agent.version: 0.1.0
      }),
      env as never
    );

    const res = await worker.fetch(get("/index.json"), env as never);
    const entry = ((await res.json()) as any).agents[0];
    expect(entry.latest_version).toBe("0.2.0");
    expect(entry.eval_score_version).toBe("0.1.0");
  });

  it("prefers inherited_from over agent.version for a carry-forward scorecard (#2965)", async () => {
    // A patch release that reuses a prior eval's numbers (release_scorecard.py's
    // carry_forward()) stamps agent.version with the RELEASE version and keeps
    // the version the eval actually measured in inherited_from. Reading only
    // agent.version would caption a carried-forward score as freshly measured.
    const carryForwardScorecard = [
      "---",
      "schema_version: 1",
      "agent:",
      "  name: Test Agent",
      "  version: 0.2.0", // release version — NOT what was measured
      "inherited_from: 0.1.0", // version the eval actually ran at
      "aggregate:",
      "  name: weighted_accuracy",
      "  value: 87.5",
      "generated_at: '2026-06-26T00:00:00Z'",
      "---",
      "# Test Agent — Eval Scorecard v0.2.0 (carried forward from v0.1.0)",
      "",
      "**Aggregate score: 87.5** (out of 100)",
    ].join("\n");

    const env = makeEnv();
    await worker.fetch(
      publishRequest({
        token: "tok_amd",
        manifestYaml: sampleManifest({ id: "chat", version: "0.2.0" }),
        artifact: "chat-wheel",
        filename: "gaia_agent_chat-0.2.0-py3-none-any.whl",
        evalScorecard: carryForwardScorecard,
      }),
      env as never
    );

    const res = await worker.fetch(get("/index.json"), env as never);
    const entry = ((await res.json()) as any).agents[0];
    expect(entry.latest_version).toBe("0.2.0");
    expect(entry.eval_score_version).toBe("0.1.0");
  });
});
