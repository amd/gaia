// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * GAIA Agent UI: a picture of GAIA's own window, for Send feedback.
 *
 * The renderer asks before its dialog opens and gets a JPEG data URL, kept in
 * memory only. Pages in the browser pane are separate views, so they are not in it;
 * the still of one that GAIA draws under a dialog is hidden while the picture is taken.
 */

"use strict";

const { ipcMain } = require("electron");

const CAPTURE_CHANNEL = "feedback:capture-window";
/** What the dialog accepts for one image (src/utils/feedbackImages.ts). */
const MAX_BYTES = 700_000;
const MAX_EDGE = 2000;
/** The still of a web page (src/components/browser-pane/BrowserPane.tsx). */
const HIDE_PAGE_STILL = ".bp-frozen { visibility: hidden !important; }";
const PAINT_WAIT_MS = 1000;

/** Resolves once the page has drawn its current styles; throws if it doesn't in time. */
async function painted(webContents) {
  let timer;
  try {
    await Promise.race([
      // The second frame starts only after the first is drawn.
      webContents.executeJavaScript("new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))"),
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error("GAIA's window did not redraw in time for its picture.")), PAINT_WAIT_MS);
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

/** The window's picture without any web page in it. */
async function captureWithoutPages(webContents) {
  const hidden = await webContents.insertCSS(HIDE_PAGE_STILL);
  try {
    await painted(webContents);
    return await webContents.capturePage();
  } finally {
    // A page that closed or reloaded meanwhile took the style with it.
    if (!webContents.isDestroyed()) await webContents.removeInsertedCSS(hidden);
  }
}

/**
 * @param {object} deps
 * @param {() => object|null} deps.getWindow  The app window, or null when there is none.
 */
function registerIpcHandlers({ getWindow }) {
  ipcMain.handle(CAPTURE_CHANNEL, async (event) => {
    const window = getWindow();
    if (!window || window.isDestroyed() || event.sender !== window.webContents) {
      throw new Error("Only GAIA's own window can ask for a picture of itself.");
    }
    if (event.senderFrame && event.senderFrame.parent) {
      throw new Error("A page inside GAIA's window can't ask for a picture of it.");
    }
    let image = await captureWithoutPages(window.webContents);
    if (image.isEmpty()) {
      throw new Error("GAIA's window has nothing on screen to capture.");
    }
    const { width, height } = image.getSize();
    if (Math.max(width, height) > MAX_EDGE) {
      image = image.resize(width >= height ? { width: MAX_EDGE } : { height: MAX_EDGE });
    }
    for (const quality of [88, 70, 50, 30]) {
      const jpeg = image.toJPEG(quality);
      if (jpeg.length <= MAX_BYTES) return `data:image/jpeg;base64,${jpeg.toString("base64")}`;
    }
    throw new Error("The picture of GAIA's window is too big to send.");
  });
}

module.exports = { CAPTURE_CHANNEL, HIDE_PAGE_STILL, MAX_BYTES, PAINT_WAIT_MS, registerIpcHandlers };
