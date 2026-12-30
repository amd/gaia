// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** An unsent message reaches the disk soon after it is typed (services/draft-flush.cjs). */

const { EventEmitter } = require("events");
const path = require("path");

const WEBUI = path.resolve(__dirname, "..", "..", "src", "gaia", "apps", "webui");
const { FLUSH_AFTER_MS, keepDrafts } = require(path.join(WEBUI, "services", "draft-flush.cjs"));

function open() {
  const flushStorageData = jest.fn();
  let gone = false;
  const win = Object.assign(new EventEmitter(), {
    webContents: Object.assign(new EventEmitter(), { session: { flushStorageData }, isDestroyed: () => gone }),
  });
  const edited = keepDrafts(win);
  return {
    edited,
    flushStorageData,
    input: (type) => win.webContents.emit("input-event", {}, { type }),
    close: () => { gone = true; win.emit("closed"); },
  };
}

beforeEach(() => jest.useFakeTimers());
afterEach(() => jest.useRealTimers());

test("one key is written a second later, and then nothing more", () => {
  const { flushStorageData, input } = open();
  input("keyDown");
  expect(flushStorageData).not.toHaveBeenCalled();
  jest.advanceTimersByTime(FLUSH_AFTER_MS * 10);
  expect(flushStorageData).toHaveBeenCalledTimes(1);
});

test("steady typing is written while it goes on, and once more after the last key", () => {
  const { flushStorageData, input } = open();
  for (let i = 0; i < 50; i++) { input("keyDown"); jest.advanceTimersByTime(100); }
  const during = flushStorageData.mock.calls.length;
  expect(during).toBeGreaterThanOrEqual(4);
  expect(during).toBeLessThanOrEqual(5);
  jest.advanceTimersByTime(FLUSH_AFTER_MS * 10);
  expect(flushStorageData.mock.calls.length).toBeGreaterThan(during);
  expect(flushStorageData.mock.calls.length).toBeLessThanOrEqual(during + 2);
});

test("an edit made from the right-click menu is written too", () => {
  const { flushStorageData, edited } = open();
  edited();
  jest.advanceTimersByTime(FLUSH_AFTER_MS * 10);
  expect(flushStorageData).toHaveBeenCalledTimes(1);
});

test("moving the mouse or scrolling writes nothing", () => {
  const { flushStorageData, input } = open();
  for (const type of ["mouseMove", "mouseWheel", "mouseEnter"]) input(type);
  jest.advanceTimersByTime(FLUSH_AFTER_MS * 10);
  expect(flushStorageData).not.toHaveBeenCalled();
});

test("a closed window is left alone", () => {
  const { flushStorageData, input, close } = open();
  input("keyDown");
  close();
  jest.advanceTimersByTime(FLUSH_AFTER_MS * 10);
  expect(flushStorageData).not.toHaveBeenCalled();
});
