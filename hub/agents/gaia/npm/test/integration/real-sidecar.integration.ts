// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * The npm launcher against the REAL flagship sidecar.
 *
 * `lifecycle.test.ts` proves the launcher's process handling against Node
 * surrogates. A surrogate cannot catch drift in the native sidecar's startup,
 * auth or health contract: a sidecar that never becomes healthy, or that
 * enforces the launcher's token differently, still satisfies every surrogate.
 *
 * This suite probes gaiacpp directly and through its compatibility launcher.
 * Set GAIA_GAIACPP_PATH to the engine. GAIA_REAL_SIDECAR_BINARY supplies the
 * frozen wrapper, or GAIA_REAL_SIDECAR_PYTHON runs the source wrapper on POSIX.
 *
 * Run locally with `npm run test:real-sidecar` after installing the agent into
 * a Python environment and pointing `GAIA_REAL_SIDECAR_PYTHON` at it.
 */

import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import fsp from "node:fs/promises";
import net from "node:net";
import os from "node:os";
import path from "node:path";

import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { HealthTimeoutError } from "../../src/errors.js";
import {
  API_VERSION,
  TOKEN_ENV_VAR,
  TOKEN_FILE_ENV_VAR,
  checkVersion,
  health,
  shutdown,
  spawnSidecar,
  waitForHealth,
  type Sidecar,
} from "../../src/lifecycle.js";

const SERVICE_NAME = "gaia-agent-gaia";
const STARTUP_TIMEOUT_MS = 90_000;
const SHUTDOWN_TIMEOUT_MS = 20_000;

const python = process.env.GAIA_REAL_SIDECAR_PYTHON?.trim();
const frozen = process.env.GAIA_REAL_SIDECAR_BINARY?.trim();

/**
 * The command and arguments the launcher would spawn. The frozen variant is a
 * real artifact; the source variant is `python -m gaiapy`, reached through a
 * shebang shim because `spawnSidecar` takes one executable path and appends
 * `--host`/`--port` to it.
 */
interface Entry {
  command: string;
  args: string[];
}

function configuredEntry(): Entry {
  if (frozen && python) {
    throw new Error(
      "set only one of GAIA_REAL_SIDECAR_BINARY (frozen artifact) and " +
        "GAIA_REAL_SIDECAR_PYTHON (source sidecar)",
    );
  }
  if (frozen) return { command: frozen, args: [] };
  if (python) return { command: python, args: ["-m", "gaiapy"] };
  throw new Error(
    "the real-sidecar suite needs a sidecar to test: set " +
      "GAIA_REAL_SIDECAR_PYTHON to a Python with gaiapy installed, or " +
      "GAIA_REAL_SIDECAR_BINARY to a frozen artifact",
  );
}

let tmp: string;
let entry: Entry;
/** What `spawnSidecar` gets: the frozen binary, or a shim for the module. */
let launcherBinary: string;

beforeAll(async () => {
  entry = configuredEntry();
  tmp = await fsp.mkdtemp(path.join(os.tmpdir(), "gaia-real-sidecar-"));
  if (entry.args.length === 0) {
    launcherBinary = entry.command;
    return;
  }
  if (process.platform === "win32") {
    throw new Error(
      "the source-sidecar variant needs the POSIX shim: Node refuses to " +
        "spawn a .cmd without a shell. Set GAIA_REAL_SIDECAR_BINARY instead.",
    );
  }
  launcherBinary = path.join(tmp, "gaia-agent");
  await fsp.writeFile(
    launcherBinary,
    '#!/bin/sh\nexec "$GAIA_REAL_SIDECAR_PYTHON" -m gaiapy "$@"\n',
    { mode: 0o755 },
  );
});

afterAll(async () => {
  if (tmp) await fsp.rm(tmp, { recursive: true, force: true });
});

/** A port that is free right now: bound, read, and released. */
async function freePort(): Promise<number> {
  const server = net.createServer();
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as net.AddressInfo;
  await new Promise((resolve) => server.close(resolve));
  return port;
}

