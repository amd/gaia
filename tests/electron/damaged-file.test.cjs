// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A damaged chat list or settings file: read from the backend's exit, repaired with `gaia repair`. */

const { EventEmitter } = require("events");
const {
  DAMAGED_MARKER,
  damagedFileOf,
  parseDamagedFile,
  repairDamagedFile,
} = require("../../src/gaia/apps/webui/services/damaged-file.cjs");

const CHATS = { kind: "chats", path: "C:\\Users\\Zoë\\.gaia\\chat\\gaia_chat.db", reason: "database disk image is malformed" };
const line = (file) => `${DAMAGED_MARKER}${JSON.stringify(file)}`;

beforeEach(() => {
  jest.spyOn(console, "error").mockImplementation(() => {});
  jest.spyOn(console, "log").mockImplementation(() => {});
});
afterEach(() => jest.restoreAllMocks());

test("the damaged file is read from among the backend's other lines", () => {
  expect(parseDamagedFile(`Traceback\r\nError: damaged\r\n${line(CHATS)}\r\n`)).toEqual(CHATS);
});

test.each([
  ["an ordinary crash", "sqlite3.OperationalError: database is locked"],
  ["nothing", ""],
  ["a cut-off line", line(CHATS).slice(0, 40)],
  ["a kind this app can't repair", line({ ...CHATS, kind: "memory" })],
])("%s names no damaged file", (_what, stderr) => {
  expect(parseDamagedFile(stderr)).toBeNull();
});

test("the file is read once stderr has drained, not at the exit", async () => {
  const child = new EventEmitter();
  let stderr = "";
  const found = damagedFileOf(child, () => stderr);
  stderr = line(CHATS);
  child.emit("close", 65);
  await expect(found).resolves.toEqual(CHATS);
});

test("a pipe another program holds open doesn't keep the user waiting", async () => {
  await expect(damagedFileOf(new EventEmitter(), () => line(CHATS), 5)).resolves.toEqual(CHATS);
});

function fakeGaia({ code = 0, stdout = "", stderr = "", error = null }) {
  return jest.fn(() => {
    const child = new EventEmitter();
    for (const name of ["stdout", "stderr"]) {
      child[name] = new EventEmitter();
      child[name].setEncoding = () => child[name];
    }
    setImmediate(() => {
      if (error) return child.emit("error", error);
      child.stdout.emit("data", stdout);
      child.stderr.emit("data", stderr);
      return child.emit("close", code);
    });
    return child;
  });
}

test("the repair runs gaia repair and says where the old file went", async () => {
  const spawn = fakeGaia({ stdout: 'a log line\n{"kind":"chats","kept_at":"/home/u/old.db","chats":12,"messages":90}\n' });
  await expect(repairDamagedFile({ gaiaBin: "/app/gaia", kind: "chats", spawn })).resolves.toEqual({
    kind: "chats", keptAt: "/home/u/old.db", chats: 12, messages: 90,
  });
  expect(spawn).toHaveBeenCalledWith("/app/gaia", ["repair", "chats", "--json"], expect.objectContaining({ windowsHide: true }));
});

test("a failed repair rejects with gaia's own reason", async () => {
  const spawn = fakeGaia({ code: 1, stderr: "WARNING noise\nError: Could not set it aside: in use.\n" });
  await expect(repairDamagedFile({ gaiaBin: "gaia", kind: "chats", spawn })).rejects.toThrow(/^Could not set it aside: in use\.$/);
});

test("a gaia that can't run, or an unknown file, rejects", async () => {
  const spawn = fakeGaia({ error: new Error("ENOENT") });
  await expect(repairDamagedFile({ gaiaBin: "gaia", kind: "settings", spawn })).rejects.toThrow(/Could not run gaia: ENOENT/);
  const never = jest.fn();
  await expect(repairDamagedFile({ gaiaBin: "gaia", kind: "../x", spawn: never })).rejects.toThrow(/No damaged file/);
  expect(never).not.toHaveBeenCalled();
});
