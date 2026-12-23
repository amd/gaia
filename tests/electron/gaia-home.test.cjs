// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The desktop app finds what it shares with GAIA's Python side (agents, the
// daemon's record) where Python puts it, GAIA_HOME included.

const fs = require("fs");
const os = require("os");
const path = require("path");

const SERVICES = path.resolve(__dirname, "../../src/gaia/apps/webui/services");
const { daemonHostDir, daemonInstanceFile, gaiaAgentsDir, gaiaHome } = require(path.join(SERVICES, "gaia-home.cjs"));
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

  test("GAIA_DAEMON_HOME wins, taken as written", () => {
    expect(daemonHostDir(at({ GAIA_DAEMON_HOME: "/tmp/d", GAIA_HOME: "/srv/gaia" }))).toBe("/tmp/d");
    expect(daemonInstanceFile(at({ GAIA_DAEMON_HOME: "/tmp/d" }))).toBe(path.join("/tmp/d", "instance.json"));
  });
});
