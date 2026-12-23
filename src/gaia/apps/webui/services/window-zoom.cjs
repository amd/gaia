// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Keeps the window at the zoom the person last used. Chromium stores a file://
 * page's zoom under its whole address, and GAIA's holds the backend's port, so
 * a new port would otherwise put the window back to normal size.
 */

const { ZOOM_MIN, ZOOM_MAX } = require("./window-keys.cjs");

/** A saved zoom level held to the range the keys allow, or null when it isn't a number. */
function usableZoomLevel(value) {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  return Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, value));
}

const withoutHash = (url) => url.split("#")[0];

/**
 * Restore the saved zoom on every page the window loads, and save each change.
 *
 * @param {Electron.BrowserWindow} win
 * @param {{getStore: () => ({zoomLevel: number, setZoomLevel: (level: number) => void} | null)}} deps
 *   `getStore` is asked each time: the tray is made after the window and goes before the app does.
 * @returns {{remember: () => void}} Call `remember` right after changing the zoom.
 */
function keepZoom(win, { getStore }) {
  const contents = win.webContents;
  let restoredOn = null;

  const remember = () => {
    const store = getStore();
    // A page that failed to load, or none yet, has a zoom nobody chose.
    if (!store || restoredOn === null || withoutHash(contents.getURL()) !== restoredOn) return;
    const level = usableZoomLevel(contents.getZoomLevel());
    if (level === null || level === store.zoomLevel) return;
    try {
      store.setZoomLevel(level);
    } catch (err) {
      console.error(`[main] The zoom will be forgotten when GAIA quits: ${err.message}`);
    }
  };

  const restore = () => {
    const store = getStore();
    if (!store) return;
    contents.setZoomLevel(store.zoomLevel);
    restoredOn = withoutHash(contents.getURL());
  };
  contents.on("did-navigate", restore);

  // A restarted backend's port is swapped into the address without loading the page again.
  contents.on("did-navigate-in-page", (_event, url, isMainFrame) => {
    if (isMainFrame && restoredOn !== null && withoutHash(url) !== restoredOn) restore();
  });

  // The macOS View menu zooms without telling anyone, so look before the zoom could be lost.
  contents.on("did-start-navigation", (details) => {
    if (details.isMainFrame && !details.isSameDocument) remember();
  });
  win.on("blur", remember);
  win.on("close", remember);

  return { remember };
}

module.exports = { keepZoom, usableZoomLevel };
