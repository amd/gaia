// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * `gaia serve` must not report a clean exit when Ctrl+C fails to stop the
 * sidecar: the port stays bound, so the next `serve` would fail unexplained.
 */

import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const SHUTDOWN_ERROR =
  "the gaia sidecar (pid 4242) did not exit after a forced kill. Kill it manually — kill -9 -4242 — or port 8141 stays bound.";

let stderr: string[];
let home: string;

beforeEach(async () => {
  vi.resetModules();
  // A missing mock must never install the pinned engine into a developer's home.
  home = await mkdtemp(path.join(os.tmpdir(), "gaia-serve-"));
  for (const key of ["GAIA_HOME", "HOME", "USERPROFILE"]) vi.stubEnv(key, home);
  for (const key of ["GAIA_CONFIG_DIR", "GAIA_CONFIG_FILE", "GAIA_GAIACPP_PATH"]) {
    vi.stubEnv(key, "");
  }
  vi.stubGlobal("fetch", () => {
    throw new Error("serve lifecycle tests must never download a binary");
  });
  stderr = [];
  vi.spyOn(process.stderr, "write").mockImplementation((chunk: string | Uint8Array) => {
    stderr.push(String(chunk));
    return true;
  });
  vi.spyOn(process.stdout, "write").mockImplementation(() => true);
});

afterEach(async () => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  vi.doUnmock("../src/fetch.js");
  vi.doUnmock("../src/lifecycle.js");
  await rm(home, { recursive: true, force: true });
});

/** Wait for `serve` to install its SIGINT handler, then call it as a Ctrl+C would. */
async function pressCtrlC(before: Function[]): Promise<void> {
  for (let i = 0; i < 200; i++) {
    const added = process.listeners("SIGINT").filter((l) => !before.includes(l));
    if (added.length > 0) {
      for (const l of added) (l as () => void)();
      return;
    }
    await new Promise((r) => setTimeout(r, 5));
  }
  throw new Error("serve never installed a SIGINT handler");
}

async function runServe(shutdownImpl: () => Promise<void>): Promise<number> {
  const { running, before } = await startServe(shutdownImpl);
  await pressCtrlC(before);
  return running;
}

async function startServe(
  shutdownImpl: () => Promise<void>,
  args: string[] = [],
): Promise<{ running: Promise<number>; before: Function[] }> {
  vi.doMock("../src/fetch.js", async (importOriginal) => ({
    ...(await importOriginal<typeof import("../src/fetch.js")>()),
    fetchGaiacpp: vi.fn(async () => ({ binaryPath: "/fake/gaiacpp", cached: true })),
    fetchBinary: vi.fn(async () => ({ binaryPath: "/fake/gaia-agent", cached: true })),
  }));
  vi.doMock("../src/lifecycle.js", async (importOriginal) => ({
    ...(await importOriginal<typeof import("../src/lifecycle.js")>()),
    startSidecar: vi.fn(async () => ({
      child: { pid: 4242 },
      host: "127.0.0.1",
      port: 8141,
      baseUrl: "http://127.0.0.1:8141",
      authToken: "test-token",
      tokenFile: "/tmp/gaia-gaia-secret-test/launch-secret",
    })),
    shutdown: vi.fn(shutdownImpl),
  }));
  const { main } = await import("../src/cli.js");
  const before = process.listeners("SIGINT").slice();
  return { running: main(["serve", ...args]), before };
}

describe("gaia serve engine selection", () => {
  it.each([false, true])("uses the verified engine (explicit wrapper: %s)", async (wrapper) => {
    const args = wrapper ? ["--sidecar-dir", home] : [];
    const { running, before } = await startServe(async () => undefined, args);
    await pressCtrlC(before);
    expect(await running).toBe(0);
    const { fetchBinary, fetchGaiacpp } = await import("../src/fetch.js");
    const { startSidecar } = await import("../src/lifecycle.js");
    expect(fetchGaiacpp).toHaveBeenCalledOnce();
    expect(fetchBinary).toHaveBeenCalledTimes(wrapper ? 1 : 0);
    if (wrapper) {
      expect(fetchBinary).toHaveBeenCalledWith(
        expect.objectContaining({ component: "sidecar", outDir: home }),
      );
    }
    expect(startSidecar).toHaveBeenCalledWith(expect.objectContaining({
      binaryPath: wrapper ? "/fake/gaia-agent" : "/fake/gaiacpp",
      env: { GAIA_GAIACPP_PATH: "/fake/gaiacpp" },
    }));
  });
});

describe("gaia serve on Ctrl+C", () => {
  it("exits 1 and prints the shutdown error when the sidecar survives", async () => {
    const code = await runServe(async () => {
      throw new Error(SHUTDOWN_ERROR);
    });
    expect(code).toBe(1);
    expect(stderr.join("")).toContain("pid 4242");
    expect(stderr.join("")).toContain("kill -9 -4242");
  });

  it("reports cleanup failure while preserving the original startup error", async () => {
    vi.spyOn(process.stdout, "write").mockImplementation((chunk: string | Uint8Array) => {
      if (String(chunk).includes("GAIA agent:")) throw new Error("output pipe closed");
      return true;
    });
    const { running } = await startServe(async () => {
      throw new Error(SHUTDOWN_ERROR);
    });

    await expect(running).rejects.toThrow("output pipe closed");
    expect(stderr.join("")).toContain(SHUTDOWN_ERROR);
  });

  it("exits 0 when the sidecar stops cleanly", async () => {
    expect(await runServe(async () => undefined)).toBe(0);
  });
});
