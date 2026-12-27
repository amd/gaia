// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Once the agent's cursor is hidden, nothing of it keeps animating, so the
// page it was on can rest. Only a real page knows which animations still run.
//
//   cd src/gaia/apps/webui && npm ci
//   node --test tests/electron/cursor-idle-electron.test.mjs   (Linux: under xvfb-run -a)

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
const FIXTURE = path.join(HERE, "fixtures", "cursor-idle-main.cjs");

async function run(EYES) {
  const electron = createRequire(path.join(WEBUI, "package.json"))("electron");
  const home = mkdtempSync(path.join(os.tmpdir(), "gaia-cursor-idle-"));
  try {
    const env = { ...process.env, HOME: home, USERPROFILE: home, USER_DATA: path.join(home, "app"), EYES };
    const { stdout } = await promisify(execFile)(electron, [FIXTURE, "--no-sandbox"], { env, timeout: 90_000 });
    const line = stdout.split(/\r?\n/).find((l) => l.startsWith("FIXTURE "));
    assert.ok(line, `Electron printed no result:\n${stdout}`);
    return JSON.parse(line.slice("FIXTURE ".length));
  } finally {
    rmSync(home, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  }
}

for (const eyes of ["drawn", "missing"]) {
  test(`a hidden cursor runs no animation, and comes back as it was (eyes ${eyes})`, async () => {
    const { working, hidden, again } = await run(eyes);
    assert.ok(working.looping > 0, "the cursor moves while the agent works");
    assert.equal(working.opacity, 1, `cursor failed to fade in: ${JSON.stringify({ working, hidden, again })}`);
    assert.deepEqual([hidden.drawn, hidden.looping], [false, 0]);
    assert.deepEqual(again, working);
  });
}
