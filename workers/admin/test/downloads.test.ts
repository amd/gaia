// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { automatedTotals, automation, CI_FIXTURES, dailyDownloads, fillCover, firstWeeks, JOURNEYS_WORKFLOW, NO_AUTOMATION, readAutomation, readDeletedDays, readGains, shiftDay, splitGain, sweepDays, type GainRow } from "../src/downloads";
import { insertMany, writeAtomic } from "../src/collector";
import { memoryD1 } from "./d1";

const NOW_FIXTURE = CI_FIXTURES.at(-1)!;
const SETUP = "gaia-1.0.0-win-x64-setup.exe";
const gain = (day: string, n: number, asset = SETUP, tag = "v1.0.0"): GainRow => ({ day, tag, asset, gain: n });
const span = (from: string, n: number) => Array.from({ length: n }, (_, i) => shiftDay(from, i));
const sweepOn = (...days: string[]) => ({ ...NO_AUTOMATION, sweeps: new Set(days) });

describe("splitGain", () => {
  it("counts a final release's installer as a person's download", () => {
    expect(splitGain("2026-12-01", "v1.0.0", SETUP, 5, NO_AUTOMATION)).toEqual({ app: 5, component: 0, rc: 0, ci: 0, sweep: 0 });
  });

  it("removes everything our pull-request tests install, from the day they began", () => {
    expect(splitGain("2026-12-21", NOW_FIXTURE.tag, "gaia-agent-linux-x64", 307, NO_AUTOMATION).ci).toBe(307);
    expect(splitGain("2026-12-21", NOW_FIXTURE.previousTag, NOW_FIXTURE.previousAssets[0]!, 96, NO_AUTOMATION)).toMatchObject({ ci: 96, app: 0 });
    // Before the tests used it, and files they never fetch, stay counted.
    expect(splitGain("2026-11-18", NOW_FIXTURE.previousTag, NOW_FIXTURE.previousAssets[0]!, 9, NO_AUTOMATION).app).toBe(9);
    expect(splitGain("2026-12-21", NOW_FIXTURE.previousTag, "gaia-agent-ui-0.26.0-x64-setup.exe", 9, NO_AUTOMATION).app).toBe(9);
  });

  it("takes only the test runs' share off the upgrade source while it was still the newest release", () => {
    const auto = automation([], [{ event: "pull_request", branch: "fix/x", created_at: "2026-11-24T10:00:00Z", duration_s: 60 }], [NOW_FIXTURE.tag, NOW_FIXTURE.previousTag].map((tag) => ({ tag, published_at: "2026-11-18T00:00:00Z" })));
    expect(splitGain("2026-11-25", NOW_FIXTURE.previousTag, NOW_FIXTURE.previousAssets[0]!, 40, auto)).toMatchObject({ ci: 1, app: 39 });
  });

  it("keeps release candidates and the programs GAIA fetches itself out of the headline", () => {
    expect(splitGain("2026-12-01", "v1.0.0-rc1", SETUP, 5, NO_AUTOMATION)).toMatchObject({ rc: 5, app: 0 });
    expect(splitGain("2026-12-01", "v1.0.0", "gaiacpp-windows-x64.exe", 5, NO_AUTOMATION)).toMatchObject({ component: 5, app: 0 });
    expect(splitGain("2026-12-01", "agent-pkg-gaia-v0.5.0", "x.whl", 5, NO_AUTOMATION)).toMatchObject({ component: 5, app: 0 });
  });

  it("takes one download per file off on a sweep day, never more than it gained", () => {
    expect(splitGain("2026-12-20", "v1.0.0", SETUP, 40, sweepOn("2026-12-20"))).toMatchObject({ sweep: 1, app: 39 });
    expect(splitGain("2026-12-21", "v1.0.0", SETUP, 40, sweepOn("2026-12-20"))).toMatchObject({ sweep: 0, app: 40 });
  });
});

