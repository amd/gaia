// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Let the page finish what it still owes the backend, such as a delete waiting
 * on its Undo, before the window closes and the backend is stopped. A request
 * sent while the page closes can reach a backend that is already gone.
 */

"use strict";

/** Longer than the backend waits on a busy database (5 s), so a slow delete still finishes. */
const SETTLE_TIMEOUT_MS = 8000;

/** `src/utils/beforeQuit.ts` defines it; other pages (the install screen) have none. */
const FINISH_SCRIPT = "window.gaiaFinishBeforeQuit ? window.gaiaFinishBeforeQuit() : []";

/**
 * @param {Electron.BrowserWindow|null} win
 * @param {{timeoutMs?: number}} [opts]
 * @returns {Promise<string[]>} What could not be finished, in words for the user. Never rejects.
 */
async function finishPageWork(win, { timeoutMs = SETTLE_TIMEOUT_MS } = {}) {
  if (!win || win.isDestroyed() || win.webContents.isCrashed()) return [];
  let timer = null;
  const deadline = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(`the window did not answer within ${timeoutMs / 1000} seconds`)), timeoutMs);
  });
  try {
    return await Promise.race([win.webContents.executeJavaScript(FINISH_SCRIPT), deadline]);
  } catch (err) {
    console.error("[quit-settle] The page could not finish its work:", err.message);
    return [`GAIA couldn't confirm that your last change was saved: ${err.message}. If you just deleted something, check that it is gone.`];
  } finally {
    clearTimeout(timer);
  }
}

module.exports = { finishPageWork, SETTLE_TIMEOUT_MS };
