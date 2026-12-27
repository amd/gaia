// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A picture of the browser pane either shows the page or says why it can't, in
// every state a page can be in. Whether Chromium draws a page nobody sees, and
// what a WebGL canvas leaves in a capture, only the real Electron can say.
//
//   cd src/gaia/apps/webui && npm ci
//   node --test tests/electron/pane-screenshot-electron.test.mjs   (Linux: under xvfb-run -a)
//   Its window stays off your screens and never takes focus.
//   SHOTS=200 repeats the last test 400 times.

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
const FIXTURE = path.join(HERE, "fixtures", "pane-screenshot-main.cjs");

async function run(HOW, ...flags) {
  const electron = createRequire(path.join(WEBUI, "package.json"))("electron");
  const home = mkdtempSync(path.join(os.tmpdir(), "gaia-pane-shot-"));
  try {
    const env = { ...process.env, HOME: home, USERPROFILE: home, USER_DATA: path.join(home, "app"), HOW };
    const { stdout } = await promisify(execFile)(electron, [FIXTURE, "--no-sandbox", ...flags], { env, timeout: 150_000 });
    const line = stdout.split(/\r?\n/).find((l) => l.startsWith("FIXTURE "));
    assert.ok(line, `Electron printed no result:\n${stdout}`);
    return JSON.parse(line.slice("FIXTURE ".length));
  } finally {
    rmSync(home, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  }
}

const PAGES = {
  blue: "blue",
  "/webgl": "red",
  "/webgl-once": "red",
  "/empty": "white",
  tall: { top: false, all: true, seen: "blue", height: true },
  loading: "blue",
};

test("the picture shows the page: WebGL, empty, very tall, still loading", async () => {
  assert.deepEqual(await run("pages"), PAGES);
});

test("so it does on a high-DPI screen", async () => {
  assert.deepEqual(await run("pages", "--force-device-scale-factor=2"), PAGES);
});

test("a page in a closed pane is pictured and rests again; one in the tray says to open the window", async () => {
  assert.deepEqual(await run("hidden"), { closed: ["blue", true], closedWebgl: "red", tray: "window_hidden", after: ["blue", true] });
});

test("so is one in a minimized window", { skip: !(process.platform === "win32" && process.env.CI) && "only on CI's Windows: restoring puts the window on your screen" }, async () => {
  assert.deepEqual(await run("minimized"), { minimized: "blue", after: ["blue", true] });
});

test("an open box, a crash or a stuck page is an answer, not a wait without end", async () => {
  assert.deepEqual(await run("broken"), {
    dialog: "dialog_open",
    answered: "blue",
    crashing: true,
    crashed: "no_page",
    reopened: "blue",
    stuck: "timeout",
  });
});

test("two chats at once, one tab asked three times at once, and many pictures in a row, without memory piling up", async () => {
  const { two, same, failed, grewMb } = await run("many");
  assert.deepEqual([two, same, failed], [["blue", "red"], ["blue", "blue", "blue"], 0]);
  assert.ok(grewMb < 200, `memory grew ${grewMb} MB`);
});
