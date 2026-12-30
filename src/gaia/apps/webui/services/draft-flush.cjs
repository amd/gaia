// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Puts an unsent message on disk within a second or two of typing it. Chromium
 * holds localStorage writes in memory for longer, so a crash or power cut lost them.
 */

const FLUSH_AFTER_MS = 1000;
const EDITS = new Set(["keyDown", "rawKeyDown", "char", "mouseUp", "touchEnd"]);

/**
 * Write the window's storage to disk soon after each edit, at most once a second.
 *
 * @param {Electron.BrowserWindow} win
 * @returns {() => void} Call it after an edit that sends the page no key or click.
 */
function keepDrafts(win) {
  const contents = win.webContents;
  let timer = null;
  let again = false;

  const flush = () => {
    timer = null;
    if (contents.isDestroyed()) return;
    contents.session.flushStorageData();
    // The page saves a moment after a key, which can be just after this write.
    if (again) schedule();
    again = false;
  };
  const schedule = () => {
    timer = setTimeout(flush, FLUSH_AFTER_MS);
  };

  const edited = () => {
    if (timer) again = true;
    else schedule();
  };

  contents.on("input-event", (_event, input) => {
    if (EDITS.has(input.type)) edited();
  });
  win.on("closed", () => clearTimeout(timer));
  return edited;
}

module.exports = { FLUSH_AFTER_MS, keepDrafts };