function exited(child: ChildProcess): Promise<void> {
  return new Promise((resolve) => {
    if (child.exitCode !== null || child.signalCode !== null) resolve();
    else child.once("exit", () => resolve());
  });
}

interface RunResult {
  code: number | null;
  signal: NodeJS.Signals | null;
  stderr: string;
}

/** Wait for a directly spawned sidecar to exit, bounded by `timeoutMs`. */
function collect(child: ChildProcess, timeoutMs: number): Promise<RunResult> {
  return new Promise((resolve, reject) => {
    let stderr = "";
    const timer = setTimeout(() => {
      child.kill("SIGKILL");
      reject(
        new Error(
          `the sidecar did not exit within ${timeoutMs}ms; stderr so far:\n${stderr}`,
        ),
      );
    }, timeoutMs);
    child.stderr?.on("data", (chunk) => {
      stderr += String(chunk);
    });
    child.once("error", (e) => {
      clearTimeout(timer);
      reject(e);
    });
    child.once("exit", (code, signal) => {
      clearTimeout(timer);
      resolve({ code, signal, stderr });
    });
  });
}

/** Start the sidecar the way the published launcher does. */
async function startSidecar(binaryPath = launcherBinary): Promise<Sidecar> {
  const port = await freePort();
  return spawnSidecar({
    binaryPath,
    port,
    // Keep the agent's memory, sessions and logs out of the developer's home.
    env: { GAIA_HOME: path.join(tmp, "home") },
    autoCleanup: false,
  });
}

async function stop(sidecar: Sidecar): Promise<void> {
  await shutdown(sidecar, SHUTDOWN_TIMEOUT_MS);
  await exited(sidecar.child);
}

