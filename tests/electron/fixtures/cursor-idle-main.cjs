// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The agent's cursor on a real page: shown, hidden, shown again. EYES=missing
// starts without the drawn eyes, as an installed app does, so the cursor uses
// its simple ones. Driven by tests/electron/cursor-idle-electron.test.mjs.

const fs = require("fs");
const path = require("path");
const { app, BrowserWindow } = require("electron");

const PANE = path.join(__dirname, "..", "..", "..", "src", "gaia", "apps", "webui", "services", "browser-pane");
if (process.env.EYES === "missing") {
  const read = fs.readFileSync;
  fs.readFileSync = (file, ...rest) => {
    if (String(file).endsWith("gaia-eyes.png")) throw new Error("ENOENT");
    return read(file, ...rest);
  };
}
const { AgentCursor } = require(path.join(PANE, "cursor.cjs"));
const { TabCdp } = require(path.join(PANE, "cdp-session.cjs"));

const wait = (ms) => new Promise((done) => setTimeout(done, ms));

app.setPath("userData", process.env.USER_DATA);

app.whenReady().then(async () => {
  // Xvfb can leave an inactive window backgrounded with its first opacity
  // transition frozen. Keep the page rendering so only the cursor's own
  // display state can stop its animations.
  const win = new BrowserWindow({
    show: false, width: 500, height: 400,
    webPreferences: { backgroundThrottling: false },
  });
  await win.loadURL("data:text/html,<!doctype html><title>Page</title><h1>Page</h1>");
  win.showInactive();
  // Wait for a paint after showing the window before starting the first fade.
  await win.webContents.executeJavaScript(
    "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))",
  );
  const cdp = new TabCdp(win.webContents);
  // A CI machine may ask for reduced motion, which stills the cursor.
  await cdp.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "no-preference" }] });
  const cursor = new AgentCursor(cdp);

  const look = async () => {
    const { root } = await cdp.send("DOM.getDocument", { depth: -1, pierce: true });
    const html = root.children.find((n) => n.nodeName === "HTML");
    const host = html.children.find((n) => n.nodeName === "GAIA-AGENT-CURSOR");
    const { object } = await cdp.send("DOM.resolveNode", { backendNodeId: host.shadowRoots[0].backendNodeId });
    const { result } = await cdp.send("Runtime.callFunctionOn", {
      objectId: object.objectId,
      returnByValue: true,
      functionDeclaration: `function () {
        const looping = this.getAnimations().filter((a) => a.effect.getComputedTiming().iterations === Infinity);
        return { drawn: this.host.style.display !== "none", opacity: Number(getComputedStyle(this.querySelector(".cursor")).opacity), looping: looping.length };
      }`,
    });
    return result.value;
  };

  // The last look, once `done` holds or 5 s have passed.
  const lookUntil = async (done) => {
    let seen = await look();
    for (let i = 0; i < 50 && !done(seen); i += 1) {
      await wait(100);
      seen = await look();
    }
    return seen;
  };

  await cursor.setStatus("Reading", { eyes: "read" });
  const working = await lookUntil((s) => s.opacity === 1);
  await cursor.hide();
  const hidden = await lookUntil((s) => !s.drawn);
  await cursor.setStatus("Reading", { eyes: "read" });
  const again = await lookUntil((s) => s.opacity === 1);
  console.log(`FIXTURE ${JSON.stringify({ working, hidden, again })}`);
  app.exit(0);
}).catch((err) => {
  console.error(err);
  app.exit(1);
});
