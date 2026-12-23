// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// One start of a real Electron window with the app's zoom keys and tray
// settings. PORT is the backend port in the page's address; KEYS are pressed
// with Ctrl, and a > swaps in the next port as a restarted backend does. Driven by tests/electron/zoom-electron.test.mjs.

const path = require("path");
const { pathToFileURL } = require("url");
const { app, BrowserWindow, WebContentsView } = require("electron");

const SERVICES = path.join(__dirname, "..", "..", "..", "src", "gaia", "apps", "webui", "services");
const TrayManager = require(path.join(SERVICES, "tray-manager.cjs"));
const { keepZoom } = require(path.join(SERVICES, "window-zoom.cjs"));
const { installWindowKeys } = require(path.join(SERVICES, "window-keys.cjs"));
const { PANE_PARTITION } = require(path.join(SERVICES, "browser-pane", "ipc.cjs"));

app.setPath("userData", process.env.USER_DATA);

app.whenReady().then(async () => {
  const win = new BrowserWindow({ show: false });
  const pane = new WebContentsView({ webPreferences: { partition: PANE_PARTITION } });
  win.contentView.addChildView(pane);
  const tray = new TrayManager(win, { reopenWindow: () => win });
  const zoom = keepZoom(win, { getStore: () => tray });
  installWindowKeys(win.webContents, { devTools: false, onZoom: zoom.remember });

  const page = pathToFileURL(path.join(__dirname, "zoom-page.html"));
  page.search = `api=http://127.0.0.1:${process.env.PORT}/api`;
  await win.loadURL(page.href);
  await pane.webContents.loadURL(page.href);
  const opened = win.webContents.getZoomLevel();
  for (const keyCode of process.env.KEYS || "") {
    if (keyCode === ">") {
      await win.webContents.executeJavaScript(
        `history.replaceState(null, "", location.href.replace(/:(\\d+)/, (_, port) => ":" + (Number(port) + 1)))`,
      );
      await new Promise((done) => setTimeout(done, 100));
      continue;
    }
    win.webContents.sendInputEvent({ type: "keyDown", keyCode, modifiers: ["control"] });
    await new Promise((done) => setTimeout(done, 100));
  }
  // The page's own measure, so a level that never reached the screen shows.
  const drawn = await win.webContents.executeJavaScript("outerWidth / innerWidth");
  const left = win.webContents.getZoomLevel();
  console.log(`FIXTURE ${JSON.stringify({ opened, left, drawn, pane: pane.webContents.getZoomLevel() })}`);
  app.quit();
}).catch((err) => {
  console.error(err);
  app.exit(1);
});
