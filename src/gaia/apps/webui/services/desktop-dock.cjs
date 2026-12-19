// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
"use strict";

// Keep the same renderer, chat, microphone and cancellation path throughout.
// Use the monitor's work area in DIPs, excluding the taskbar.
function restoredBounds(bounds, area) {
  // On wide monitors Chrome opens on the left. Only move the default
  // centered chat when it fits on the right without resizing it.
  const middle = area.x + area.width / 2;
  if (Math.abs(bounds.x + bounds.width / 2 - middle) > 1 ||
      Math.abs(bounds.y + bounds.height / 2 - area.y - area.height / 2) > 1 ||
      bounds.width + 32 > area.width / 2 || bounds.height > area.height) return bounds;
  return { ...bounds, x: area.x + area.width - bounds.width - 16 };
}

function desktopDock(win, screen) {
  let saved;
  function restore(beside = false) {
    if (!saved || win.isDestroyed()) return;
    const { bounds, minimum, maximized, pinned } = saved;
    saved = undefined;
    win.setAlwaysOnTop(pinned);
    win.setMinimumSize(...minimum);
    win.setBounds(beside === true && !maximized && !pinned && !win.isMinimized()
      ? restoredBounds(bounds, screen.getDisplayMatching(bounds).workArea) : bounds);
    if (maximized && !win.isMinimized()) win.maximize();
  }
  win.webContents.on("did-start-navigation", (_event, _url, sameDocument, mainFrame) => {
    if (mainFrame && !sameDocument) restore();
  });
  win.webContents.on("render-process-gone", restore);
  return (active, beside = false) => {
    if (!active) { restore(beside); return false; }
    if (saved) return true;
    if (!win.isVisible() || win.isMinimized() || win.isFullScreen()) return false;
    const area = screen.getDisplayMatching(win.getBounds()).workArea;
    const width = 360, height = 128, gap = 16;
    if (area.width < width + 2 * gap || area.height < height + 2 * gap) return false;
    saved = { bounds: win.getNormalBounds(), minimum: win.getMinimumSize(),
      maximized: win.isMaximized(), pinned: win.isAlwaysOnTop() };
    try {
      if (saved.maximized) win.unmaximize();
      win.setMinimumSize(width, height);
      win.setBounds({ width, height, x: area.x + area.width - width - gap,
        y: area.y + area.height - height - gap });
      win.setAlwaysOnTop(true);
      return true;
    } catch (err) {
      restore();
      throw err;
    }
  };
}
module.exports = { desktopDock };
