// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from "vitest";
import { memoryD1 } from "./d1";
import { usagePayload, usagePeriods, type UsageRow } from "../src/usage";

const row = (day: string, period: string, age: string, n: number): UsageRow => ({ day, period, age, n });

describe("usagePeriods", () => {
  it("adds up a week's first-counts from Monday to Sunday, split by age", () => {
    const rows = [row("2026-12-07", "week", "older", 5), row("2026-12-13", "week", "new", 2), row("2026-12-14", "week", "month", 3), row("2026-12-14", "day", "month", 9)];
    expect(usagePeriods(rows, "week", "2026-12-15")).toEqual([
      { start: "2026-12-07", active: 7, new: 2, month: 0, older: 5, complete: true },
      { start: "2026-12-14", active: 3, new: 0, month: 3, older: 0, complete: false },
    ]);
  });

  it("starts months on the first and keeps the running one marked", () => {
    expect(usagePeriods([row("2026-11-30", "month", "new", 1), row("2026-12-01", "month", "older", 4)], "month", "2026-12-22").map((p) => [p.start, p.active, p.complete])).toEqual([["2026-11-01", 1, true], ["2026-12-01", 4, false]]);
  });

  it("refuses an age it does not know instead of losing it from the split", () => {
    expect(() => usagePeriods([row("2026-12-01", "day", "ancient", 1)], "day", "2026-12-02")).toThrow(/ancient/);
  });
});

describe("usagePayload", () => {
  it("says when the counting database is not connected", async () => {
    expect(await usagePayload({})).toEqual({ connected: false });
  });

  it("reads the download server's own table", async () => {
    const db = memoryD1();
    // The table workers/agent-hub creates in its own database.
    await db.prepare("CREATE TABLE usage_counts (day TEXT NOT NULL, period TEXT NOT NULL, app TEXT NOT NULL, version TEXT NOT NULL, os TEXT NOT NULL, age TEXT NOT NULL, n INTEGER NOT NULL, PRIMARY KEY (day, period, app, version, os, age))").run();
    const add = (day: string, period: string, version: string, os: string, age: string, n: number) =>
      db.prepare("INSERT INTO usage_counts (day, period, app, version, os, age, n) VALUES (?, ?, 'desktop', ?, ?, ?, ?)").bind(day, period, version, os, age, n).run();
    await add("2026-12-01", "month", "0.28.1", "windows", "older", 6);
    await add("2026-12-02", "month", "0.28.2", "linux", "new", 2);
    await add("2026-10-02", "month", "0.25.0", "macos", "new", 50);
    const out = (await usagePayload({ USAGE_DB: db }, new Date("2026-12-22T12:00:00Z"))) as { months: { active: number }[] };
    expect(out.months.map((m) => m.active)).toEqual([50, 8]);
  });
});
