// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Loaded into the main process with `-r`, before main.cjs. It keeps a run away
 * from a GAIA installed on the same PC, and records what would otherwise leave
 * the app, where no test can answer it: links, native dialogs, window focus.
 * What it records is on globalThis.desktopE2E.
 */

"use strict";

const { app, dialog, shell } = require("electron");

const userData = process.env.GAIA_DESKTOP_E2E_USER_DATA;
if (!userData) throw new Error("GAIA_DESKTOP_E2E_USER_DATA is not set: launch through desktop-e2e/harness.ts");
app.setPath("userData", userData);

// The lock is per userData folder: in the real one, a test would surface the user's own GAIA.
const requestLock = app.requestSingleInstanceLock.bind(app);
app.requestSingleInstanceLock = (...args) => {
  const now = app.getPath("userData");
  if (now !== userData) throw new Error(`userData is ${now}, not the test's ${userData}`);
  return requestLock(...args);
};

const seen = { links: [], dialogs: [], focused: 0 };
globalThis.desktopE2E = seen;

shell.openExternal = async (url) => {
  seen.links.push(url);
};
// Quitting during first-run checks asks first; a test that quits means it. Any
// other dialog gets its first button, which is GAIA's safe answer.
dialog.showMessageBox = async (...args) => {
  const { title, message, detail, buttons = [] } = args[args.length - 1];
  seen.dialogs.push({ title, message, detail });
  console.log(`[desktop-e2e] dialog "${title}": ${message} ${detail}`);
  return { response: Math.max(0, buttons.indexOf("Quit anyway")), checkboxChecked: false };
};
dialog.showErrorBox = (title, message) => {
  seen.dialogs.push({ title, message });
  console.log(`[desktop-e2e] error box "${title}": ${message}`);
};

app.on("browser-window-created", (_event, win) => {
  const focus = win.focus.bind(win);
  win.focus = () => {
    seen.focused += 1;
    // On a developer's PC a test window must not take the keyboard.
    if (process.env.CI) focus();
  };
  if (!process.env.CI) win.show = () => win.showInactive();
});

// electron-updater only runs unpackaged with a dev config. Read once the app
// has its own version, which the updater takes when it is first touched.
const devConfig = process.env.GAIA_DESKTOP_E2E_UPDATE_CONFIG;
if (devConfig) {
  app.once("ready", () => {
    const { autoUpdater } = require("electron-updater");
    autoUpdater.forceDevUpdateConfig = true;
    autoUpdater.updateConfigPath = devConfig;
  });
}
