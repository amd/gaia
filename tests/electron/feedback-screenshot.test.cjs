// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** GAIA's own window as a picture for Send feedback (services/feedback-screenshot.cjs). */

"use strict";

const fs = require("fs");
const path = require("path");

const { ipcMain } = require("electron"); // mocked via moduleNameMapper

const WEBUI = path.resolve(__dirname, "..", "..", "src", "gaia", "apps", "webui");
const { CAPTURE_CHANNEL, HIDE_PAGE_STILL, MAX_BYTES, PAINT_WAIT_MS, registerIpcHandlers } = require(path.join(WEBUI, "services", "feedback-screenshot.cjs"));

function picture({ width = 1200, height = 800, bytes = () => 10, empty = false } = {}) {
  const image = {
    isEmpty: () => empty,
    getSize: () => ({ width, height }),
    toJPEG: jest.fn((quality) => Buffer.alloc(bytes(quality), 1)),
  };
  image.resize = jest.fn(() => image);
  return image;
}

let window;
let image;
let handler;
/** What the window was asked to do, in order. */
let steps;

beforeEach(() => {
  image = picture();
  steps = [];
  const step = (name, result) => jest.fn(async () => { steps.push(name); return result?.(); });
  window = {
    isDestroyed: () => false,
    webContents: {
      isDestroyed: () => false,
      insertCSS: step("hide", () => "css-1"),
      executeJavaScript: step("paint"),
      capturePage: step("capture", () => image),
      removeInsertedCSS: step("show"),
    },
  };
  const handle = jest.spyOn(ipcMain, "handle");
  registerIpcHandlers({ getWindow: () => window });
  handler = handle.mock.calls.find(([channel]) => channel === CAPTURE_CHANNEL)[1];
  handle.mockRestore();
});

afterEach(() => ipcMain.removeHandler(CAPTURE_CHANNEL));

const ask = (event = {}) => handler({ sender: window.webContents, senderFrame: { parent: null }, ...event });

test("captures only its own page and returns a JPEG in memory", async () => {
  await expect(ask()).resolves.toBe(`data:image/jpeg;base64,${Buffer.alloc(10, 1).toString("base64")}`);
  expect(window.webContents.capturePage).toHaveBeenCalledTimes(1);
  expect(image.resize).not.toHaveBeenCalled();
});

test("refuses a browser pane page, a frame inside the window, and a closed window", async () => {
  await expect(ask({ sender: {} })).rejects.toThrow(/own window/);
  await expect(ask({ senderFrame: { parent: {} } })).rejects.toThrow(/page inside/);
  const { webContents } = window;
  window = null;
  await expect(handler({ sender: webContents })).rejects.toThrow(/own window/);
  expect(webContents.capturePage).not.toHaveBeenCalled();
});

test("hides the still of a web page until the picture is taken", async () => {
  await ask();
  expect(steps).toEqual(["hide", "paint", "capture", "show"]);
  expect(window.webContents.insertCSS).toHaveBeenCalledWith(HIDE_PAGE_STILL);
  expect(window.webContents.removeInsertedCSS).toHaveBeenCalledWith("css-1");
  const pane = fs.readFileSync(path.join(WEBUI, "src", "components", "browser-pane", "BrowserPane.tsx"), "utf8");
  expect(pane).toContain(`className="${HIDE_PAGE_STILL.match(/^\.([\w-]+)/)[1]}"`);
});

test("shows the still again when the capture fails", async () => {
  window.webContents.capturePage.mockRejectedValueOnce(new Error("no surface"));
  await expect(ask()).rejects.toThrow("no surface");
  expect(steps).toEqual(["hide", "paint", "show"]);
});

test("takes no picture when the window never redraws, and shows the still again", async () => {
  jest.useFakeTimers();
  try {
    window.webContents.executeJavaScript.mockReturnValueOnce(new Promise(() => {}));
    const refused = expect(ask()).rejects.toThrow(/did not redraw/);
    await jest.advanceTimersByTimeAsync(PAINT_WAIT_MS);
    await refused;
    expect(steps).toEqual(["hide", "show"]);
  } finally {
    jest.useRealTimers();
  }
});

test("shrinks a large window, then lowers the quality until it fits", async () => {
  image = picture({ width: 3840, height: 2160, bytes: (quality) => (quality > 70 ? MAX_BYTES + 1 : 20) });
  await ask();
  expect(image.resize).toHaveBeenCalledWith({ width: 2000 });
  expect(image.toJPEG.mock.calls.map(([q]) => q)).toEqual([88, 70]);
});

test("says when there is nothing to capture or it stays too big", async () => {
  image = picture({ empty: true });
  await expect(ask()).rejects.toThrow(/nothing on screen/);
  image = picture({ bytes: () => MAX_BYTES + 1 });
  await expect(ask()).rejects.toThrow(/too big/);
});

test("the app's page asks on that channel, and main.cjs answers it for the app window", () => {
  const read = (file) => fs.readFileSync(path.join(WEBUI, file), "utf8");
  expect(read("preload.cjs")).toContain(`ipcRenderer.invoke("${CAPTURE_CHANNEL}")`);
  expect(read("main.cjs")).toContain("feedbackScreenshot.registerIpcHandlers({ getWindow: () => mainWindow });");
});
