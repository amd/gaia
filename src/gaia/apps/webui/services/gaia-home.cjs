// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Where GAIA's Python side keeps the state the desktop app shares with it,
 * resolved by the same rules, so a GAIA_HOME set for the app points both at
 * one tree. Each function names the Python resolver it mirrors; a drift test
 * (tests/unit/test_webui_gaia_home_drift.py) runs both and compares.
 *
 * The app's own files (install log and state, tray config, crash log, backend
 * pid records) stay in ~/.gaia; `gaia diagnostics` reads its logs there.
 */

"use strict";

const os = require("os");
const path = require("path");

/** Python's os.path.expanduser: a leading `~` alone or before a separator. */
function expandUser(p, homedir, platform) {
  if (p === "~") return homedir;
  if (p.startsWith("~/") || (platform === "win32" && p.startsWith("~\\"))) return path.join(homedir, p.slice(2));
  return p;
}

const POSIX_VAR = /\$\{([^}]*)\}|\$\{[^}]*$|\$(\w+)/g;
// Windows also takes %VAR% and '-' in a name, and leaves single-quoted text alone.
const WINDOWS_VAR = /'[^']*'?|\$\{([^}]*)\}|\$\{[^}]*$|\$([-\w]+)|%([^%]+)%|%[^%]+$|\$\$|%%/g;

/** Python's os.path.expandvars: unknown variables stay as written. */
function expandVars(p, env, platform) {
  return p.replace(platform === "win32" ? WINDOWS_VAR : POSIX_VAR, (whole, ...groups) => {
    if (whole === "$$" || whole === "%%") return whole[0];
    const name = groups.slice(0, 3).find((g) => typeof g === "string");
    return (name === undefined ? undefined : env[name]) ?? whole;
  });
}

/**
 * A path from the environment, as Python's gaia.home.env_path() expands it.
 * Held to tests/fixtures/gaia_home_expand_cases.json.
 */
function expand(raw, { env, homedir, platform }) {
  return expandVars(expandUser(raw, homedir, platform), env, platform);
}

/** GAIA's home folder. Python: gaia.home.gaia_home(). */
function gaiaHome({ env = process.env, homedir = os.homedir(), platform = process.platform } = {}) {
  for (const name of ["GAIA_HOME", "GAIA_CONFIG_DIR"]) {
    const raw = (env[name] || "").trim();
    if (raw) return expand(raw, { env, homedir, platform });
  }
  return path.join(homedir, ".gaia");
}

/** Where installed agents live. Python: gaia.config.gaia_agents_dir(). */
function gaiaAgentsDir(opts = {}) {
  return path.join(gaiaHome(opts), "agents");
}

/**
 * The daemon's folder. Python: gaia.daemon.paths.host_dir(), which, unlike
 * gaia_home(), ignores GAIA_CONFIG_DIR.
 */
function daemonHostDir({ env = process.env, homedir = os.homedir(), platform = process.platform } = {}) {
  const override = (env.GAIA_DAEMON_HOME || "").trim();
  if (override) return expand(override, { env, homedir, platform });
  const raw = (env.GAIA_HOME || "").trim();
  if (raw) return path.join(expand(raw, { env, homedir, platform }), "host");
  return path.join(homedir, ".gaia", "host");
}

/** The running daemon's record (pid, port, token). Python: gaia.daemon.paths.instance_path(). */
function daemonInstanceFile(opts = {}) {
  return path.join(daemonHostDir(opts), "instance.json");
}

module.exports = {
  daemonHostDir,
  daemonInstanceFile,
  expand,
  gaiaAgentsDir,
  gaiaHome,
};
