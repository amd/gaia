// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Finishing the page's work before a quit (src/gaia/apps/webui/services/quit-settle.cjs). */

const { finishPageWork } = require("../../src/gaia/apps/webui/services/quit-settle.cjs");

const page = (run, { destroyed = false, crashed = false } = {}) => ({
  isDestroyed: () => destroyed,
  webContents: { isCrashed: () => crashed, executeJavaScript: jest.fn(run) },
});

describe("finishPageWork", () => {
  beforeEach(() => jest.spyOn(console, "error").mockImplementation(() => {}));
  afterEach(() => jest.restoreAllMocks());

  test("waits for the page and passes on what failed", async () => {
    let answer;
    const work = finishPageWork(page(() => new Promise((resolve) => (answer = resolve))));
    let done = false;
    work.then(() => (done = true));
    await new Promise((r) => setImmediate(r));
    expect(done).toBe(false);
    answer(["Couldn't delete the memory: disk full"]);
    await expect(work).resolves.toEqual(["Couldn't delete the memory: disk full"]);
  });

  test("a page that never answers can't hold the quit, and the user is told", async () => {
    const [words] = await finishPageWork(page(() => new Promise(() => {})), { timeoutMs: 10 });
    expect(words).toMatch(/check that it is gone/);
  });

  test("a page that throws doesn't hold the quit either", async () => {
    const [words] = await finishPageWork(page(async () => { throw new Error("boom"); }));
    expect(words).toMatch(/boom/);
  });

  test("with no live page there is nothing to finish", async () => {
    await expect(finishPageWork(null)).resolves.toEqual([]);
    const gone = page(async () => ["x"], { destroyed: true });
    await expect(finishPageWork(gone)).resolves.toEqual([]);
    const crashed = page(async () => ["x"], { crashed: true });
    await expect(finishPageWork(crashed)).resolves.toEqual([]);
    expect(crashed.webContents.executeJavaScript).not.toHaveBeenCalled();
  });
});
