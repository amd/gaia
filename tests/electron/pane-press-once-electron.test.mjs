// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// GAIA must not send one order twice because the page was slow to show it.
// Which requests a press starts, and when, only a real browser can say, so
// this presses buttons in the real pane and counts what the shop got.
//
//   cd src/gaia/apps/webui && npm ci
//   node --test tests/electron/pane-press-once-electron.test.mjs   (Linux: under xvfb-run -a)

import test, { before } from "node:test";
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
const FIXTURE = path.join(HERE, "fixtures", "pane-press-once-main.cjs");

let shops;
before(async () => {
  const electron = createRequire(path.join(WEBUI, "package.json"))("electron");
  const home = mkdtempSync(path.join(os.tmpdir(), "gaia-pane-press-"));
  try {
    const env = { ...process.env, HOME: home, USERPROFILE: home, USER_DATA: path.join(home, "app") };
    const { stdout } = await promisify(execFile)(electron, [FIXTURE, "--no-sandbox"], { env, timeout: 300_000 });
    const line = stdout.split(/\r?\n/).find((l) => l.startsWith("FIXTURE "));
    assert.ok(line, `Electron printed no result:\n${stdout}`);
    shops = JSON.parse(line.slice("FIXTURE ".length));
  } finally {
    rmSync(home, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  }
});

/** One order, and the last step refused with what already happened. */
function orderedOnce(name, answer) {
  const { orders, got } = shops[name];
  const last = got.filter((g) => g && "ms" in g).at(-1);
  assert.equal(orders, 1, JSON.stringify(got));
  assert.equal(last.refused, "already_sent", JSON.stringify(got));
  assert.match(last.message, /^Not pressed again\. GAIA pressed "Place order" on 127\.0\.0\.1 once this turn/);
  assert.match(last.message, answer);
}

test("a slow shop's answer is on the page before the agent hears back", () => {
  const [first] = shops.slow.got;
  assert.ok(first.ms > 3000, `${first.ms} ms`);
  assert.equal(first.after, "");
  assert.match(first.pressed[0], /once this turn.*the site answered\.$/);
});

test("a shop that never answers is not asked twice, whatever its page says meanwhile", () => {
  orderedOnce("never", /hasn't answered yet/);
  orderedOnce("placing", /hasn't answered yet/);
  orderedOnce("banner", /hasn't answered yet/);
  assert.ok(shops.never.got[0].ms < 13_000, `${shops.never.got[0].ms} ms`);
  assert.match(shops.never.got[0].after, /hasn't answered yet.*don't press it again/);
  assert.match(shops.never.got[2][0], /"Place order" on 127\.0\.0\.1 once this turn/);
});

test("an answer the page never shows is not taken for a failed press", () => orderedOnce("silent", /the site answered/));

test("an order sent to another site, such as a payment service, counts too", () => orderedOnce("elsewhere", /the site/));

test("an order that opened a new tab is not sent again from the old one", () => orderedOnce("newtab", /opened a new tab/));

test("a tab opened on a site the user hasn't approved is reported as such", () => {
  assert.equal(shops.stranger.got[0].unapproved, true);
  assert.equal(shops.newtab.got[0].unapproved, false);
});

test("opening the shop again in the same turn doesn't allow the same order again", () => orderedOnce("replace", /the site answered/));

test("Enter and a click are the same press", () => {
  for (const name of ["enterAfterClick", "typeAfterClick", "clickAfterEnter"]) orderedOnce(name, /the site answered/);
});

test("after a clear error the agent may try again", () => {
  assert.equal(shops.error.orders, 2);
  assert.match(shops.error.got[0].pressed[0], /it failed\.$/);
  assert.equal(shops.error.got[0].after, "");
});

test("a different order, or one the user asks for next, goes through", () => {
  assert.equal(shops.changed.orders, 2);
  assert.equal(shops.nextMessage.orders, 2);
});

test("a page too busy to say what a press would do gets no press", () => {
  const { orders, got } = shops.frozen;
  assert.equal(orders, 1);
  assert.equal(got.at(-1).refused, "timeout");
  assert.match(got.at(-1).message, /^Nothing was pressed/);
});

test("+ works three times, and says how often it was pressed", () => {
  assert.equal(shops.plus.cart, 3);
  assert.match(shops.plus.got[2].pressed[0], /"\+" on 127\.0\.0\.1 3 times this turn/);
});

test("a press that sent nothing is free to repeat, and the page's own traffic isn't waited for", () => {
  for (const got of shops.busy.got.slice(2)) {
    assert.deepEqual([got.refused, got.pressed, got.after], [undefined, [], ""]);
    assert.ok(got.ms < 2500, `${got.ms} ms`);
  }
});
