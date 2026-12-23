// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The window reopens at the zoom last used when the backend's port changes.
// How Chromium files a page's zoom is the whole problem, and a mock can only
// assume it, so this starts the app's Electron more than once.
//
//   cd src/gaia/apps/webui && npm ci
//   node --test tests/electron/zoom-electron.test.mjs      (Linux: under xvfb-run -a)

import test from "node:test";
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEBUI = path.join(HERE, "..", "..", "src", "gaia", "apps", "webui");
const FIXTURE = path.join(HERE, "fixtures", "zoom-main.cjs");

test("the zoom outlives a restart on another port, and the browser pane's pages keep their own", async () => {
  const electron = createRequire(path.join(WEBUI, "package.json"))("electron");
  const home = mkdtempSync(path.join(os.tmpdir(), "gaia-zoom-"));
  const start = async (PORT, KEYS = "") => {
    const env = { ...process.env, HOME: home, USERPROFILE: home, USER_DATA: path.join(home, "app"), PORT, KEYS };
    const { stdout } = await promisify(execFile)(electron, [FIXTURE, "--no-sandbox"], { env, timeout: 60_000 });
    const line = stdout.split(/\r?\n/).find((l) => l.startsWith("FIXTURE "));
    assert.ok(line, `Electron printed no result:\n${stdout}`);
    return JSON.parse(line.slice("FIXTURE ".length));
  };

  try {
    const first = await start("5001", "===");
    assert.equal(first.opened, 0);
    assert.equal(first.left, 1.5);

    const second = await start("5002");
    assert.equal(second.opened, 1.5);
    assert.ok(second.drawn > 1.2, `the page is drawn at ${second.drawn}`);
    assert.equal(second.pane, 0);

    const restarted = await start("5003", ">=");
    assert.equal(restarted.left, 2);
    assert.ok(restarted.drawn > 1.4, `the page is drawn at ${restarted.drawn}`);
    assert.equal((await start("5005")).opened, 2);

    assert.equal((await start("5006", "0")).left, 0);
    assert.equal((await start("5007")).opened, 0);
  } finally {
    rmSync(home, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  }
});
