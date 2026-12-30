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
    // SIGKILL: on SIGTERM Electron quits, which waits on a box a page left open.
    const limits = { timeout: 480_000, killSignal: "SIGKILL" };
    const { stdout } = await promisify(execFile)(electron, [FIXTURE, "--no-sandbox"], { env, ...limits }).catch((err) => {
      if (!err.killed) throw err;
      throw new Error(`Electron did not finish in ${limits.timeout / 1000} s, so it was stopped:\n${err.stdout}${err.stderr}`);
    });
    const line = stdout.split(/\r?\n/).find((l) => l.startsWith("FIXTURE "));
    assert.ok(line, `Electron printed no result:\n${stdout}`);
    return JSON.parse(line.slice("FIXTURE ".length));
  } finally {
    rmSync(home, { recursive: true, force: true, maxRetries: 10, retryDelay: 300 });
  }
}

const DONE = "This step is done; don't do it again.";
// The page that closed itself can take the click's reply with it.
const UNCONFIRMED = "This step was sent but not confirmed, so it may have been done. " +
  "Don't do it again unless the page shows it wasn't.";

let result;
const ran = () => (result ||= run());

test("a step the page got is reported as done, whatever the page does next", async () => {
  const { acted, strangerPort, shopPort } = await ran();
  for (const [name, { orders, said, url }] of Object.entries(acted)) {
    assert.equal(orders, 1, `${name}: ordered ${orders} times. ${said}`);
    // Late leaves only once GAIA has read the page, so there is nothing to tell.
    if (name !== "Late") {
      const correct = name === "Close" ? [DONE, UNCONFIRMED] : [DONE];
      assert.ok(correct.some((words) => said.includes(words)), `${name}: ${said}`);
    }
    assert.doesNotMatch(said, /Tool execution failed|Nothing was done|secret/, name);
    if (name === "Popup" || name === "Leave") {
      assert.match(said, new RegExp(`127\\.0\\.0\\.1:${strangerPort}, which the user hasn't approved`), name);
      assert.equal(url, `http://127.0.0.1:${shopPort}/?${name}`, "GAIA stays on its page");
    }
    if (name === "Leave") assert.match(said, /call browser_open with the address in blocked_url, which asks the user first/);
  }
});

test("GAIA never asks to open an address the pane refuses, and still asks for one it opens", async () => {
  const got = await ran();
  for (const [route, { asked, said }] of Object.entries(got.refused)) {
    assert.deepEqual(asked, [], `${route} asked for approval`);
    assert.match(said.join(), new RegExp(`port ${got.gaiaPort}\\. Use another port`), route);
  }
  assert.equal(got.opened.asked.length, 1);
  assert.match(got.opened.said.join(), /hello/);
});

test("the page's choices show what is chosen, and a long list is cut", async () => {
  const said = (await ran()).chosen.said.join();
  assert.match(said, /select \W+Drink\W+value=\W+Flat white\W+\(options: Espresso, Flat white(, Tea){6} and 294 more\)/);
  assert.match(said, /option \W+Oat milk\W+\(selected\)/);
  assert.doesNotMatch(said, /No milk\W+\(selected\)/);
  assert.match(said, /radio \W+Large\W+\(checked\)/);
});

test("the result says how to read the tab a click opened, and that works", async () => {
  const { acted, followed, strangerPort } = await ran();
  assert.doesNotMatch(acted.Popup.said, /order-41|secret/, "only the site is named");
  const { asked, said } = followed.Popup;
  assert.deepEqual(asked, [`Read http://127.0.0.1:${strangerPort} in GAIA Browser`]);
  assert.match(said[0], new RegExp(`a page on http://127\\.0\\.0\\.1:${strangerPort} that the user hasn't approved`));
  assert.doesNotMatch(said[0], /order-41|secret/, "listing the tabs names only the site");
  assert.match(said.at(-1), /secret words for \/order-41/);
});

