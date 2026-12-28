// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * The sidecar must land where the daemon looks for it: `<GAIA home>/agents/gaia`,
 * with the home resolved as Python's `gaia.home.gaia_home()` resolves it.
 */

import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { daemonSidecarCacheDir } from "../src/fetch.js";
import { expandPath } from "../src/home.js";

interface ExpandCases {
  posix_home: string;
  windows_home: string;
  env: Record<string, string>;
  cases: { name: string; raw: string; posix: string; windows: string }[];
}

const table = JSON.parse(
  fs.readFileSync(
    new URL("../../../../../tests/fixtures/gaia_home_expand_cases.json", import.meta.url),
    "utf8",
  ),
) as ExpandCases;

describe("expandPath, on the cases shared with Python, Go, C++ and the desktop app", () => {
  it.each(table.cases)("posix: $name", ({ raw, posix }) => {
    const opts = { env: table.env, homedir: table.posix_home, platform: "linux" as const };
    expect(expandPath(raw, opts)).toBe(posix);
  });
  it.each(table.cases)("windows: $name", ({ raw, windows }) => {
    const opts = { env: table.env, homedir: table.windows_home, platform: "win32" as const };
    expect(expandPath(raw, opts)).toBe(windows);
  });
});

describe("daemonSidecarCacheDir, as the daemon's default_cache_dir()", () => {
  beforeEach(() => {
    vi.stubEnv("GAIA_HOME", undefined);
    vi.stubEnv("GAIA_CONFIG_DIR", undefined);
  });
  afterEach(() => vi.unstubAllEnvs());

  it("defaults to ~/.gaia/agents/gaia", () => {
    expect(daemonSidecarCacheDir()).toBe(path.join(os.homedir(), ".gaia", "agents", "gaia"));
  });

  it("follows GAIA_HOME, trimmed and expanded", () => {
    vi.stubEnv("GAIA_TEST_SUB", "alt");
    vi.stubEnv("GAIA_HOME", "  ~/$GAIA_TEST_SUB  ");
    expect(daemonSidecarCacheDir()).toBe(path.join(os.homedir(), "alt", "agents", "gaia"));
  });

  it("falls back to GAIA_CONFIG_DIR when GAIA_HOME is blank", () => {
    vi.stubEnv("GAIA_HOME", "   ");
    vi.stubEnv("GAIA_CONFIG_DIR", path.join(os.tmpdir(), "cfg"));
    expect(daemonSidecarCacheDir()).toBe(path.join(os.tmpdir(), "cfg", "agents", "gaia"));
  });
});
