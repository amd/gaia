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
function expandUser(p, homedir) {
  if (p === "~") return homedir;
  if (/^~[\\/]/.test(p)) return path.join(homedir, p.slice(2));
  return p;
}

/** Python's os.path.expandvars: unknown variables stay as written. */
function expandVars(p, env, platform) {
  const lookup = (name, whole) => (env[name] !== undefined ? env[name] : whole);
  let out = p.replace(/\$\{([^}]+)\}|\$(\w+)/g, (whole, braced, bare) => lookup(braced || bare, whole));
  if (platform === "win32") out = out.replace(/%([^%]+)%/g, (whole, name) => lookup(name, whole));
  return out;
}

function expand(raw, { env, homedir, platform }) {
  return expandVars(expandUser(raw, homedir), env, platform);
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
 * The daemon's folder. Python: gaia.daemon.paths.host_dir(), which reads
 * GAIA_DAEMON_HOME as written and, unlike gaia_home(), ignores GAIA_CONFIG_DIR.
 */
function daemonHostDir({ env = process.env, homedir = os.homedir(), platform = process.platform } = {}) {
  if (env.GAIA_DAEMON_HOME) return env.GAIA_DAEMON_HOME;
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
