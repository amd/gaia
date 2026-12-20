// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Quitting GAIA runs its cleanup (stop the agents and the backend) exactly
 * once, however many quits arrive, and never hangs the quit forever (#3498).
 * The last block pins how main.cjs uses it, since main.cjs can't be required
 * without launching Electron.
 */

"use strict";

const fs = require("fs");
const path = require("path");
const { EventEmitter } = require("events");

const {
  installQuitCleanup,
  CLEANUP_TIMEOUT_MS,
} = require("../../src/gaia/apps/webui/services/quit-cleanup.cjs");
const { installSafetyNet } = require("../../src/gaia/apps/webui/main-safety-net.cjs");

/** An app whose quit() emits will-quit the way Electron does. */
function fakeApp() {
  const app = new EventEmitter();
  app.exited = 0;
  app.quit = jest.fn(() => {
    let prevented = false;
    app.emit("will-quit", { preventDefault: () => (prevented = true) });
    if (!prevented) app.exited += 1;
  });
  return app;
}

const quietLogger = { log: () => {}, error: jest.fn() };

function deferred() {
  let resolve;
  const promise = new Promise((r) => (resolve = r));
  return { promise, resolve };
}

describe("installQuitCleanup", () => {
  test("holds the quit until cleanup finishes, then quits once", async () => {
    const app = fakeApp();
    const gate = deferred();
    const cleanup = jest.fn(() => gate.promise);
    const state = installQuitCleanup({ app, cleanup, logger: quietLogger });

    app.quit();
    expect(app.exited).toBe(0);
    gate.resolve();
    await state.running;
    expect(app.exited).toBe(1);
    expect(cleanup).toHaveBeenCalledTimes(1);
  });

  test("a second quit during cleanup does not run cleanup again or quit early", async () => {
    const app = fakeApp();
    const gate = deferred();
    const cleanup = jest.fn(() => gate.promise);
    const state = installQuitCleanup({ app, cleanup, logger: quietLogger });

    app.quit();
    app.quit();
    app.quit();
    await Promise.resolve();
    expect(cleanup).toHaveBeenCalledTimes(1);
    expect(app.exited).toBe(0);

    gate.resolve();
    await state.running;
    expect(app.exited).toBe(1);
  });

  test("a cleanup that hangs is abandoned after the timeout, loudly", async () => {
    jest.useFakeTimers();
    try {
      const app = fakeApp();
      const logger = { log: () => {}, error: jest.fn() };
      installQuitCleanup({ app, cleanup: () => new Promise(() => {}), timeoutMs: 1000, logger });

      app.quit();
      await jest.advanceTimersByTimeAsync(999);
      expect(app.exited).toBe(0);
      await jest.advanceTimersByTimeAsync(2);
      expect(app.exited).toBe(1);
      expect(logger.error.mock.calls[0][0]).toMatch(/did not finish within 1000 ms/);
    } finally {
      jest.useRealTimers();
    }
  });

  test("an instant cleanup still quits, though Electron ignores a re-quit in the same tick", async () => {
    // Electron is still unwinding the prevented will-quit until the next task.
    const app = new EventEmitter();
    app.exited = 0;
    let unwinding = false;
    app.quit = jest.fn(() => {
      if (unwinding) return;
      let prevented = false;
      unwinding = true;
      app.emit("will-quit", { preventDefault: () => (prevented = true) });
      setImmediate(() => (unwinding = false));
      if (!prevented) app.exited += 1;
    });
    const state = installQuitCleanup({ app, cleanup: async () => {}, logger: quietLogger });

    app.quit();
    await state.running;
    expect(app.exited).toBe(1);
  });

  test("a cleanup that throws is logged and the app still quits", async () => {
    const app = fakeApp();
    const logger = { log: () => {}, error: jest.fn() };
    const state = installQuitCleanup({
      app,
      cleanup: () => {
        throw new Error("tray already destroyed");
      },
      logger,
    });

    app.quit();
    await state.running;
    expect(app.exited).toBe(1);
    expect(String(logger.error.mock.calls[0][1])).toMatch(/tray already destroyed/);
  });

  test.each(["win32", "linux", "darwin"])(
    "the default timeout outlasts the slowest agent and backend stop on %s",
    (platform) => {
      // Agents and the backend stop side by side, so the slower one sets the bar.
      // Past the deadline the app quits with the agent's children still running.
      const AgentProcessManager = require("../../src/gaia/apps/webui/services/agent-process-manager.cjs");
      const { worstCaseKillMs } = require("../../src/gaia/apps/webui/services/process-tree.cjs");
      const portManager = require("../../src/gaia/apps/webui/services/port-manager.cjs");
      const backend = worstCaseKillMs({
        platform,
        graceMs: portManager.BACKEND_KILL_GRACE_MS,
        forceWaitMs: portManager.BACKEND_FORCE_WAIT_MS,
      });
      expect(AgentProcessManager.worstCaseStopMs(platform)).toBeLessThan(CLEANUP_TIMEOUT_MS);
      expect(backend).toBeLessThan(CLEANUP_TIMEOUT_MS);
    }
  );
});

describe("a fatal error quits through cleanup", () => {
  let tmpDir;
  let added;

  beforeEach(() => {
    tmpDir = fs.mkdtempSync(path.join(require("os").tmpdir(), "gaia-3498-"));
    added = [];
    const origOn = process.on.bind(process);
    jest.spyOn(process, "on").mockImplementation((event, handler) => {
      added.push({ event, handler });
      return origOn(event, handler);
    });
  });

  afterEach(() => {
    added.forEach(({ event, handler }) => process.removeListener(event, handler));
    jest.restoreAllMocks();
    jest.useRealTimers();
    fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  function setup({ exitGraceMs = 1000 } = {}) {
    jest.useFakeTimers();
    const app = fakeApp();
    app.isReady = () => true;
    const exitSpy = jest.spyOn(process, "exit").mockImplementation(() => {});
    const order = [];
    const gate = deferred();
    const state = installQuitCleanup({
      app,
      cleanup: () => {
        order.push("cleanup");
        return gate.promise;
      },
      timeoutMs: 60000,
      logger: quietLogger,
    });
    installSafetyNet({
      logPath: path.join(tmpDir, "main.log"),
      dialogModule: { showErrorBox: jest.fn(), showMessageBoxSync: jest.fn(() => 0) },
      appModule: app,
      homedirFn: () => tmpDir,
      beforeQuit: () => order.push("beforeQuit"),
      exitGraceMs,
    });
    return { app, exitSpy, order, gate, state };
  }

  test("runs the quit cleanup instead of exiting the process", async () => {
    const { app, exitSpy, order, gate, state } = setup();
    process.emit("uncaughtException", new Error("write EPIPE"));
    await jest.advanceTimersByTimeAsync(0);

    expect(order).toEqual(["beforeQuit", "cleanup"]);
    expect(exitSpy).not.toHaveBeenCalled();
    gate.resolve();
    // The re-quit waits a task (setImmediate), which fake timers hold until advanced.
    await jest.advanceTimersByTimeAsync(0);
    await state.running;
    expect(app.exited).toBe(1);
  });

  test("forces the exit if the cleanup never finishes", async () => {
    const { exitSpy } = setup({ exitGraceMs: 1000 });
    process.emit("uncaughtException", new Error("boom"));

    await jest.advanceTimersByTimeAsync(999);
    expect(exitSpy).not.toHaveBeenCalled();
    await jest.advanceTimersByTimeAsync(2);
    expect(exitSpy).toHaveBeenCalledWith(1);
  });

  test("a second fatal error during that cleanup neither exits nor starts another quit", async () => {
    const { app, exitSpy, order, gate, state } = setup();
    process.emit("uncaughtException", new Error("first"));
    process.emit("uncaughtException", new Error("EPIPE during cleanup"));
    process.emit("unhandledRejection", new Error("and another"));
    await jest.advanceTimersByTimeAsync(0);

    expect(order).toEqual(["beforeQuit", "cleanup"]);
    expect(app.quit).toHaveBeenCalledTimes(1);
    expect(exitSpy).not.toHaveBeenCalled();
    const log = fs.readFileSync(path.join(tmpDir, "main.log"), "utf8");
    expect(log).toMatch(/FATAL \(while already quitting\).*EPIPE during cleanup/);

    gate.resolve();
    // The re-quit waits a task (setImmediate), which fake timers hold until advanced.
    await jest.advanceTimersByTimeAsync(0);
    await state.running;
    expect(app.exited).toBe(1);
  });

  test("exits at once, with the reason logged, when app.quit() itself throws", () => {
    jest.useFakeTimers();
    const app = new EventEmitter();
    app.isReady = () => false;
    app.quit = () => {
      throw new Error("quit unavailable");
    };
    const exitSpy = jest.spyOn(process, "exit").mockImplementation(() => {});
    const logPath = path.join(tmpDir, "main.log");
    installSafetyNet({
      logPath,
      dialogModule: { showErrorBox: jest.fn(), showMessageBoxSync: jest.fn() },
      appModule: app,
      homedirFn: () => tmpDir,
    });

    process.emit("uncaughtException", new Error("early"));
    expect(exitSpy).toHaveBeenCalledWith(1);
    expect(fs.readFileSync(logPath, "utf8")).toMatch(/app\.quit\(\) failed.*quit unavailable/s);
  });
});

describe("main.cjs quit wiring", () => {
  const MAIN = fs.readFileSync(
    path.resolve(__dirname, "..", "..", "src", "gaia", "apps", "webui", "main.cjs"),
    "utf8"
  );

  test("will-quit cleanup goes through installQuitCleanup, not an ad-hoc handler", () => {
    expect(MAIN).toContain("installQuitCleanup({ app, cleanup })");
    expect(MAIN).not.toMatch(/app\.on\("will-quit"/);
  });

  test("a quit during startup waits for the backend spawn and stops it", () => {
    const body = MAIN.slice(MAIN.indexOf("async function cleanup()"));
    expect(body.indexOf("shutdownStarted = true")).toBeGreaterThan(-1);
    const awaitStart = body.indexOf("await backendStarting");
    const stop = body.indexOf("await stopBackendTree(proc)");
    expect(awaitStart).toBeGreaterThan(-1);
    expect(stop).toBeGreaterThan(awaitStart);
  });

  test("startup does not go on to load the app once a quit has begun", () => {
    const ready = MAIN.slice(MAIN.indexOf("app.whenReady().then(async () => {"));
    const start = ready.indexOf("backendProcess = await backendStarting;");
    const bail = ready.indexOf("if (shutdownStarted)", start);
    const load = ready.indexOf("if (!showingInstallScreen) await loadApp();");
    expect(start).toBeGreaterThan(-1);
    expect(bail).toBeGreaterThan(start);
    expect(load).toBeGreaterThan(bail);
  });

  test("the fatal quit skips the are-you-sure question", () => {
    expect(MAIN).toContain("shouldAsk: () => !fatalQuitting && (workCanBeLost() || busyTerminals() > 0)");
    expect(MAIN).toMatch(/beforeQuit: \(\) => \{\s*fatalQuitting = true;/);
  });
});
