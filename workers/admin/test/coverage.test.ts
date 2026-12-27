// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from "vitest";
import { handleApi } from "../src/api";
import { collectCoverage, parseAreas, parseBaseline } from "../src/coverage";
import { memoryD1 } from "./d1";
import { makeZip } from "./makezip";

const env = (db: D1Database) => ({ DB: db, GITHUB_REPO: "amd/gaia", NPM_PACKAGE: "x", PYPI_PACKAGE: "y" });

const BASELINE = JSON.stringify({
  tolerance: 0.1,
  langs: {
    python: { commit: "a".repeat(40), run_id: 1, areas: { "src/gaia/llm": { percent: 80, lines: 10, covered: 8 } } },
    go: { commit: "b".repeat(40), run_id: 2, areas: { "tui/other": { percent: 60.5, lines: 10, covered: 6 } } },
  },
});

describe("parseAreas", () => {
  it("reads a valid file", () => {
    expect(parseAreas(JSON.stringify([{ lang: "go", area: "tui/other", lines: 10, covered: 7 }]), "go")).toEqual([
      { lang: "go", area: "tui/other", lines: 10, covered: 7 },
    ]);
  });

  it.each([
    ["not JSON", "{", /not JSON/],
    ["empty", "[]", /holds no areas/],
    ["wrong language", JSON.stringify([{ lang: "python", area: "x", lines: 1, covered: 1 }]), /malformed/],
    ["covered above lines", JSON.stringify([{ lang: "go", area: "x", lines: 1, covered: 2 }]), /malformed/],
    ["zero lines", JSON.stringify([{ lang: "go", area: "x", lines: 0, covered: 0 }]), /malformed/],
    ["fractional lines", JSON.stringify([{ lang: "go", area: "x", lines: 1.5, covered: 1 }]), /malformed/],
  ])("refuses %s", (_name, text, err) => {
    expect(() => parseAreas(text, "go")).toThrow(err);
  });
});

describe("parseBaseline", () => {
  it("flattens every language's areas", () => {
    expect(parseBaseline(BASELINE)).toEqual([
      { lang: "python", area: "src/gaia/llm", percent: 80, commit: "a".repeat(40) },
      { lang: "go", area: "tui/other", percent: 60.5, commit: "b".repeat(40) },
    ]);
  });

  it("refuses a file without langs or with a missing percent", () => {
    expect(() => parseBaseline("{}")).toThrow(/no "langs"/);
    expect(() => parseBaseline(JSON.stringify({ langs: { go: { areas: { x: {} } } } }))).toThrow(/no percent/);
  });
});

interface Art {
  id: number;
  lang: string;
  day: string;
  branch?: string;
  expired?: boolean;
  runId?: number;
}

/** A fake GitHub serving the baseline file, artifact lists per language and their zips. */
function github(arts: Art[], zips: Record<number, Uint8Array>, calls: string[], baseline: string | null = BASELINE) {
  return async (url: string) => {
    calls.push(url);
    if (url.includes("/contents/tests/coverage-baseline.json")) {
      return baseline === null ? new Response("missing", { status: 404 }) : new Response(baseline);
    }
    const byName = url.match(/actions\/artifacts\?name=coverage-areas-(\w+)/);
    if (byName) {
      const list = arts
        .filter((a) => a.lang === byName[1])
        .map((a) => ({
          id: a.id,
          name: `coverage-areas-${a.lang}`,
          expired: a.expired ?? false,
          created_at: `${a.day}T06:00:00Z`,
          workflow_run: { id: a.runId ?? a.id * 10, head_branch: a.branch ?? "main", head_sha: "s" },
        }));
      return new Response(JSON.stringify({ artifacts: list }));
    }
    const dl = url.match(/artifacts\/(\d+)\/zip/);
    if (dl && zips[Number(dl[1])]) return new Response(zips[Number(dl[1])]);
    return new Response("not found", { status: 404 });
  };
}

const areasZip = (lang: string, rows: [string, number, number][]) =>
  makeZip({ [`coverage-areas-${lang}.json`]: JSON.stringify(rows.map(([area, lines, covered]) => ({ lang, area, lines, covered }))) });

async function fullSet(): Promise<{ arts: Art[]; zips: Record<number, Uint8Array> }> {
  return {
    arts: [
      { id: 1, lang: "python", day: "2026-12-01" },
      { id: 2, lang: "go", day: "2026-12-01" },
      { id: 3, lang: "jest", day: "2026-12-01" },
      { id: 4, lang: "vitest", day: "2026-12-01" },
    ],
    zips: {
      1: await areasZip("python", [["src/gaia/llm", 100, 81], ["src/gaia/ui", 50, 25]]),
      2: await areasZip("go", [["tui/other", 10, 6]]),
      3: await areasZip("jest", [["webui/electron", 20, 12]]),
      4: await areasZip("vitest", [["webui/renderer", 40, 30]]),
    },
  };
}

