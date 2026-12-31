// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Puts an unsent message on disk within a second or two of typing it. Chromium
 * holds localStorage writes in memory for longer, so a crash or power cut lost them.
 */

const FLUSH_AFTER_MS = 1000;
/** Sent by gaiaWindow.draftsChanged in preload.cjs. */
const DRAFTS_CHANGED = "drafts:changed";

/**
 * Write the window's storage to disk soon after the page saves a draft, at most once a second.
 *
 * @param {Electron.BrowserWindow} win
 */
function keepDrafts(win) {
  const contents = win.webContents;
  let timer = null;
  let again = false;

  const flush = () => {
    timer = null;
    if (contents.isDestroyed()) return;
    contents.session.flushStorageData();
    if (again) schedule();
    again = false;
  };
  const schedule = () => {
    timer = setTimeout(flush, FLUSH_AFTER_MS);
  };

  contents.on("ipc-message", (_event, channel) => {
    if (channel !== DRAFTS_CHANGED) return;
    if (timer) again = true;
    else schedule();
  });
  win.on("closed", () => clearTimeout(timer));
}

module.exports = { DRAFTS_CHANGED, FLUSH_AFTER_MS, keepDrafts };
