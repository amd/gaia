// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * A slow backend is not a dead one (#11279): main.cjs's own health check and
 * wiring, the real monitor and the real supervisor, against real HTTP servers.
 * Time is scaled down 1000x, so 30 s checks take 30 ms.
 */

const fs = require("fs");
const http = require("http");
const path = require("path");
const vm = require("vm");

const WEBUI = path.join(__dirname, "..", "..", "src", "gaia", "apps", "webui");
const { createBackendHealthMonitor } = require(path.join(WEBUI, "services", "backend-health-monitor.cjs"));
const { createBackendSupervisor } = require(path.join(WEBUI, "services", "backend-supervisor.cjs"));

const main = fs.readFileSync(path.join(WEBUI, "main.cjs"), "utf8").replace(/\r\n/g, "\n");

/** main.cjs's text from `start` up to and including `end`. */
function slice(start, end) {
  const i = main.indexOf(start);
  expect(i).toBeGreaterThan(-1);
  return main.slice(i, main.indexOf(end, i) + end.length);
}

function constant(name) {
  const m = main.match(new RegExp(`^const ${name} = ([^;]+);`, "m"));
  expect(m).not.toBeNull();
  return vm.runInNewContext(m[1]);
}

const CHECK_MS = constant("BACKEND_HEALTH_CHECK_TIMEOUT");
const SCALE = 1000;
const cleanups = [];

afterEach(async () => {
  for (const fn of cleanups.splice(0)) await fn();
});

async function serve(onRequest) {
  const server = http.createServer(onRequest);
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const close = () =>
    new Promise((resolve) => {
      server.close(resolve);
      server.closeAllConnections();
    });
  cleanups.push(close);
  return { port: server.address().port, close };
}

function shell(port, { answerRunning = false } = {}) {
  let tick;
  const tray = { answerRunning };
  const restarts = [];
  const supervisor = createBackendSupervisor({
    start: () => new Promise(() => {}),
    onState: (s) => {
      if (s.status !== "running") restarts.push(s);
    },
    setTimer: () => ({}),
    clearTimer: () => {},
  });
  supervisor.running(port);
  const context = vm.createContext({
    console: { log() {}, warn() {}, error() {} },
    require,
    setTimeout,
    clearTimeout,
    healthCheckUrl: `http://127.0.0.1:${port}/api/health`,
    BACKEND_HEALTH_CHECK_TIMEOUT: CHECK_MS / SCALE,
    trayManager: tray,
    backendSupervisor: supervisor,
    backendHealthMonitor: null,
    createBackendHealthMonitor: (deps) =>
      createBackendHealthMonitor({
        ...deps,
        setIntervalFn: (fn) => {
          tick = fn;
          return {};
        },
        clearIntervalFn: () => {
          tick = null;
        },
      }),
  });
  vm.runInContext(
    `${slice("function checkBackendHealth(", "\n}\n")}\n${slice("backendHealthMonitor = createBackendHealthMonitor({", "\n});\n")}`,
    context
  );
  context.backendHealthMonitor.start();
  cleanups.push(() => context.backendHealthMonitor.stop());
  /** Run checks until `n` have finished or a restart was asked for. */
  const poll = async (n) => {
    for (let i = 0; i < n && !restarts.length; i++) {
      tick();
      await new Promise((r) => setTimeout(r, CHECK_MS / SCALE + 15));
    }
    return restarts.length > 0;
  };
  return { poll, restarts, supervisor, tray };
}

const silent = () => {};

test("a backend that answers seconds late is healthy", async () => {
  // 20 s in real time, ten times the old limit.
  const { port } = await serve((_req, res) => setTimeout(() => res.end("{}"), 20000 / SCALE));
  expect(await shell(port).poll(12)).toBe(false);
});

test("a live backend that stalls for minutes, then answers, keeps running", async () => {
  let stalled = true;
  const { port } = await serve((_req, res) => {
    if (!stalled) res.end("{}");
  });
  const h = shell(port);
  expect(await h.poll(9)).toBe(false);
  stalled = false;
  expect(await h.poll(1)).toBe(false);
  // The answer wiped the count: the next stall starts from zero.
  stalled = true;
  expect(await h.poll(9)).toBe(false);
});