test("a page that is still filling in is waited for, and never read as empty", async () => {
  const { followed } = await ran();
  assert.match(followed.Script.said.at(-1), /secret words for \/order-43/);
  assert.match(followed.Endless.said.at(-1), /The page is still loading and shows nothing yet, so it was not read/);
});

test("on a site that is always allowed, only what can't be undone asks", async () => {
  const { risky, riskyPort } = await ran();
  const { site, "Show more": safe, Quiet: quiet, ...rest } = risky;
  assert.equal(site.length, 1);
  assert.deepEqual(safe.asked, []);
  assert.doesNotMatch(safe.batch, /stopped_at_step/);
  assert.deepEqual(quiet.asked, [], "what the user typed is not a button");
  assert.doesNotMatch(quiet.batch, /stopped_at_step|delete everything/);
  for (const [name, { asked, batch }] of Object.entries(rest)) {
    assert.equal(asked.length, 1, `${name} did not ask`);
    assert.match(batch, /requires fresh confirmation/, `${name} ran in a batch`);
  }
  const on = `on http://127.0.0.1:${riskyPort}`;
  assert.deepEqual(rest.Continue.asked, [`Click the button "Continue", which shows "Delete account", ${on}`]);
  assert.match(rest.Coupon.asked[0], /press Enter in the field "Coupon".* which Enter may press/);
  assert.match(rest.Tip.asked[0], /^Clear and press Enter in .* The page has "Pay", which Enter may press/);
  assert.match(rest.Voucher.asked[0], /The page has "Place order", which Enter may press/, "far more than GAIA looks through");
  assert.match(rest.Promo.asked[0], /The page has "Place order", which Enter may press/, "the page has more than GAIA lists");
});

test("a frozen page doesn't stop the next one from opening", async () => {
  const { frozen } = await ran();
  assert.match(frozen.said, /\?Jump/);
  assert.equal(frozen.orders, 1);
});

