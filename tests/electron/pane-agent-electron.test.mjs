// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The real agent and the real browser pane agree on what may open. Each side's
// own tests mock the other, so only this shows an approval that leads nowhere.
//
//   cd src/gaia/apps/webui && npm ci
//   GAIACPP=<gaiacpp> node --test tests/electron/pane-agent-electron.test.mjs   (Linux: under xvfb-run -a)

import test from "node:test";
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEBUI = path.join(HERE, "..", "..", "src", "gaia", "apps", "webui");
const FIXTURE = path.join(HERE, "fixtures", "pane-agent-main.cjs");

async function run() {
  assert.ok(process.env.GAIACPP, "Set GAIACPP to the gaiacpp program built from this checkout.");
  const electron = createRequire(path.join(WEBUI, "package.json"))("electron");
  const home = mkdtempSync(path.join(os.tmpdir(), "gaia-pane-agent-"));
  const folder = path.join(home, "Solar System");
  mkdirSync(folder);
  try {
    const env = {
      ...process.env, HOME: home, USERPROFILE: home, GAIA_HOME: home, GAIA_CONFIG_DIR: home,
      GAIA_MEMORY_DB: path.join(home, "memory.db"), GAIACPP: path.resolve(process.env.GAIACPP),
      USER_DATA: path.join(home, "app"), FOLDER: folder,
    };
    const { stdout } = await promisify(execFile)(electron, [FIXTURE, "--no-sandbox"], { env, timeout: 120_000 });
    const line = stdout.split(/\r?\n/).find((l) => l.startsWith("FIXTURE "));
    assert.ok(line, `Electron printed no result:\n${stdout}`);
    return JSON.parse(line.slice("FIXTURE ".length));
  } finally {
    rmSync(home, { recursive: true, force: true, maxRetries: 10, retryDelay: 300 });
  }
}

const got = await run();

test("a page GAIA built opens from its file, with no question and no server", () => {
  assert.deepEqual(got.local.asked, []);
  assert.deepEqual(got.local.page, {
    lib: 1, planets: 8, work: 5, red: 255, css: "rgb(1, 2, 3)", h1: "S\u00f8lar", data: '{"moons":1}',
    env: "404", pem: "404", beyond: "404", climb: "404", site: "blocked", framed: "blocked",
    title: "second", askedAgain: [], appWindow: "none",
  }, got.local.said.join());
});

test("GAIA never asks to open an address the pane refuses, and still asks for one it opens", () => {
  for (const [route, { asked, said }] of Object.entries(got.refused)) {
    assert.deepEqual(asked, [], `${route} asked for approval`);
    assert.match(said.join(), new RegExp(`port ${got.gaiaPort}\\. Use another port`), route);
  }
  assert.equal(got.opened.asked.length, 1);
  assert.match(got.opened.said.join(), /hello/);
});
