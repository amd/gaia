// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** An unsent message reaches the disk soon after the page saves it (services/draft-flush.cjs). */

const { EventEmitter } = require("events");
const fs = require("fs");
const path = require("path");

const WEBUI = path.resolve(__dirname, "..", "..", "src", "gaia", "apps", "webui");
const { DRAFTS_CHANGED, FLUSH_AFTER_MS, keepDrafts } = require(path.join(WEBUI, "services", "draft-flush.cjs"));

function open() {
  const flushStorageData = jest.fn();
  let gone = false;
  const win = Object.assign(new EventEmitter(), {
    webContents: Object.assign(new EventEmitter(), { session: { flushStorageData }, isDestroyed: () => gone }),
  });
  keepDrafts(win);
  return {
    flushStorageData,
    save: (channel = DRAFTS_CHANGED) => win.webContents.emit("ipc-message", {}, channel),
    close: () => { gone = true; win.emit("closed"); },
  };
}

beforeEach(() => jest.useFakeTimers());
afterEach(() => jest.useRealTimers());

test("one change is written a second later, and then nothing more", () => {
  const { flushStorageData, save } = open();
  save();
  expect(flushStorageData).not.toHaveBeenCalled();
  jest.advanceTimersByTime(FLUSH_AFTER_MS * 10);
  expect(flushStorageData).toHaveBeenCalledTimes(1);
});

test("steady typing is written while it goes on, and once more after the last change", () => {
  const { flushStorageData, save } = open();
  for (let i = 0; i < 50; i++) { save(); jest.advanceTimersByTime(100); }
  const during = flushStorageData.mock.calls.length;
  expect(during).toBeGreaterThanOrEqual(4);
  expect(during).toBeLessThanOrEqual(5);
  jest.advanceTimersByTime(FLUSH_AFTER_MS * 10);
  expect(flushStorageData.mock.calls.length).toBeGreaterThan(during);
  expect(flushStorageData.mock.calls.length).toBeLessThanOrEqual(during + 2);
});

test("other messages from the page write nothing", () => {
  const { flushStorageData, save } = open();
  save("pane:set-bounds");
  jest.advanceTimersByTime(FLUSH_AFTER_MS * 10);
  expect(flushStorageData).not.toHaveBeenCalled();
});

test("a closed window is left alone", () => {
  const { flushStorageData, save, close } = open();
  save();
  close();
  jest.advanceTimersByTime(FLUSH_AFTER_MS * 10);
  expect(flushStorageData).not.toHaveBeenCalled();
});

test("the page's message and the window that hears it are both connected", () => {
  const read = (name) => fs.readFileSync(path.join(WEBUI, name), "utf8");
  expect(read("preload.cjs")).toContain(`ipcRenderer.send("${DRAFTS_CHANGED}")`);
  expect(read("main.cjs")).toContain("keepDrafts(mainWindow);");
});