test("a frozen page comes back when its address is opened again, reloaded or left with Back", async () => {
  const { reopened } = await ran();
  assert.equal(reopened.kept, "Pat", "a page that answers keeps what was typed");
  assert.doesNotMatch(reopened.alive, /reloaded/);
  assert.match(reopened.read, /isn't responding[^]*call browser_open with http/);
  assert.match(reopened.same, /reloaded it\. Text typed in it before is lost/);
  assert.match(reopened.same, /Draft/);
  assert.equal(reopened.cleared, "");
  assert.match(reopened.reload, /\/form$/);
  assert.match(reopened.back, /This is \/second/);
  assert.match(reopened.plainBack, /This is \/second/, "a page that doesn't warn before it is left");
  assert.match(reopened.agentBack, /had stopped responding[^]*text typed in it is lost/);
  assert.match(reopened.agentBack, /This is \/second/);
});

test("a page that freezes again after its reload is not opened over and over", async () => {
  const { again } = (await ran()).reopened;
  assert.match(again, /GAIA reloaded it\. Text typed in it before is lost/);
  assert.match(again, /still isn't responding after it was reloaded[^]*Don't open it again/);
  assert.doesNotMatch(again, /call browser_open/);
});

test("a slow first page in a new tab is waited for, not asked for twice", async () => {
  const { slow, slowVisits } = await ran();
  assert.match(slow, /here at last/);
  assert.equal(slowVisits, 1);
});

test("a page with unsaved changes is kept, and the next address opens beside it", async () => {
  const { unsaved } = await ran();
  assert.match(unsaved.back, /GAIA did not go back\. The page has changes that aren't saved/);
  assert.match(unsaved.back, /My draft/);
  assert.match(unsaved.link, /aren't saved, so GAIA stayed on it/);
  assert.deepEqual(unsaved.stayed, ["/first", "*/form"]);
  assert.match(unsaved.open, /This is \/other/);
  assert.match(unsaved.open, /stays open in its own tab/);
  assert.deepEqual(unsaved.tabs, ["/first", "/form", "*/other"]);
});

test("scrolling a long page reads on from there, to its last line and back", async () => {
  const { long } = await ran();
  for (const [name, { top, down, end, up }] of Object.entries(long)) {
    if (name !== "app") assert.match(top, /Line 1 of the story/, name);
    assert.doesNotMatch(top, /Line 200 /, name);
    const first = Number(/Line (\d+) of the story/.exec(down)?.[1]);
    assert.ok(first > 20 && first < 300, `${name}: after scrolling, the text starts at line ${first}. ${down}`);
    assert.match(down, /Line 300 of the story|scroll down for more/, `${name}: the rest is neither read nor mentioned`);
    assert.match(end, /Line 300 of the story/, name);
    if (name !== "app" && name !== "menu") assert.match(up, /Page text:\W+n?(Saved just now )?Line 1 of the story/, name);
  }
  assert.match(long.page.down, /Text that stays on screen:\W+n?Saved just now/);
  assert.doesNotMatch(long.page.down, /hidden words/);
  assert.match(long.app.down, /Text that stays on screen:\W+n?Folder[^]*\(text truncated\)/);
});

test("each of many same-named buttons can be told apart and pressed", async () => {
  const { store } = await ran();
  assert.match(store.page, /link \W+Help/, "repeats don't push out other controls");
  assert.match(store.page, /Add to cart\W+in\W+Product 50 /, "links don't push out the buttons");
  assert.match(store.page, /more elements omitted; scroll to where they are/);
  assert.equal(store.cart, "Cart: got-6 got-200");
});

test("a page with no box around each item still names its buttons and reads every kind of control", async () => {
  const { flat } = await ran();
  assert.match(flat.page, /Solution\W+in\W+Exercise one Sum/);
  assert.match(flat.page, /Solution\W+in\W+Exercise two Sort/);
  assert.match(flat.page, /option\W+Three/);
  assert.equal(flat.quantity, "4", "a number that changes far down the page is a change");
});

test("a repeated control is named by its own row, heading or label, and never by its neighbour's", async () => {
  const listed = (await ran()).flat.unsure.split("Page text:")[0].replace(/\\+/g, "");
  const named = (kind) => Array.from(listed.matchAll(new RegExp(`\\] ${kind}( in "[^"]*")?n?`, "g")), ([, near]) => near || "");
  assert.deepEqual(named('button "Delete"'), ["", ""]);
  assert.deepEqual(named('button "Remove"'), ["", ""], "the headings come after their buttons");
  assert.deepEqual(named('button "Erase"'), ["", ""], "either heading could be its own");
  assert.deepEqual(named("checkbox"), [' in "Tea"', ' in "Coffee"']);
  assert.deepEqual(named("radio"), ["", ""]);
  assert.deepEqual(named('button "Go"'), [' in "Icon"', ' in "Plain"']);
  assert.deepEqual(named('button "Add"'), [' in "Lamp $5 Add"', ' in "Chair $5 Add"']);
  assert.deepEqual(named('button "Refund"'), [' in "Ann order 9, paid in full by card Refund"', ' in "Bob order 4, paid in full by card Refund"']);
});

test("an embedded page is read like the rest, and one from another site once the user agrees", async () => {
  const { framed, framesPort, cardPort } = await ran();
  const other = `http://127.0.0.1:${cardPort}`;
  assert.match(framed.opened.said.join(), /Welcome[^]*Booking open/);
  assert.match(framed.opened.said.join(), new RegExp(`content from ${other}, which the user hasn't approved`));
  assert.doesNotMatch(framed.opened.said.join(), /card number/);
  assert.match(framed.clicked.said.join(), /Booking confirmed/);
  assert.match(framed.found.said.join(), /Booking confirmed/);
  assert.deepEqual(framed.approved.asked, [`Read content from ${other} embedded in http://127.0.0.1:${framesPort}`]);
  assert.match(framed.approved.said.join(), /card number, please/);
});
