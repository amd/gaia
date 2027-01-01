// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * `gaia` must install the agent program GAIA then starts. When gaiacpp became
 * the default, this package still fetched only the Python agent, and every new
 * user stopped at "gaiacpp, which is not installed on this PC".
 */

import crypto from "node:crypto";
import fs from "node:fs";
import fsp from "node:fs/promises";
import os from "node:os";
import path from "node:path";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { UsageError, main } from "../src/cli.js";
import { BinaryNotFoundError, ConfigError, IntegrityError, PlatformError } from "../src/errors.js";
import * as downloads from "../src/fetch.js";
import { daemonSidecarCacheDir, fetchForRun, fetchGaiacpp } from "../src/fetch.js";
import {
  GAIACPP_PATH_ENV,
  GAIACPP_RECORD_NAME,
  agentProgramFor,
  atLeast,
  gaiacppDir,
  gaiacppExecutableName,
  savedAgentProgram,
} from "../src/gaiacpp.js";
import {
  type BinaryLock,
  GAIACPP_ARTIFACT_NAMES,
  currentPlatformKey,
  isPlaceholderSha,
  loadLock,
} from "../src/platform.js";
import { GAIACPP_VERSION, makeLock } from "./helpers.js";

const repo = (p: string): string =>
  fs.readFileSync(new URL(`../../../../../${p}`, import.meta.url), "utf8");
const pyStr = (source: string, name: string): string =>
  new RegExp(`^${name}(?::[^=]+)? = "([^"]+)"`, "m").exec(source)![1]!;
const pyStrings = (block: string): string[] => [...block.matchAll(/"([^"]+)"/g)].map((m) => m[1]!);

describe("the shipped lock against the daemon's own tables", () => {
  const harnesses = repo("src/gaia/harnesses.py");
  const native = pyStrings(/^NATIVE_DEFAULT_PLATFORMS = \(([^)]*)\)/m.exec(harnesses)![1]!);
  const lock = loadLock();

  for (const key of ["win32-x64", "linux-x64", "darwin-arm64", "darwin-x64"]) {
    it(`uses the native engine for both current and migrated settings on ${key}`, () => {
      const daemon = pyStr(harnesses, "DEFAULT_HARNESS");
      expect(daemon).toBe("gaiacpp");
      expect(agentProgramFor(undefined)).toBe(daemon);
      expect(agentProgramFor(pyStr(harnesses, "PYTHON_HARNESS"))).toBe(daemon);
      expect(native).toContain(key);
      expect(GAIACPP_ARTIFACT_NAMES).toHaveProperty(key);
    });
  }

  it("matches the daemon's release targets and verifies every published pin", () => {
    const source = repo("src/gaia/daemon/sidecars/gaiacpp_fetch.py");
    const flat = pyStrings(/^ASSETS = \{([^}]*)\}/m.exec(source)![1]!);
    const assets = Object.fromEntries(
      flat.flatMap((v, i) => (i % 2 === 0 ? [[v, flat[i + 1]]] : [])),
    );
    expect(GAIACPP_ARTIFACT_NAMES).toEqual(assets);
    expect(Object.keys(assets).sort()).toEqual([...native].sort());
    const engine = lock.components["gaiacpp"]!;
    const pinned = Object.fromEntries(
      Object.entries(engine.platforms).map(([k, e]) => [k, e.filename]),
    );
    // Before the first Intel release, this source checkout still pins the
    // real 0.28.1 assets. A release lock must cover all four native targets.
    const staging = Object.values(lock.components["sidecar"]!.platforms)
      .every((entry) => isPlaceholderSha(entry.sha256));
    if (staging && engine.componentVersion === "0.28.1") delete assets["darwin-x64"];
    expect(pinned).toEqual(assets);
    expect(engine.baseUrl).toContain(pyStr(source, "RELEASES_DOWNLOAD_URL"));
  });

  it("uses the record name and override variable the daemon reads", () => {
    const source = repo("src/gaia/daemon/sidecars/fetch.py");
    expect(GAIACPP_RECORD_NAME).toBe(pyStr(source, "NATIVE_INSTALL_RECORD_NAME"));
    expect(GAIACPP_PATH_ENV).toBe(pyStr(source, "NATIVE_FLAGSHIP_PATH_ENV"));
  });
});

const PINNED = Buffer.from("pinned gaiacpp");
const SIDECAR = Buffer.from("python agent");
const TUI = Buffer.from("terminal ui");
const sha = (b: Buffer): string => crypto.createHash("sha256").update(b).digest("hex");
const HOST = currentPlatformKey();

