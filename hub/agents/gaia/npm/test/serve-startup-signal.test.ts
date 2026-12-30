// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * Real signals against the real CLI: stopping `gaia serve` must stop the
 * detached agent too, whether or not it had become healthy yet.
 */

import { type ChildProcess, execFileSync, spawn } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";

import { API_VERSION } from "../src/lifecycle.js";

const pkgDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

let built: string;
let tmp: string;
let cli: ChildProcess | undefined;

function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

async function until(what: string, done: () => boolean): Promise<void> {
  const deadline = Date.now() + 10_000;
  while (!done()) {
    if (Date.now() > deadline) throw new Error(`timed out waiting for ${what}`);
    await new Promise((r) => setTimeout(r, 20));
  }
}

async function freePort(): Promise<number> {
  const server = net.createServer();
  await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
  const { port } = server.address() as net.AddressInfo;
  await new Promise((r) => server.close(r));
  return port;
}

const pidFile = (): string => path.join(tmp, "engine.pid");
const stoppedFile = (): string => path.join(tmp, "engine.sigterm");

/** Start the built CLI's `serve` against a stand-in engine. */
async function serve(healthy: boolean): Promise<{
  enginePid: number;
  stdout: () => string;
  exited: Promise<{ code: number | null; signal: NodeJS.Signals | null }>;
}> {
  const engine = path.join(tmp, "engine");
  fs.writeFileSync(
    `${engine}.mjs`,
    `import fs from "node:fs";
     import http from "node:http";
     process.on("SIGTERM", () => {
       fs.writeFileSync(${JSON.stringify(stoppedFile())}, "");
       process.exit(0);
     });
     const port = Number(process.argv[process.argv.indexOf("--port") + 1]);
     http.createServer((req, res) => {
       res.writeHead(${healthy ? 200 : 503}, { "content-type": "application/json" });
       res.end(JSON.stringify(req.url === "/version"
         ? { apiVersion: ${JSON.stringify(API_VERSION)}, agentVersion: "0" }
         : { status: "ok" }));
     }).listen(port, "127.0.0.1", () =>
       fs.writeFileSync(${JSON.stringify(pidFile())}, String(process.pid)));`,
  );
  fs.writeFileSync(engine, `#!/bin/sh\nexec "${process.execPath}" "${engine}.mjs" "$@"\n`, {
    mode: 0o755,
  });
  const port = await freePort();
  const child = spawn(
    process.execPath,
    [path.join(built, "dist", "cli.js"), "serve", "--port", String(port)],
    {
      env: {
        ...process.env,
        GAIA_HOME: tmp,
        HOME: tmp,
        TMPDIR: tmp,
        GAIA_GAIACPP_PATH: engine,
      },
      stdio: ["ignore", "pipe", "pipe"],
    },
  );
  cli = child;
  let out = "";
  let err = "";
  child.stdout.on("data", (d) => (out += String(d)));
  child.stderr.on("data", (d) => (err += String(d)));
  const exited = new Promise<{ code: number | null; signal: NodeJS.Signals | null }>((r) =>
    child.once("exit", (code, signal) => r({ code, signal })),
  );
  await until("the engine to start", () => {
    if (child.exitCode !== null) throw new Error(`serve exited early: ${err}`);
    return fs.existsSync(pidFile()) && fs.readFileSync(pidFile(), "utf8") !== "";
  });
  return { enginePid: Number(fs.readFileSync(pidFile(), "utf8")), stdout: () => out, exited };
}

const tokenDirs = (): string[] =>
  fs.readdirSync(tmp).filter((name) => name.startsWith("gaia-gaia-secret-"));

// Windows has no detached group or POSIX signals; Ctrl+C there reaches both.
describe.skipIf(process.platform === "win32")("stopping gaia serve", () => {
  beforeAll(() => {
    built = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-serve-build-"));
    for (const name of ["package.json", "binaries.lock.json"]) {
      fs.copyFileSync(path.join(pkgDir, name), path.join(built, name));
    }
    execFileSync(
      process.execPath,
      [
        path.join(pkgDir, "node_modules", "typescript", "bin", "tsc"),
        "-p",
        path.join(pkgDir, "tsconfig.json"),
        "--outDir",
        path.join(built, "dist"),
      ],
      { cwd: pkgDir },
    );
  }, 60_000);
  afterAll(() => fs.rmSync(built, { recursive: true, force: true }));

  beforeEach(() => {
    tmp = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-serve-signal-"));
  });
  afterEach(() => {
    cli?.kill("SIGKILL");
    cli = undefined;
    if (fs.existsSync(pidFile())) {
      const pid = Number(fs.readFileSync(pidFile(), "utf8"));
      if (pid > 0 && alive(pid)) process.kill(pid, "SIGKILL");
    }
    fs.rmSync(tmp, { recursive: true, force: true });
  });

  it.each(["SIGINT", "SIGTERM", "SIGHUP"] as const)(
    "%s before it is ready kills the agent and removes its token",
    async (sig) => {
      const { enginePid, exited } = await serve(false);
      expect(tokenDirs()).toHaveLength(1);
      cli!.kill(sig);
      expect(await exited).toEqual({ code: null, signal: sig });
      await until("the engine to die", () => !alive(enginePid));
      expect(tokenDirs()).toEqual([]);
    },
    30_000,
  );

  it("Ctrl+C once it is ready still stops the agent gracefully", async () => {
    const { enginePid, stdout, exited } = await serve(true);
    await until("serve to be ready", () => stdout().includes("Ctrl+C to stop"));
    cli!.kill("SIGINT");
    expect(await exited).toEqual({ code: 0, signal: null });
    expect(alive(enginePid)).toBe(false);
    expect(fs.existsSync(stoppedFile())).toBe(true);
    expect(tokenDirs()).toEqual([]);
  }, 30_000);
});
