// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * GAIA reopens at the zoom last used (services/window-zoom.cjs). Chromium keeps
 * a file:// page's zoom by its whole address, which holds the backend's port.
 */

const { EventEmitter } = require("events");
const fs = require("fs");
const os = require("os");
const path = require("path");

const WEBUI = path.resolve(__dirname, "..", "..", "src", "gaia", "apps", "webui");
const PAGE = "file:///C:/GAIA/index.html?api=http%3A%2F%2F127.0.0.1%3A";

let home;
beforeEach(() => {
  home = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-zoom-"));
  jest.spyOn(os, "homedir").mockReturnValue(home);
  for (const level of ["log", "warn", "error"]) jest.spyOn(console, level).mockImplementation(() => {});
});
afterEach(() => {
  jest.restoreAllMocks();
  fs.rmSync(home, { recursive: true, force: true });
});

const configPath = () => path.join(home, ".gaia", "tray-config.json");
const saved = () => JSON.parse(fs.readFileSync(configPath(), "utf8"));
function writeConfig(config) {
  fs.mkdirSync(path.dirname(configPath()), { recursive: true });
  fs.writeFileSync(configPath(), JSON.stringify(config));
}

/** A window whose zoom is kept per full address, as Chromium keeps it for file:// pages. */
function fakeWindow() {
  const levels = new Map();
  const contents = new EventEmitter();
  let url = "";
  const zoomKey = () => url.split("#")[0];
  Object.assign(contents, {
    getURL: () => url,
    getZoomLevel: () => levels.get(zoomKey()) ?? 0,
    setZoomLevel: (level) => levels.set(zoomKey(), level),
    reload: () => contents.load(url),
    toggleDevTools: () => {},
    load(next, { fails = false } = {}) {
      contents.emit("did-start-navigation", { url: next, isMainFrame: true, isSameDocument: false });
      url = next;
      contents.emit(fails ? "did-fail-load" : "did-navigate");
    },
    /** What history.replaceState does: a new address on the page already shown. */
    swapAddress(next) {
      url = next;
      contents.emit("did-navigate-in-page", {}, next, true);
    },
    press(key) {
      const input = { type: "keyDown", key, control: true, meta: false, shift: false, alt: false };
      contents.emit("before-input-event", { preventDefault() {} }, input);
    },
  });
  return Object.assign(new EventEmitter(), { webContents: contents });
}

/** One run of the app: a fresh window, and the tray's settings read from disk again. */
function start(port) {
  let run;
  jest.isolateModules(() => {
    const TrayManager = require(path.join(WEBUI, "services", "tray-manager.cjs"));
    const { keepZoom } = require(path.join(WEBUI, "services", "window-zoom.cjs"));
    const { installWindowKeys } = require(path.join(WEBUI, "services", "window-keys.cjs"));
    const win = fakeWindow();
    const tray = new TrayManager(win, { reopenWindow: () => win });
    const zoom = keepZoom(win, { getStore: () => tray });
    installWindowKeys(win.webContents, { devTools: false, onZoom: zoom.remember });
    run = { win, contents: win.webContents, tray };
  });
  run.contents.load(PAGE + port);
  return run;
}