let home: string;
let lock: BinaryLock;
let urls: string[];
let served: Record<string, Buffer>;

const fetchImpl = (async (url: string) => {
  urls.push(url);
  const component = Object.keys(served).find((c) => url.startsWith(lock.components[c]!.baseUrl));
  return new Response(new Uint8Array(served[component!]!), { status: 200 });
}) as unknown as typeof fetch;

const binary = (): string => path.join(gaiacppDir(), gaiacppExecutableName());
const record = (): Record<string, unknown> =>
  JSON.parse(fs.readFileSync(path.join(gaiacppDir(), GAIACPP_RECORD_NAME), "utf8"));
const run = (opts = {}) =>
  fetchForRun({ lock, fetchImpl, tuiDir: path.join(home, "tui"), ...opts });
const saveConfig = (text: string): void => fs.writeFileSync(path.join(home, "config.json"), text);

function placeInstalled(bytes: Buffer, version?: string, recordedSha = sha(bytes)): void {
  fs.mkdirSync(gaiacppDir(), { recursive: true });
  fs.writeFileSync(binary(), bytes, { mode: 0o755 });
  if (version === undefined) return;
  fs.writeFileSync(
    path.join(gaiacppDir(), GAIACPP_RECORD_NAME),
    JSON.stringify({ version, sha256: recordedSha, tag: `v${version}` }),
  );
}

beforeEach(async () => {
  home = await fsp.mkdtemp(path.join(os.tmpdir(), "gaia-program-"));
  vi.stubEnv("GAIA_HOME", home);
  for (const name of ["GAIA_CONFIG_DIR", "GAIA_CONFIG_FILE", GAIACPP_PATH_ENV]) vi.stubEnv(name, "");
  urls = [];
  served = { gaiacpp: PINNED, sidecar: SIDECAR, tui: TUI };
  lock = makeLock();
  for (const [component, bytes] of Object.entries(served)) {
    const { platforms } = lock.components[component]!;
    // Every platform CI runs on gets an entry, so no test depends on the host.
    platforms[HOST] ??= { filename: component, executable: component, sha256: "", size: 0 };
    for (const entry of Object.values(platforms)) entry.sha256 = sha(bytes);
  }
});
afterEach(async () => {
  vi.unstubAllEnvs();
  await fsp.rm(home, { recursive: true, force: true });
});