describe("collectCoverage against real SQLite", () => {
  it("stores every language's areas and the baseline, then skips runs it already has", async () => {
    const db = memoryD1();
    const { arts, zips } = await fullSet();
    const calls: string[] = [];
    expect(await collectCoverage(env(db), github(arts, zips, calls))).toBe("4 coverage runs, 5 area rows");
    expect((await db.prepare("SELECT day, run_id, lang, area, lines, covered FROM coverage ORDER BY lang, area").all()).results).toEqual([
      { day: "2026-12-01", run_id: 20, lang: "go", area: "tui/other", lines: 10, covered: 6 },
      { day: "2026-12-01", run_id: 30, lang: "jest", area: "webui/electron", lines: 20, covered: 12 },
      { day: "2026-12-01", run_id: 10, lang: "python", area: "src/gaia/llm", lines: 100, covered: 81 },
      { day: "2026-12-01", run_id: 10, lang: "python", area: "src/gaia/ui", lines: 50, covered: 25 },
      { day: "2026-12-01", run_id: 40, lang: "vitest", area: "webui/renderer", lines: 40, covered: 30 },
    ]);
    expect((await db.prepare("SELECT COUNT(*) AS n FROM coverage_baseline").first())).toEqual({ n: 2 });
    calls.length = 0;
    expect(await collectCoverage(env(db), github(arts, zips, calls))).toBe("0 coverage runs, 0 area rows");
    expect(calls.some((c) => c.includes("/zip"))).toBe(false);
  });

  it("keeps main-branch, unexpired artifacts and only the latest run of each day", async () => {
    const db = memoryD1();
    const { arts, zips } = await fullSet();
    arts.push(
      { id: 5, lang: "python", day: "2026-12-02", branch: "feature" },
      { id: 6, lang: "python", day: "2026-12-02", expired: true },
      { id: 7, lang: "python", day: "2026-12-01", runId: 5 }, // an earlier run that day, listed after the later one
    );
    // Artifact 1 is created later in the day than artifact 7.
    const gh = github(arts, zips, []);
    const seen = async (url: string) => {
      const res = await gh(url);
      if (!url.includes("?name=coverage-areas-python")) return res;
      const body = (await res.json()) as { artifacts: { id: number; created_at: string }[] };
      for (const a of body.artifacts) if (a.id === 7) a.created_at = "2026-12-01T01:00:00Z";
      return new Response(JSON.stringify(body));
    };
    await collectCoverage(env(db), seen);
    expect((await db.prepare("SELECT DISTINCT day, run_id FROM coverage WHERE lang = 'python'").all()).results).toEqual([
      { day: "2026-12-01", run_id: 10 },
    ]);
  });

  it("stores what it can and fails loudly on a bad artifact, a missing language and a missing baseline", async () => {
    const db = memoryD1();
    const { arts, zips } = await fullSet();
    zips[3] = await makeZip({ "other.json": "{}" });
    const without = arts.filter((a) => a.lang !== "vitest");
    await expect(collectCoverage(env(db), github(without, zips, [], null))).rejects.toThrow(
      /HTTP 404.*holds no coverage-areas-jest\.json.*No main-branch coverage-areas artifact for vitest yet/s,
    );
    expect((await db.prepare("SELECT DISTINCT lang FROM coverage ORDER BY lang").all()).results).toEqual([{ lang: "go" }, { lang: "python" }]);
  });

  it("replaces a day's areas whole when a later run that day arrives", async () => {
    const db = memoryD1();
    const { arts, zips } = await fullSet();
    await collectCoverage(env(db), github(arts, zips, []));
    arts[0] = { id: 9, lang: "python", day: "2026-12-01", runId: 99 };
    zips[9] = await areasZip("python", [["src/gaia/llm", 100, 90]]);
    await collectCoverage(env(db), github(arts, zips, []));
    expect((await db.prepare("SELECT run_id, area, covered FROM coverage WHERE lang = 'python'").all()).results).toEqual([
      { run_id: 99, area: "src/gaia/llm", covered: 90 },
    ]);
  });
});

describe("/api/coverage", () => {
  it("returns the range's rows, the latest run per language and the baseline", async () => {
    const db = memoryD1();
    const today = new Date().toISOString().slice(0, 10);
    const old = new Date(Date.now() - 200 * 86_400_000).toISOString().slice(0, 10);
    const { arts, zips } = await fullSet();
    for (const a of arts) a.day = a.lang === "go" ? old : today;
    await collectCoverage(env(db), github(arts, zips, []));
    const res = (await (await handleApi(db, "/api/coverage", new URL("http://localhost/admin/api/coverage?range=30"))).json()) as {
      rows: { lang: string }[];
      latest: { lang: string; area: string; runId: number }[];
      baseline: { lang: string; area: string; percent: number }[];
    };
    // Go's only run is older than the range: not charted, but still the latest value.
    expect(res.rows.map((r) => r.lang).sort()).toEqual(["jest", "python", "python", "vitest"]);
    expect(res.latest.map((r) => `${r.lang} ${r.area}`)).toEqual([
      "go tui/other", "jest webui/electron", "python src/gaia/llm", "python src/gaia/ui", "vitest webui/renderer",
    ]);
    expect(res.baseline).toEqual([
      { lang: "go", area: "tui/other", percent: 60.5, commitSha: "b".repeat(40) },
      { lang: "python", area: "src/gaia/llm", percent: 80, commitSha: "a".repeat(40) },
    ]);
  });
});
