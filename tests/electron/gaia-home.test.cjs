// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The desktop app finds what it shares with GAIA's Python side (agents, the
// daemon's record) where Python puts it, GAIA_HOME included.

const fs = require("fs");
const os = require("os");
const path = require("path");

const SERVICES = path.resolve(__dirname, "../../src/gaia/apps/webui/services");
const { daemonHostDir, daemonInstanceFile, gaiaAgentsDir, gaiaHome } = require(path.join(SERVICES, "gaia-home.cjs"));
const cases = require("../fixtures/gaia_home_expand_cases.json");
const uiToken = require(path.join(SERVICES, "ui-token.cjs"));

const HOME = path.join(path.sep, "home", "you");
const at = (env, platform = "linux") => ({ env, homedir: HOME, platform });

describe("gaiaHome, as gaia.home.gaia_home()", () => {
  test("defaults to ~/.gaia", () => {
    expect(gaiaHome(at({}))).toBe(path.join(HOME, ".gaia"));
    expect(gaiaAgentsDir(at({}))).toBe(path.join(HOME, ".gaia", "agents"));
  });

  test("GAIA_HOME, then GAIA_CONFIG_DIR, trimmed, with blanks skipped", () => {
    expect(gaiaHome(at({ GAIA_HOME: " /srv/gaia ", GAIA_CONFIG_DIR: "/etc/gaia" }))).toBe("/srv/gaia");
    expect(gaiaHome(at({ GAIA_HOME: "  ", GAIA_CONFIG_DIR: "/etc/gaia" }))).toBe("/etc/gaia");
    expect(gaiaAgentsDir(at({ GAIA_CONFIG_DIR: "/etc/gaia" }))).toBe(path.join("/etc/gaia", "agents"));
  });

  test("expands ~ and variables", () => {
    expect(gaiaHome(at({ GAIA_HOME: "~/alt" }))).toBe(path.join(HOME, "alt"));
    expect(gaiaHome(at({ GAIA_HOME: "$BASE/g", BASE: "/data" }))).toBe("/data/g");
    expect(gaiaHome(at({ GAIA_HOME: "%BASE%\\g", BASE: "D:\\data" }, "win32"))).toBe("D:\\data\\g");
  });

  test("is the one the UI token is found under", () => {
    expect(uiToken.gaiaHome).toBe(gaiaHome);
    expect(uiToken.uiTokenPath(at({ GAIA_HOME: "/srv/gaia" }))).toBe(path.join("/srv/gaia", "agent-ui-token"));
  });
});

describe("daemonHostDir, as gaia.daemon.paths.host_dir()", () => {
  test("defaults to ~/.gaia/host", () => {
    expect(daemonHostDir(at({}))).toBe(path.join(HOME, ".gaia", "host"));
    expect(daemonInstanceFile(at({}))).toBe(path.join(HOME, ".gaia", "host", "instance.json"));
  });

  test("follows GAIA_HOME, expanded, but not GAIA_CONFIG_DIR", () => {
    expect(daemonHostDir(at({ GAIA_HOME: "~/alt" }))).toBe(path.join(HOME, "alt", "host"));
    expect(daemonHostDir(at({ GAIA_HOME: "$BASE/g", BASE: "/data" }))).toBe(path.join("/data/g", "host"));
    expect(daemonHostDir(at({ GAIA_CONFIG_DIR: "/etc/gaia" }))).toBe(path.join(HOME, ".gaia", "host"));
  });

  test("GAIA_DAEMON_HOME is expanded, and blank is unset", () => {
    expect(daemonHostDir(at({ GAIA_DAEMON_HOME: " ~/$SUB/d ", SUB: "work" }))).toBe(path.join(HOME, "work/d"));
    expect(daemonHostDir(at({ GAIA_DAEMON_HOME: "  ", GAIA_HOME: "/srv/gaia" }))).toBe(path.join("/srv/gaia", "host"));
  });

  test("GAIA_DAEMON_HOME wins", () => {
    expect(daemonHostDir(at({ GAIA_DAEMON_HOME: "/tmp/d", GAIA_HOME: "/srv/gaia" }))).toBe("/tmp/d");
    expect(daemonInstanceFile(at({ GAIA_DAEMON_HOME: "/tmp/d" }))).toBe(path.join("/tmp/d", "instance.json"));
  });
});

describe("the cases shared with Python, Go, C++ and the npm package", () => {
  // Python's Path treats either slash, single or doubled, alike.
  const slashes = (p) => p.replace(/[\\/]+/g, "/");

  for (const [platform, column, homedir] of [
    ["linux", "posix", cases.posix_home],
    ["win32", "windows", cases.windows_home],
  ]) {
    test.each(cases.cases.filter((c) => c.raw))(`${column}: $name`, (c) => {
      const opts = (env) => ({ env: { ...cases.env, ...env }, homedir, platform });
      expect(slashes(gaiaHome(opts({ GAIA_HOME: c.raw })))).toBe(slashes(c[column]));
      expect(slashes(daemonHostDir(opts({ GAIA_DAEMON_HOME: c.raw })))).toBe(slashes(c[column]));
    });
  }
});

describe("the agent process manager", () => {
  let dir;
  beforeEach(() => {
    dir = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-home-apm-"));
  });
  afterEach(() => {
    delete process.env.GAIA_HOME;
    fs.rmSync(dir, { recursive: true, force: true });
  });

  function load() {
    let Manager;
    jest.isolateModules(() => {
      Manager = require(path.join(SERVICES, "agent-process-manager.cjs"));
    });
    return new Manager();
  }

  const manifest = { manifest_version: 1, agents: [{ id: "alpha", binaries: { [process.platform]: "alpha-bin" } }] };

  test("with GAIA_HOME set, reads the manifest and runs agents from there", () => {
    process.env.GAIA_HOME = dir;
    fs.writeFileSync(path.join(dir, "agent-manifest.json"), JSON.stringify(manifest));

    const manager = load();

    expect(manager.manifest.agents.map((a) => a.id)).toEqual(["alpha"]);
    expect(manager._resolveBinaryPath(manager.manifest.agents[0])).toBe(path.join(dir, "agents", "alpha", "alpha-bin"));
  });

  test("without GAIA_HOME, ~/.gaia as before", () => {
    const manager = load();

    expect(manager._resolveBinaryPath(manifest.agents[0])).toBe(path.join(os.homedir(), ".gaia", "agents", "alpha", "alpha-bin"));
  });
});