describe("fetchForRun", () => {
  it("puts gaiacpp and its record in <GAIA home>/bin and downloads no Python agent", async () => {
    const got = await run();
    expect(got.program).toBe("gaiacpp");
    expect(got.agent!.binaryPath).toBe(path.join(home, "bin", gaiacppExecutableName()));
    expect(fs.readFileSync(binary())).toEqual(PINNED);
    expect(record()).toEqual({
      version: GAIACPP_VERSION,
      sha256: sha(PINNED),
      tag: `v${GAIACPP_VERSION}`,
    });
    expect(urls).toHaveLength(2);
    expect(fs.existsSync(daemonSidecarCacheDir())).toBe(false);
  });

  it("is a cache hit the second time, and restores a lost record", async () => {
    await run();
    fs.rmSync(path.join(gaiacppDir(), GAIACPP_RECORD_NAME));
    urls = [];
    expect((await run()).agent!.cached).toBe(true);
    expect(urls).toEqual([]);
    expect(record()["sha256"]).toBe(sha(PINNED));
  });

  it("installs the native agent for a legacy Python preference", async () => {
    saveConfig('{"flagship_agent": " GaiaPy "}');
    const got = await run();
    expect(got.program).toBe("gaiacpp");
    expect(path.dirname(got.agent!.binaryPath)).toBe(gaiacppDir());
    expect(fs.existsSync(daemonSidecarCacheDir())).toBe(false);
  });

  it("reports a missing native build without downloading a Python wrapper", async () => {
    delete lock.components["gaiacpp"]!.platforms[HOST];
    await expect(run()).rejects.toThrow(/GAIA_GAIACPP_PATH/);
    expect(urls).toEqual([]);
  });

  it.each([
    [undefined, "gaiacpp"],
    ["gaiapy", "gaiacpp"],
    ["gaia-agent", "gaiacpp"],
    ["/custom/agent", "/custom/agent"],
  ])("passes the selected program to the actual child with override %s", async (override, expected) => {
    saveConfig('{"flagship_agent": "gaiapy"}');
    vi.stubEnv("GAIA_TUI_AGENT", override);
    const got = await run();
    const launch = vi.spyOn(downloads, "fetchForRun").mockResolvedValue({
      ...got,
      tui: { ...got.tui, binaryPath: process.execPath },
    });
    try {
      const probe = [
        'const assert = require("node:assert/strict");',
        'assert.equal(process.env.GAIA_TUI_AGENT, process.argv[1]);',
      ].join(" ");
      expect(await main(["run", "--", "-e", probe, expected!])).toBe(0);
      expect(process.env["GAIA_TUI_AGENT"]).toBe(override);
      expect(launch).toHaveBeenCalledOnce();
    } finally {
      launch.mockRestore();
    }
  });

  it("fetches Intel Mac gaiacpp and its matching TUI without the wrapper", async () => {
    saveConfig('{"flagship_agent": "gaiapy"}');
    const got = await run({ platformKey: "darwin-x64" });
    expect(got.program).toBe("gaiacpp");
    expect(got.agent?.component).toBe("gaiacpp");
    expect(urls).toEqual([
      `${lock.components["gaiacpp"]!.baseUrl}/gaiacpp-darwin-x64`,
      `${lock.components["tui"]!.baseUrl}/gaia-darwin-x64`,
    ]);
    expect(fs.readFileSync(got.agent!.binaryPath)).toEqual(PINNED);
    expect(fs.readFileSync(got.tui.binaryPath)).toEqual(TUI);
    expect(fs.existsSync(daemonSidecarCacheDir())).toBe(false);
  });

  it("stops before installing a TUI when Intel Mac engine verification fails", async () => {
    served["gaiacpp"] = Buffer.from("corrupt download");
    await expect(run({ platformKey: "darwin-x64" })).rejects.toBeInstanceOf(IntegrityError);
    expect(urls).toEqual([`${lock.components["gaiacpp"]!.baseUrl}/gaiacpp-darwin-x64`]);
    expect(fs.existsSync(path.join(home, "tui", "gaia-cli"))).toBe(false);
  });

  it("downloads no agent for a program it does not ship, and says which", async () => {
    saveConfig('{"flagship_agent": "gaiacode"}');
    const got = await run();
    expect([got.program, got.agent]).toEqual(["gaiacode", null]);
  });

  it("stages another platform's agent away from this PC's own", async () => {
    const other = HOST === "linux-x64" ? "win32-x64" : "linux-x64";
    saveConfig('{"flagship_agent": "gaiapy"}'); // this PC's choice, not the target's
    const got = await run({ platformKey: other });
    expect(got.agent!.component).toBe("gaiacpp");
    expect(path.dirname(got.agent!.binaryPath)).toBe(path.join(home, "tui"));
    expect(fs.existsSync(gaiacppDir())).toBe(false);
  });
});

