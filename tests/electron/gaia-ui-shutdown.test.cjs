// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// gaia-ui once waited out its 3 s force-kill timer on every Ctrl+C, and
// crashed with a stack trace when its port was busy.

const path = require("path");
const { spawn } = require("child_process");

const CLI = path.join(__dirname, "../../src/gaia/apps/webui/bin/gaia-ui.cjs");
const { stopBackend, reportServeError } = require(CLI);

describe("gaia-ui on Ctrl+C", () => {
  test("exits as soon as the backend stops, not after the force-kill delay", async () => {
    const child = spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)"], {
      stdio: "ignore",
    });
    await new Promise((resolve) => child.once("spawn", resolve));
    const log = jest.spyOn(console, "log").mockImplementation(() => {});
    try {
      const started = Date.now();
      const code = await new Promise((resolve) => {
        stopBackend(child, resolve, 60000);
      });
      expect(code).toBe(0);
      expect(child.exitCode !== null || child.signalCode !== null).toBe(true);
      expect(Date.now() - started).toBeLessThan(10000);
    } finally {
      log.mockRestore();
      if (child.exitCode === null && child.signalCode === null) child.kill("SIGKILL");
    }
  }, 20000);

  test("exits at once when the backend is already gone", () => {
    const log = jest.spyOn(console, "log").mockImplementation(() => {});
    const exit = jest.fn();
    const kill = jest.fn();
    try {
      stopBackend({ exitCode: 1, signalCode: null, kill, once: jest.fn() }, exit, 60000);
      expect(exit).toHaveBeenCalledWith(0);
      expect(kill).not.toHaveBeenCalled();
    } finally {
      log.mockRestore();
    }
  });
});

describe("gaia-ui on a busy port", () => {
  test("says the port is taken and how to pick another, then exits 1", () => {
    const error = jest.spyOn(console, "error").mockImplementation(() => {});
    const exit = jest.fn();
    try {
      reportServeError(4200, Object.assign(new Error("listen EADDRINUSE"), { code: "EADDRINUSE" }), exit);
      expect(exit).toHaveBeenCalledWith(1);
      const said = error.mock.calls.map((c) => c.join(" ")).join("\n");
      expect(said).toContain("port 4200: another program is using it");
      expect(said).toContain("--port");
    } finally {
      error.mockRestore();
    }
  });
});
