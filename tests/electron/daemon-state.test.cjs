// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** What the tray reads about GAIA's background service (services/daemon-state.cjs). */

const fs = require("fs");
const os = require("os");
const path = require("path");
const { readDaemonState } = require("../../src/gaia/apps/webui/services/daemon-state.cjs");

let dir;
let file;

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-2145-"));
  file = path.join(dir, "instance.json");
  jest.spyOn(console, "warn").mockImplementation(() => {});
});

afterEach(() => {
  jest.restoreAllMocks();
  fs.rmSync(dir, { recursive: true, force: true });
});

const record = () => fs.writeFileSync(file, JSON.stringify({ pid: 4242, port: 5123, token: "t0k" }));
const reply = (body, status = 200) => jest.fn(async () => ({ ok: status < 300, status, json: async () => body }));
const alive = () => true;

test("lists the running sidecars, asking with the daemon's own token", async () => {
  record();
  const fetchImpl = reply({
    agents: [
      { agent_id: "email", state: "running" },
      { agent_id: "gaia", state: "stopped" },
    ],
  });
  expect(await readDaemonState({ file, fetchImpl, isAlive: alive })).toEqual({ running: true, agents: ["email"] });
  expect(fetchImpl).toHaveBeenCalledWith(
    "http://127.0.0.1:5123/daemon/v1/agents",
    expect.objectContaining({ headers: { Authorization: "Bearer t0k" } })
  );
});

test.each([
  ["no record", () => {}, alive],
  ["a dead pid", record, () => false],
  ["an unreadable record", () => fs.writeFileSync(file, "{"), alive],
])("with %s it is not running, and nothing is asked", async (_name, seed, isAlive) => {
  seed();
  const fetchImpl = reply({ agents: [] });
  expect(await readDaemonState({ file, fetchImpl, isAlive })).toEqual({ running: false, agents: [] });
  expect(fetchImpl).not.toHaveBeenCalled();
});

test.each([
  ["refuses the connection", jest.fn(async () => Promise.reject(new Error("ECONNREFUSED")))],
  ["answers with an error", reply({ detail: "no" }, 401)],
])("a live daemon that %s is running with unknown agents", async (_name, fetchImpl) => {
  record();
  expect(await readDaemonState({ file, fetchImpl, isAlive: alive })).toEqual({ running: true, agents: null });
});