describe("the npm launcher against the real sidecar", () => {
  it.each(["native", "wrapper"])("starts %s, serves health and version, and shuts down", async (entry) => {
    const engine = process.env.GAIA_GAIACPP_PATH;
    if (!engine) throw new Error("Set GAIA_GAIACPP_PATH to the native engine being tested.");
    const sidecar = await startSidecar(entry === "native" ? engine : launcherBinary);
    try {
      await waitForHealth(sidecar.baseUrl, {
        timeoutMs: STARTUP_TIMEOUT_MS,
        intervalMs: 250,
      });

      // The launcher's contract probe accepts a same-major minor bump, so this
      // also pins the API version this package was built against.
      expect(await health(sidecar.baseUrl)).toMatchObject({
        status: "ok",
        service: SERVICE_NAME,
      });

      const info = await checkVersion(sidecar.baseUrl);
      expect(info.apiVersion).toBe(API_VERSION);
      expect(info.agentVersion).toMatch(/^\d+\.\d+\.\d+/);
      expect(info.capabilities).toMatchObject({
        turns_complete: true,
        end_session: true,
        workspace_folders: true,
        one_shot_fields: expect.arrayContaining(["time_limit", "no_web", "allowed_tools"]),
      });
      expect(info.harness_settings?.memory).toBeTypeOf("boolean");
      const probe = await fetch(`${sidecar.baseUrl}/v1/gaia/version`);
      expect(probe.status).toBe(200);
      expect(await probe.json()).toMatchObject({
        apiVersion: API_VERSION,
        version: info.agentVersion,
        agent: "gaia",
        capabilities: info.capabilities,
      });

      // Validate unsupported request shapes before a turn can reach a model.
      const query = async (options: object) => {
        const response = await fetch(`${sidecar.baseUrl}/v1/gaia/query`, {
          method: "POST",
          headers: {
            authorization: `Bearer ${sidecar.authToken}`,
            "content-type": "application/json",
          },
          body: JSON.stringify({ run_id: "check", query: "test", ...options }),
        });
        await response.body?.cancel();
        return response.status;
      };
      expect(await query({ turns: [] })).toBe(422);
      expect(await query({ context: [], provider: "unsupported" })).toBe(400);

      // The launcher mints the token and hands it over in an owner-only file;
      // the real sidecar only starts when it accepts that handoff.
      expect(fs.readFileSync(sidecar.tokenFile, "utf8")).toBe(sidecar.authToken);
      if (process.platform !== "win32") {
        expect(fs.statSync(sidecar.tokenFile).mode & 0o777).toBe(0o600);
      }
    } finally {
      await stop(sidecar);
    }

    // A clean shutdown releases both the process and the port, so the token
    // file must be gone and nothing may answer on the old address.
    expect(fs.existsSync(path.dirname(sidecar.tokenFile))).toBe(false);
    await expect(
      waitForHealth(sidecar.baseUrl, { timeoutMs: 1_000, intervalMs: 100 }),
    ).rejects.toBeInstanceOf(HealthTimeoutError);
  });

  it("rejects a missing or wrong bearer token and accepts the minted one", async () => {
    const sidecar = await startSidecar();
    try {
      await waitForHealth(sidecar.baseUrl, {
        timeoutMs: STARTUP_TIMEOUT_MS,
        intervalMs: 250,
      });

      // `/v1/gaia/version` is deliberately token-free, so probe the guarded
      // query surface instead: an empty body is a 4xx validation error once the
      // token is accepted, and 401 before that.
      const post = async (token?: string): Promise<number> => {
        const res = await fetch(`${sidecar.baseUrl}/v1/gaia/query`, {
          method: "POST",
          headers: {
            "content-type": "application/json",
            ...(token ? { authorization: `Bearer ${token}` } : {}),
          },
          body: "{}",
        });
        await res.arrayBuffer();
        return res.status;
      };

      expect(await post()).toBe(401);
      expect(await post("not-the-launcher-token")).toBe(401);

      const authed = await post(sidecar.authToken);
      expect(authed).not.toBe(401);
      expect(authed).toBeGreaterThanOrEqual(400);
      expect(authed).toBeLessThan(500);
    } finally {
      await stop(sidecar);
    }
  });

  it("refuses to start without a caller-auth token, naming the fix", async () => {
    const port = await freePort();
    const env: NodeJS.ProcessEnv = {
      ...process.env,
      GAIA_HOME: path.join(tmp, "home"),
    };
    // A developer's own shell may have opted out; the assertion is about the
    // default a launcher always runs under.
    delete env[TOKEN_ENV_VAR];
    delete env[TOKEN_FILE_ENV_VAR];
    delete env.GAIA_SIDECAR_ALLOW_NO_TOKEN;

    const child = spawn(
      entry.command,
      [...entry.args, "--host", "127.0.0.1", "--port", String(port)],
      { env, stdio: ["ignore", "pipe", "pipe"] },
    );
    const result = await collect(child, 60_000);

    expect(result.signal).toBeNull();
    expect(result.code).toBe(2);
    expect(result.stderr).toMatch(/refuses to start without a caller-auth token/);
    expect(result.stderr).toContain(TOKEN_FILE_ENV_VAR);
  });

  it("fails loudly when another process already holds the port", async () => {
    const incumbent = net.createServer();
    await new Promise<void>((resolve) => incumbent.listen(0, "127.0.0.1", resolve));
    const { port } = incumbent.address() as net.AddressInfo;

    const tokenFile = path.join(tmp, "token");
    await fsp.writeFile(tokenFile, "port-in-use-token", { mode: 0o600 });
    const env: NodeJS.ProcessEnv = {
      ...process.env,
      GAIA_HOME: path.join(tmp, "home"),
      [TOKEN_FILE_ENV_VAR]: tokenFile,
    };
    delete env[TOKEN_ENV_VAR];

    try {
      const child = spawn(
        entry.command,
        [...entry.args, "--host", "127.0.0.1", "--port", String(port)],
        { env, stdio: ["ignore", "pipe", "pipe"] },
      );
      const result = await collect(child, 60_000);

      expect(result.code).not.toBe(0);
      expect(result.stderr).toContain(`can't bind 127.0.0.1:${port}`);
      expect(result.stderr).toContain("pass a free --port");
    } finally {
      await new Promise((resolve) => incumbent.close(resolve));
    }
  });
});