describe("the zoom last used", () => {
  test("comes back on the next start, on another port", () => {
    const first = start(5001);
    for (let i = 0; i < 3; i++) first.contents.press("=");
    expect(first.contents.getZoomLevel()).toBe(1.5);
    expect(start(5002).contents.getZoomLevel()).toBe(1.5);
  });

  test("Ctrl+0 is remembered as normal size", () => {
    const first = start(5001);
    first.contents.press("=");
    first.contents.press("0");
    expect(start(5002).contents.getZoomLevel()).toBe(0);
  });

  test("stays when the backend restarts on another port", () => {
    const { contents } = start(5001);
    contents.press("-");
    contents.load(PAGE + 5002);
    expect(contents.getZoomLevel()).toBe(-0.5);
  });

  test("stays, and is still saved, when a restarted backend's port is swapped into the address", () => {
    const { contents } = start(5001);
    contents.press("=");
    contents.press("=");
    contents.swapAddress(PAGE + 5002);
    expect(contents.getZoomLevel()).toBe(1);
    contents.press("=");
    expect(start(5003).contents.getZoomLevel()).toBe(1.5);
  });

  test("opening a chat doesn't undo a zoom set from the macOS View menu", () => {
    const { contents } = start(5001);
    contents.setZoomLevel(1);
    contents.swapAddress(`${PAGE}5001#chat`);
    expect(contents.getZoomLevel()).toBe(1);
  });

  test.each(["close", "blur"])("set from the macOS View menu is saved on %s", (event) => {
    const { win, contents } = start(5001);
    contents.setZoomLevel(1);
    win.emit(event);
    expect(start(5002).contents.getZoomLevel()).toBe(1);
  });

  test("set from the macOS View menu survives a new address", () => {
    const { contents } = start(5001);
    contents.setZoomLevel(1);
    contents.load(PAGE + 5002);
    expect(contents.getZoomLevel()).toBe(1);
  });

  test("isn't lost when a page fails to load, or before the first one does", () => {
    writeConfig({ window: { zoomLevel: 2 } });
    const { win, contents } = start(5001);
    contents.load("file:///C:/GAIA/missing.html", { fails: true });
    win.emit("blur");
    contents.load(PAGE + 5002);
    expect(contents.getZoomLevel()).toBe(2);
    expect(saved().window.zoomLevel).toBe(2);
  });

  test("opening a chat, which changes the address after #, leaves it alone", () => {
    const { contents } = start(5001);
    contents.press("=");
    contents.setZoomLevel(1);
    contents.emit("did-start-navigation", { isMainFrame: true, isSameDocument: true });
    expect(contents.getZoomLevel()).toBe(1);
  });

  test("a save that fails is logged, and the zoom still holds for this run", () => {
    const { contents, tray } = start(5001);
    jest.spyOn(tray, "_saveConfig").mockImplementation(() => {
      throw new Error("read-only");
    });
    contents.press("=");
    contents.load(PAGE + 5002);
    expect(contents.getZoomLevel()).toBe(0.5);
    expect(console.error).toHaveBeenCalledWith(expect.stringContaining("read-only"));
  });
});

describe("a saved zoom GAIA can't use", () => {
  test.each([["big"], [null], [{}], [[2]], [true]])("%j is ignored, and said so", (zoomLevel) => {
    writeConfig({ window: { zoomLevel } });
    expect(start(5001).contents.getZoomLevel()).toBe(0);
    expect(console.warn).toHaveBeenCalledWith(expect.stringContaining("zoomLevel"));
  });

  test.each([["wide"], [null], [[]]])("a window section of %j is ignored, and said so", (window) => {
    writeConfig({ window });
    expect(start(5001).contents.getZoomLevel()).toBe(0);
    expect(console.warn).toHaveBeenCalledWith(expect.stringContaining("window"));
  });

  test.each([
    [40, 5],
    [-40, -3],
  ])("%d is held to the range the keys allow", (zoomLevel, held) => {
    writeConfig({ window: { zoomLevel } });
    expect(start(5001).contents.getZoomLevel()).toBe(held);
  });

  test("leaves the other settings in the file alone", () => {
    writeConfig({ tray: { minimizeToTray: false }, window: { zoomLevel: "big" }, later: 1 });
    start(5001).contents.press("=");
    expect(saved()).toMatchObject({ tray: { minimizeToTray: false }, window: { zoomLevel: 0.5 }, later: 1 });
  });
});

test("main.cjs keeps the zoom of the app's only window, and of no pane page", () => {
  const main = fs.readFileSync(path.join(WEBUI, "main.cjs"), "utf8");
  expect(main.match(/new BrowserWindow\(/g)).toHaveLength(1);
  expect(main.match(/keepZoom\(/g)).toHaveLength(1);
  expect(main).toContain("keepZoom(mainWindow,");
  expect(main).toContain("onZoom: zoom.remember");
});
