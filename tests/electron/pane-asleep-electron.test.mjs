// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// GAIA's clicks and typing reach a page nobody can see. Chromium decides
// when a page stops drawing and what a click then does, and a mock can only
// assume it, so this drives the real pane in the app's Electron.
//
//   cd src/gaia/apps/webui && npm ci
//   node --test tests/electron/pane-asleep-electron.test.mjs   (Linux: under xvfb-run -a)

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
const FIXTURE = path.join(HERE, "fixtures", "pane-asleep-main.cjs");

async function run(HOW) {
  const electron = createRequire(path.join(WEBUI, "package.json"))("electron");
  const home = mkdtempSync(path.join(os.tmpdir(), "gaia-pane-asleep-"));
  try {
    const env = { ...process.env, HOME: home, USERPROFILE: home, USER_DATA: path.join(home, "app"), HOW };
    const { stdout } = await promisify(execFile)(electron, [FIXTURE, "--no-sandbox"], { env, timeout: 90_000 });
    const line = stdout.split(/\r?\n/).find((l) => l.startsWith("FIXTURE "));
    assert.ok(line, `Electron printed no result:\n${stdout}`);
    return JSON.parse(line.slice("FIXTURE ".length));
  } finally {
    rmSync(home, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  }
}

const WORKED = { late: "loaded", click: "ok", fill: "ok", button: "pressed", typed: "Ada" };

test("a page in a closed pane takes the agent's clicks and typing", async () => {
  assert.deepEqual(await run("pane"), WORKED);
});

test("so does one behind another window", { skip: process.platform !== "win32" && "only Windows is known to stop drawing a covered window here" }, async () => {
  assert.deepEqual(await run("cover"), WORKED);
});

test("a window in the tray stops the agent instead, and nothing is retried", async () => {
  const got = await run("tray");
  assert.deepEqual([got.click, got.fill, got.button, got.typed], ["window_hidden", "window_hidden", "Open", ""]);
});
