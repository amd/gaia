// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The agent working in the real browser pane while nobody can see it. HOW is
// what hides the page: "pane" closes the pane, "cover" lays another window over
// the app (Windows only), "tray" hides the window. Driven by
// tests/electron/pane-asleep-electron.test.mjs.

const http = require("http");
const path = require("path");
const { app, BrowserWindow, session } = require("electron");

const PANE = path.join(__dirname, "..", "..", "..", "src", "gaia", "apps", "webui", "services", "browser-pane");
const { PaneHost, PANE_PARTITION } = require(path.join(PANE, "pane-host.cjs"));

const PAGE = `<!doctype html><title>Gate</title><button id="b" onclick="this.textContent = 'pressed'">Open</button>
<input id="i"><p id="late">waiting</p><script>
  const load = () => { if (document.visibilityState === "visible") late.textContent = "loaded"; };
  load();
  document.addEventListener("visibilitychange", load);
</script>`;
const target = (selector) => ({ frameId: null, selector });
const wait = (ms) => new Promise((done) => setTimeout(done, ms));

app.setPath("userData", process.env.USER_DATA);

async function until(what, check) {
  for (let i = 0; i < 100; i += 1) {
    if (await check()) return;
    await wait(200);
  }
  throw new Error(`Timed out waiting for ${what}`);
}

app.whenReady().then(async () => {
  const server = http.createServer((_req, res) => res.setHeader("Content-Type", "text/html").end(PAGE));
  await new Promise((ready) => server.listen(0, "127.0.0.1", ready));
  const site = `http://127.0.0.1:${server.address().port}`;
  const win = new BrowserWindow({ show: false, width: 600, height: 450 });
  const host = new PaneHost({
    window: win,
    session: session.fromPartition(PANE_PARTITION),
    publish: () => {},
    blockedPorts: () => [],
    recentStore: { load: () => new Map(), save: () => {} },
    goneChats: new Set(),
    onToggleRequest: () => {},
    onShowRequest: () => {},
    openExternal: () => {},
    onPicked: () => {},
  });
  win.showInactive();
  host.setBounds({ x: 50, y: 20, width: 500, height: 380 });
  host.setView("chat", true);
  await host.agentOpen("chat", `${site}/first`, [site]);
  const wc = host.tabs.get(host.activeTabId).view.webContents;
  const page = (code) => wc.executeJavaScript(code);
  const visibility = () => page("document.visibilityState");

  if (process.env.HOW === "pane") host.setView("chat", false);
  if (process.env.HOW === "tray") win.hide();
  let nudge = () => {};
  if (process.env.HOW === "cover") {
    const { x, y, width, height } = win.getBounds();
    const cover = new BrowserWindow({ show: false, x: x - 40, y: y - 40, width: width + 80, height: height + 80 });
    await cover.loadURL("data:text/html,<body style='background:gray'>");
    cover.showInactive();
    cover.moveTop();
    // Chromium looks again for covered windows only when some window changes.
    let step = 0;
    nudge = () => cover.setPosition(x - 40 + (step++ % 2), y - 40);
  }
  await until("the page to stop drawing", async () => {
    nudge();
    return (await visibility()) === "hidden";
  });

  // A page that has never been drawn is the one that loses clicks.
  await host.agentNavigate("chat", null, `${site}/second`, [site]);
  const late = await page("late.textContent");
  const act = (action, selector) =>
    host.agentAct("chat", null, action, target(selector), [site]).then(() => "ok", (err) => err.code);
  const click = await act({ kind: "click" }, "#b");
  const fill = await act({ kind: "fill", text: "Ada", pressEnter: false }, "#i");
  const button = await page("b.textContent");
  const typed = await page("i.value");
  await until("the page to rest again", async () => (await visibility()) === "hidden");
  console.log(`FIXTURE ${JSON.stringify({ late, click, fill, button, typed })}`);
  app.exit(0);
}).catch((err) => {
  console.error(err);
  app.exit(1);
});