describe("an installed gaiacpp", () => {
  const OTHER = Buffer.from("another gaiacpp");
  const get = (force = false) => fetchGaiacpp({ lock, fetchImpl, force });

  it.each([false, true])("is never downgraded (force=%s)", async (force) => {
    placeInstalled(OTHER, "0.24.0-rc.1");
    const got = await get(force);
    expect(got.kept).toContain("0.24.0-rc.1 is newer");
    expect(fs.readFileSync(binary())).toEqual(OTHER);
    expect(urls).toEqual([]);
  });

  it("is updated when older", async () => {
    placeInstalled(OTHER, "0.22.9");
    expect((await get()).kept).toBeUndefined();
    expect(fs.readFileSync(binary())).toEqual(PINNED);
    expect(record()["version"]).toBe(GAIACPP_VERSION);
  });

  it("is replaced when the daemon would refuse it, even if its record says newer", async () => {
    placeInstalled(OTHER, "0.24.0", sha(PINNED));
    await get();
    expect(fs.readFileSync(binary())).toEqual(PINNED);
  });

  it("is replaced when its record is damaged", async () => {
    placeInstalled(OTHER);
    fs.writeFileSync(path.join(gaiacppDir(), GAIACPP_RECORD_NAME), "{");
    await get();
    expect(record()["sha256"]).toBe(sha(PINNED));
  });

  it("is left alone when it has no record and can't say its version", async () => {
    placeInstalled(OTHER);
    expect((await get()).kept).toContain("could not be read");
    expect(fs.readFileSync(binary())).toEqual(OTHER);
  });

  it("is left alone when GAIA_GAIACPP_PATH names a build", async () => {
    const own = path.join(home, "my-gaiacpp");
    fs.writeFileSync(own, "mine", { mode: 0o755 });
    vi.stubEnv(GAIACPP_PATH_ENV, own);
    expect(await get()).toMatchObject({ binaryPath: own, kept: expect.stringContaining("names it") });
    expect(fs.existsSync(gaiacppDir())).toBe(false);
  });

  it("is not used in place of a GAIA_GAIACPP_PATH that names no file", async () => {
    placeInstalled(OTHER, "0.24.0");
    const typo = path.join(home, "no-such-gaiacpp");
    for (const bad of [typo, home]) {
      vi.stubEnv(GAIACPP_PATH_ENV, bad);
      await expect(get()).rejects.toBeInstanceOf(BinaryNotFoundError);
      await expect(get()).rejects.toThrow(`GAIA_GAIACPP_PATH names ${bad}`);
    }
    expect(urls).toEqual([]);
  });

  it.skipIf(process.platform === "win32")("refuses a GAIA_GAIACPP_PATH that can't be run", async () => {
    const own = path.join(home, "my-gaiacpp");
    fs.writeFileSync(own, "mine", { mode: 0o644 });
    vi.stubEnv(GAIACPP_PATH_ENV, own);
    await expect(get()).rejects.toThrow("not an executable file");
    expect(urls).toEqual([]);
  });

  it("survives a tampered download with its record intact", async () => {
    placeInstalled(OTHER, "0.22.9");
    served["gaiacpp"] = Buffer.from("tampered");
    await expect(get()).rejects.toBeInstanceOf(IntegrityError);
    expect(fs.readFileSync(binary())).toEqual(OTHER);
    expect(record()["version"]).toBe("0.22.9");
  });

  it("names the way out where the user chose gaiacpp but none is built", async () => {
    delete lock.components["gaiacpp"]!.platforms[HOST];
    await expect(get()).rejects.toBeInstanceOf(PlatformError);
    await expect(get()).rejects.toThrow(/GAIA_GAIACPP_PATH/);
  });
});

describe("savedAgentProgram", () => {
  it("is undefined with no config, and normalises a saved name", () => {
    expect(savedAgentProgram()).toBeUndefined();
    saveConfig('{"other": 1}');
    expect(savedAgentProgram()).toBeUndefined();
    saveConfig('{"flagship_agent": " GaiaPy "}');
    expect(savedAgentProgram()).toBe("gaiapy");
  });

  it("reads GAIA_CONFIG_FILE, then GAIA_CONFIG_DIR, before the home", () => {
    saveConfig('{"flagship_agent": "gaiapy"}');
    const dir = path.join(home, "dir");
    fs.mkdirSync(dir);
    fs.writeFileSync(path.join(dir, "config.json"), '{"flagship_agent": "gaiacpp"}');
    vi.stubEnv("GAIA_CONFIG_DIR", dir);
    expect(savedAgentProgram()).toBe("gaiacpp");
    vi.stubEnv("GAIA_CONFIG_FILE", path.join(home, "config.json"));
    expect(savedAgentProgram()).toBe("gaiapy");
  });

  it.each(["{", "[]", '{"flagship_agent": 3}'])("refuses a damaged config: %s", (text) => {
    saveConfig(text);
    expect(() => savedAgentProgram()).toThrow(ConfigError);
    expect(() => savedAgentProgram()).toThrow(/config\.json/);
  });
});

describe("atLeast", () => {
  it.each([
    ["0.28.2", "0.28.1", true],
    ["0.28.10", "0.28.9", true],
    ["0.28.1", "0.28.1", true],
    ["0.28.1", "0.28.1-rc.4", true],
    ["0.28.1-rc.4", "0.28.1", false],
    ["0.28.2-rc.10", "0.28.2-rc.9", true],
    ["0.27.9", "0.28.0", false],
    ["dev", "0.28.0", undefined],
  ])("%s against %s is %s", (a, b, want) => expect(atLeast(a, b)).toBe(want));
});

describe("--sidecar-dir", () => {
  it("is refused, not ignored, when the agent is gaiacpp", async () => {
    saveConfig('{"flagship_agent": "gaiacpp"}');
    const p = main(["fetch", "--sidecar-dir", path.join(home, "x")]);
    await expect(p).rejects.toBeInstanceOf(UsageError);
    await expect(p).rejects.toThrow(/gaiacpp/);
  });
});