describe("automation", () => {
  const run = (branch: string, created_at: string, duration_s = 3600, event = "push") => ({ event, branch, created_at, duration_s });
  const released = (...tags: string[]) => tags.map((tag) => ({ tag, published_at: "2026-10-01T00:00:00Z" }));

  it("takes off what each release-tag test run downloads: the release it tests and the final one before it", () => {
    const auto = automation([], [run("v1.1.0", "2026-12-01T10:00:00Z")], released("v1.0.0", "v0.9.0", "v1.1.0", "v1.1.0-rc1"));
    expect(splitGain("2026-12-02", "v1.1.0", "gaia-1.1.0-win-x64-setup.exe", 50, auto)).toMatchObject({ ci: 4, app: 46 });
    expect(splitGain("2026-12-02", "v1.0.0", SETUP, 50, auto)).toMatchObject({ ci: 1, app: 49 });
    expect(splitGain("2026-12-02", "v0.9.0", "gaia-0.9.0-win-x64-setup.exe", 50, auto).ci).toBe(0);
    expect(splitGain("2026-12-02", "v1.1.0", "gaia-1.1.0-win-x64-setup.exe", 3, auto)).toMatchObject({ ci: 3, app: 0 });
  });

  it("puts a run's downloads on the snapshot after it ends, not after it starts", () => {
    const auto = automation([], [run("v1.1.0", "2026-12-01T02:00:00Z", 2 * 3600)], released("v1.1.0"));
    expect(splitGain("2026-12-01", "v1.1.0", "gaia-1.1.0-win-x64-setup.exe", 9, auto).ci).toBe(0);
    expect(splitGain("2026-12-02", "v1.1.0", "gaia-1.1.0-win-x64-setup.exe", 9, auto).ci).toBe(4);
  });

  it("knows early pull-request runs tested the newest candidate, upgrading from the final release before it", () => {
    const rels = [...released("v1.0.0", "v1.1.0-rc2", "v1.1.0-rc10"), { tag: "v1.1.0", published_at: "2026-11-10T00:00:00Z" }];
    const auto = automation([], [run("fix/x", "2026-11-05T10:00:00Z", 60, "pull_request"), run("fix/x", "2026-11-12T10:00:00Z", 60, "pull_request"), run("fix/x", "2026-12-05T10:00:00Z", 60, "pull_request")], rels);
    expect([...auto.tested.keys()]).toEqual(["2026-11-06 v1.1.0-rc10", "2026-11-13 v1.1.0", `2026-12-06 ${NOW_FIXTURE.tag}`]);
    expect([...auto.upgradedFrom.keys()]).toEqual(["2026-11-06 v1.0.0", "2026-11-13 v1.0.0"]);
  });

  it("calls a day a sweep only when most old files were hit, and there are enough of them", () => {
    expect([...sweepDays([
      { day: "a", old_files: 4000, old_gained: 3990 },
      { day: "b", old_files: 4000, old_gained: 600 },
      { day: "c", old_files: 20, old_gained: 20 },
    ])]).toEqual(["a"]);
  });
});

describe("the pull-request test release", () => {
  const fixture = readFileSync("../../tests/fixtures/github/releases.json", "utf8");
  const workflow = readFileSync("../../.github/workflows/test_installers_headless.yml", "utf8");

  it("is still the one the workflow's fixture names; add to CI_FIXTURES when it changes", () => {
    const rels = (JSON.parse(fixture) as { releases: { tag_name: string; assets: { name: string }[] }[] }).releases;
    expect(rels.map((r) => r.tag_name).sort()).toEqual([NOW_FIXTURE.tag, NOW_FIXTURE.previousTag].sort());
    expect(rels.find((r) => r.tag_name === NOW_FIXTURE.previousTag)!.assets.map((a) => a.name)).toEqual(expect.arrayContaining(NOW_FIXTURE.previousAssets));
    expect(workflow).toContain("tests/fixtures/github/releases.json");
    expect(workflow).toMatch(new RegExp(`^name: ${JOURNEYS_WORKFLOW.replace(/[()]/g, "\\$&")}$`, "m"));
  });
});

describe("dailyDownloads", () => {
  it("splits each day and leaves update checks out", () => {
    const { points } = dailyDownloads([gain("2026-10-02", 5), gain("2026-10-02", 40, "latest.yml"), gain("2026-10-02", 7, "gaiacpp-linux-x64")], span("2026-10-01", 2));
    expect(points).toEqual([{ day: "2026-10-02", install: 5, meta: 40, sources: { app: 5, component: 7, rc: 0, ci: 0, sweep: 0 } }]);
  });

  it("shows a quiet day as zero and a missed night as a gap", () => {
    const { points } = dailyDownloads([gain("2026-10-05", 3)], ["2026-10-01", "2026-10-02", "2026-10-04", "2026-10-05"]);
    expect(points.map((p) => [p.day, p.install])).toEqual([["2026-10-02", 0], ["2026-10-05", 3]]);
  });

  it("reports a fall instead of netting it off", () => {
    const r = dailyDownloads([gain("2026-10-02", -10), gain("2026-10-02", 4, "gaia-1.0.0-x86_64.rpm")], span("2026-10-01", 3), NO_AUTOMATION, ["2026-10-03"]);
    expect(r.negativeDays).toEqual(["2026-10-02", "2026-10-03"]);
    expect(r.points[0]!.install).toBe(4);
  });
});

