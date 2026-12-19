// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
const { EventEmitter } = require("events");
const { desktopDock } = require("../../src/gaia/apps/webui/services/desktop-dock.cjs");

function fixture() {
  const normal = { x: -1234, y: 129, width: 920, height: 620 };
  const win = {
    webContents: new EventEmitter(), getNormalBounds: () => normal, getBounds: () => normal,
    isDestroyed: () => false, isVisible: () => true, isMinimized: () => false,
    isMaximized: () => true, isFullScreen: () => false, isAlwaysOnTop: () => false,
    getMinimumSize: () => [800, 520], setMinimumSize: jest.fn(), setBounds: jest.fn(),
    setAlwaysOnTop: jest.fn(), maximize: jest.fn(), unmaximize: jest.fn(),
  };
  const workArea = { x: -1440, y: 40, width: 1440, height: 860 };
  return { win, normal, dock: desktopDock(win, { getDisplayMatching: () => ({ workArea }) }) };
}

test("docks once on the same monitor above the taskbar and restores the normal and maximized layout", () => {
  const { win, normal, dock } = fixture();
  expect(dock(true)).toBe(true);
  dock(true);
  expect(win.unmaximize).toHaveBeenCalledTimes(1);
  expect(win.setBounds).toHaveBeenCalledWith({ x: -376, y: 756, width: 360, height: 128 });
  dock(false);
  dock(false);
  expect(win.setMinimumSize).toHaveBeenLastCalledWith(800, 520);
  expect(win.setBounds).toHaveBeenLastCalledWith(normal);
  expect(win.setAlwaysOnTop).toHaveBeenLastCalledWith(false);
  expect(win.maximize).toHaveBeenCalledTimes(1);
});

test("a renderer crash restores the window", () => {
  const { win, normal, dock } = fixture();
  dock(true);
  win.webContents.emit("render-process-gone");
  expect(win.setBounds).toHaveBeenLastCalledWith(normal);
});

test.each(["isFullScreen", "isMinimized"])("respects %s", (method) => {
  const { win, dock } = fixture();
  win[method] = () => true;
  expect(dock(true)).toBe(false);
  expect(win.setBounds).not.toHaveBeenCalled();
});