test("one that never answers is restarted, after about 5 minutes", async () => {
  const { port } = await serve(silent);
  const h = shell(port);
  expect(await h.poll(10)).toBe(true);
  expect(h.restarts[0].lastError).toMatch(/failed 10 consecutive times: Health endpoint did not answer/);
  expect((10 * CHECK_MS) / 60000).toBe(5);
});

test("while an answer is being written it gets three times as long", async () => {
  const { port } = await serve(silent);
  const h = shell(port, { answerRunning: true });
  expect(await h.poll(1)).toBe(false);
  // The window can lose sight of the answer during the stall; it still counts.
  h.tray.answerRunning = false;
  expect(await h.poll(28)).toBe(false);
  expect(await h.poll(1)).toBe(true);
});

test("a refused connection is recovered within three checks, even mid-answer", async () => {
  const { port, close } = await serve(silent);
  await close();
  const h = shell(port, { answerRunning: true });
  expect(await h.poll(2)).toBe(false);
  expect(await h.poll(1)).toBe(true);
});

test("one that hangs and is then stopped from outside is recovered promptly", async () => {
  const { port, close } = await serve(silent);
  const h = shell(port);
  expect(await h.poll(2)).toBe(false);
  await close();
  expect(await h.poll(3)).toBe(true);
});

test("a backend that exited is restarted at once, with no health check", async () => {
  const { port } = await serve(silent);
  const h = shell(port, { answerRunning: true });
  h.supervisor.crashed({ code: 1, signal: null });
  expect(h.restarts[0].status).toBe("restarting");
});

describe("starting on a slow PC", () => {
  function waiter(port, checkMs) {
    return vm.runInNewContext(
      `${slice("async function waitForBackend(", "\n}\n")}\n${slice("function checkBackendHealth(", "\n}\n")}\nwaitForBackend`,
      {
        require,
        setTimeout,
        clearTimeout,
        healthCheckUrl: `http://127.0.0.1:${port}/api/health`,
        BACKEND_HEALTH_CHECK_TIMEOUT: checkMs,
      }
    );
  }

  test("a first answer that takes longer than 2 s counts", async () => {
    const { port } = await serve((_req, res) => setTimeout(() => res.end("{}"), 2500));
    await expect(waiter(port, CHECK_MS)(10000)).resolves.toBe(true);
  });

  test("a check never outlasts the wait it belongs to", async () => {
    const { port } = await serve(silent);
    const began = Date.now();
    await expect(waiter(port, CHECK_MS)(300)).resolves.toBe(false);
    expect(Date.now() - began).toBeLessThan(5000);
  });

  test("a restart gets as long to answer as the first start", () => {
    expect(constant("RESTART_TIMEOUT")).toBeGreaterThanOrEqual(constant("STARTUP_TIMEOUT") * 10);
  });
});

test("one that starts but never answers uses up its tries, however long each takes", async () => {
  const restartTimeout = constant("RESTART_TIMEOUT");
  let clock = 1_000_000;
  let retry = null;
  let starts = 0;
  const onStopped = jest.fn();
  const supervisor = createBackendSupervisor({
    start: async () => {
      starts += 1;
      clock += restartTimeout;
      throw new Error("The backend did not answer in time.");
    },
    onState: () => {},
    onStopped,
    now: () => clock,
    setTimer: (fn, ms) => {
      retry = { fn, ms };
      return retry;
    },
    clearTimer: () => {},
  });
  supervisor.running(4200);
  supervisor.healthFailed(new Error("no answer"));
  for (let i = 0; i < 6 && retry; i++) {
    const { fn, ms } = retry;
    retry = null;
    clock += ms;
    fn();
    await new Promise(setImmediate);
  }

  expect(starts).toBe(3);
  expect(supervisor.getState().status).toBe("stopped");
  expect(onStopped).toHaveBeenCalledTimes(1);
});