describe("firstWeeks", () => {
  const rel = (tag: string, published_at: string) => ({ tag, published_at });

  it("adds up each final release's first seven counts, and says when the week is still running", () => {
    const days = span("2026-10-01", 12);
    const gains = days.map((d) => gain(d, 10)).concat(gain("2026-10-11", 6, "gaia-1.1.0-win-x64-setup.exe", "v1.1.0"));
    const out = firstWeeks([rel("v1.0.0", "2026-10-02T09:00:00Z"), rel("v1.1.0", "2026-10-10T09:00:00Z"), rel("v1.1.0-rc1", "2026-10-09T09:00:00Z")], gains, days, NO_AUTOMATION);
    expect(out.map((f) => [f.tag, f.installs, f.days])).toEqual([["v1.0.0", 70, 7], ["v1.1.0", 6, 2]]);
  });

  it("leaves out releases older than the snapshots, or with a missed night", () => {
    const days = span("2026-10-01", 12).filter((d) => d !== "2026-10-06");
    expect(firstWeeks([rel("v0.9.0", "2026-09-20T09:00:00Z"), rel("v1.0.0", "2026-10-02T09:00:00Z")], days.map((d) => gain(d, 1)), days, NO_AUTOMATION)).toEqual([]);
  });
});

describe("reading the snapshots", () => {
  const seed = async (rows: (string | number)[][], releases: (string | number)[][] = [["v1.0.0", "2026-09-01T00:00:00Z", 0, "u"]]) => {
    const db = memoryD1();
    await writeAtomic(db, [...insertMany(db, "releases", ["tag", "published_at", "prerelease", "html_url"], releases), ...insertMany(db, "asset_snapshots", ["day", "tag", "asset", "downloads"], rows)]);
    return db;
  };

  it("returns only changes, counts a new file from zero, and gives no gain to a file back after a gap", async () => {
    const db = await seed([
      ["2026-10-01", "v1.0.0", "a.exe", 10], ["2026-10-01", "v1.0.0", "same.exe", 3], ["2026-10-01", "v1.0.0", "gone.exe", 90],
      ["2026-10-02", "v1.0.0", "a.exe", 15], ["2026-10-02", "v1.0.0", "same.exe", 3], ["2026-10-02", "v1.0.0", "new.exe", 4],
      ["2026-10-03", "v1.0.0", "a.exe", 15], ["2026-10-03", "v1.0.0", "same.exe", 3], ["2026-10-03", "v1.0.0", "new.exe", 4], ["2026-10-03", "v1.0.0", "gone.exe", 95],
    ]);
    expect((await readGains(db, "2026-10-01")).map((g) => [g.day, g.asset, g.gain])).toEqual([["2026-10-02", "a.exe", 5], ["2026-10-02", "new.exe", 4]]);
    expect(await readDeletedDays(db, "2026-10-01")).toEqual(["2026-10-02"]);
  });

  it("recognises a sweep from stored snapshots and takes it off running totals", async () => {
    const files = Array.from({ length: 120 }, (_, i) => `old-${i}.exe`);
    const db = await seed([
      ...files.map((f) => ["2026-10-01", "v1.0.0", f, 1]),
      ...files.map((f) => ["2026-10-02", "v1.0.0", f, 2]),
      ...files.map((f, i) => ["2026-10-03", "v1.0.0", f, i === 0 ? 5 : 2]),
    ]);
    await fillCover(db);
    await fillCover(db);
    const auto = await readAutomation(db);
    expect([...auto.sweeps]).toEqual(["2026-10-02"]);
    const gains = await readGains(db, "2026-10-01");
    expect(dailyDownloads(gains, span("2026-10-01", 3), auto).points.map((p) => [p.install, p.sources.sweep])).toEqual([[0, 120], [3, 0]]);
    expect(automatedTotals(gains, auto).get("v1.0.0\u0000old-0.exe")).toBe(1);
  });
});
