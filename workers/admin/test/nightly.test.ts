// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The nightly job: a problem with feedback must not cost the dashboard its numbers.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { collectAll } from "../src/collector";
import worker from "../src/index";
import { memoryD1 } from "./d1";

vi.mock("../src/collector", async (original) => ({ ...(await original<typeof import("../src/collector")>()), collectAll: vi.fn() }));

const run = (db: D1Database) => worker.scheduled({} as ScheduledEvent, { DB: db, GITHUB_REPO: "amd/gaia" } as never);

describe("nightly job", () => {
  beforeEach(() => {
    vi.mocked(collectAll).mockReset().mockResolvedValue();
    vi.spyOn(console, "error").mockImplementation(() => {});
  });

  it("cleans up feedback and collects", async () => {
    await run(memoryD1());
    expect(collectAll).toHaveBeenCalledOnce();
  });

  it("still collects when the feedback tables are missing, then reports the failure", async () => {
    const db = memoryD1();
    await db.batch(["feedback_files", "feedback_rate", "feedback_repeat", "feedback"].map((t) => db.prepare(`DROP TABLE ${t}`)));
    await expect(run(db)).rejects.toThrow(/no such table/);
    expect(collectAll).toHaveBeenCalledOnce();
    expect(console.error).toHaveBeenCalledWith(expect.stringContaining("feedback-cleanup-failed"));
  });
});
