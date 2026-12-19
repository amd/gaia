// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * GAIA Agent UI — turning computer use on, which only a person may do.
 *
 * The renderer invokes `computer-use:raise` with a level. This process asks in
 * a native dialog, and only a click on "Turn On" there saves the level in the
 * Windows credential store, where GAIA's backend and agent read it
 * (src/gaia/computer/store.py). The backend's HTTP API has no route that
 * raises the level: the agent's shell can reach that API, and it cannot click
 * this dialog. The web build has no preload, so a browser tab has no route here.
 *
 * Turning it off or lowering it needs no dialog and goes through the backend
 * (POST /api/computer-use/lower).
 */

"use strict";

const path = require("path");
const { execFile } = require("child_process");
const { BrowserWindow, dialog, ipcMain } = require("electron");
const { backendJson } = require("./quit-guard.cjs");

const RAISE_CHANNEL = "computer-use:raise";

/** The credential python-keyring reads: target, user name, and the level as the secret. */
const CREDENTIAL_TARGET = "gaia-computer-use";
const CREDENTIAL_USER = "level";

const LOCK_ENV = "GAIA_COMPUTER_USE";
const LOCKED_VALUES = new Set(["off", "0", "false", "no", "disabled", "never", "none", "locked"]);
const BACKEND_ENV = "GAIA_COMPUTER_BACKEND";

/** What each level lets GAIA do, as the dialog says it. */
const LEVELS = Object.freeze({
  system: {
    message: "Let GAIA change this PC's settings?",
    detail:
      "GAIA will be able to change this PC's settings (such as dark mode, volume and the wallpaper), " +
      "its windows, apps, devices and media. It cannot see or press anything inside an app's window.",
  },
  apps: {
    message: "Let GAIA control this PC and the apps you allow?",
    detail:
      "GAIA will be able to change this PC's settings, windows, apps, devices and media, and also read " +
      "and press the controls inside the windows of apps you allow, one app at a time.",
  },
});
const ALWAYS =
  "This stays on for every GAIA chat on this PC until you turn it off in Settings. " +
  "GAIA still asks you before anything that can't be undone.";

/** Why the backend says computer use cannot be turned on, in the dialog-less error's words. */
const UNAVAILABLE = Object.freeze({
  unsupported: "Computer use is available on Windows only.",
  locked: `Computer use is locked off on this PC by ${LOCK_ENV}.`,
  agent: "The agent GAIA is set to run has no computer use.",
  compact_model: "The chat model is too small for computer use.",
});

function refusal(code, message) {
  const error = new Error(message);
  error.code = code;
  return error;
}

function cmdkeyPath(env = process.env) {
  return path.win32.join(env.SystemRoot || env.windir || "C:\\Windows", "System32", "cmdkey.exe");
}

/** Save `level` as the credential the backend reads. Rejects when Windows refuses. */
function writeLevel(level, { run = execFile, env = process.env } = {}) {
  const args = [`/generic:${CREDENTIAL_TARGET}`, `/user:${CREDENTIAL_USER}`, `/pass:${level}`];
  return new Promise((resolve, reject) => {
    run(cmdkeyPath(env), args, { windowsHide: true, timeout: 15000 }, (err, stdout, stderr) => {
      if (!err) return resolve();
      const said = String(stderr || stdout || err.message).trim();
      reject(
        refusal(
          "save_failed",
          `Windows could not save the computer-use level in its credential store: ${said}. Nothing changed.`
        )
      );
    });
  });
}

/**
 * @param {{getPort: () => number|null, platform?: string, env?: object, fetchState?: Function,
 *   write?: (level: string) => Promise<void>}} deps
 */
function createComputerUse({
  getPort,
  platform = process.platform,
  env = process.env,
  fetchState = (port) => backendJson(port, "/api/computer-use"),
  write = (level) => writeLevel(level, { env }),
}) {
  let asking = false;

  /** Ask the person, then save. Resolves true when saved, false when they said no. */
  async function raise(event, level) {
    if (typeof level !== "string" || !Object.hasOwn(LEVELS, level)) {
      throw refusal("invalid", `Computer use can be turned on at 'system' or 'apps', not ${JSON.stringify(level)}.`);
    }
    const owner = BrowserWindow.fromWebContents(event.sender);
    // A page inside the browser pane is not the app.
    if (!owner || owner.webContents !== event.sender) {
      throw refusal("not_the_app", "Only GAIA's own window can ask to turn computer use on.");
    }
    if (platform !== "win32") throw refusal("unsupported", UNAVAILABLE.unsupported);
    if (LOCKED_VALUES.has(String(env[LOCK_ENV] || "").trim().toLowerCase())) {
      throw refusal("locked", UNAVAILABLE.locked);
    }
    if (String(env[BACKEND_ENV] || "").trim().toLowerCase() === "sim") {
      throw refusal("simulated", `This GAIA drives a simulated PC (${BACKEND_ENV}=sim), whose level is not saved.`);
    }
    if (asking) throw refusal("already_asking", "GAIA is already asking about computer use.");
    asking = true;
    try {
      const state = await fetchState(getPort());
      if (state.unavailable) {
        throw refusal(state.unavailable, UNAVAILABLE[state.unavailable] || "Computer use is not available here.");
      }
      if (state.busy) {
        throw refusal("busy", "GAIA is answering in a chat. Let it finish or stop it, then turn computer use on.");
      }
      const { response } = await dialog.showMessageBox(owner, {
        type: "warning",
        title: "Computer use",
        message: LEVELS[level].message,
        detail: `${LEVELS[level].detail}\n\n${ALWAYS}`,
        buttons: ["Cancel", "Turn On"],
        defaultId: 0,
        cancelId: 0,
        noLink: true,
      });
      if (response !== 1) return false;
      await write(level);
      return true;
    } finally {
      asking = false;
    }
  }

  return { raise };
}

function registerIpcHandlers(deps) {
  const service = createComputerUse(deps);
  // Electron drops an error's own fields on the way to the renderer, so the code rides in the result.
  ipcMain.handle(RAISE_CHANNEL, async (event, level) => {
    try {
      return { saved: await service.raise(event, level) };
    } catch (err) {
      if (!err.code) throw err;
      return { saved: false, refused: err.code, message: err.message };
    }
  });
  return service;
}

module.exports = {
  CREDENTIAL_TARGET,
  CREDENTIAL_USER,
  LEVELS,
  RAISE_CHANNEL,
  cmdkeyPath,
  createComputerUse,
  registerIpcHandlers,
  writeLevel,
};
