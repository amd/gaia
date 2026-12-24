// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * port-manager.cjs — Owns port allocation, backend termination, and
 * diagnostics bundle writing for the GAIA Agent UI.
 *
 * Extracted from main.cjs (issue #782 / T5) so main.cjs stays lean and
 * the probe-and-reuse mistake cannot reappear. The correct pattern is
 * "always spawn on a free random port" — if reuse is ever added later
 * it must require a nonce + UID ownership match, not a bare service-string
 * compare.
 *
 * Pure CommonJS, Node built-ins only (no Electron imports) so it can be
 * unit-tested without an Electron runtime.
 */

"use strict";

const net = require("net");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { execFileSync } = require("child_process");
const { gaiaHome } = require("./gaia-home.cjs");
const { envSecrets, redact } = require("./log-redaction.cjs");
const { killProcessTree } = require("./process-tree.cjs");

const BACKEND_KILL_GRACE_MS = 3000;
const BACKEND_FORCE_WAIT_MS = 1000;

/** Most of one log a bundle holds; a longer one keeps its end. */
const MAX_LOG_BYTES = 50 * 1024 * 1024;

/** The desktop app's own files, which stay in ~/.gaia whatever GAIA_HOME says. */
const APP_LOGS = ["electron-install.log", "electron-install.log.prev", "electron-main.log"];
const APP_STATE = ["electron-install-state.json"];

/** The backend's files, in GAIA's home. */
const BACKEND_LOGS = [
  "gaia.log",
  // Fatal-crash stacks from the backend (src/gaia/ui/fault_log.py), and its rotated copy.
  "logs/backend-faults.log",
  "logs/backend-faults.log.1",
];

/**
 * Ask the kernel for a free TCP port by binding to port 0, reading the
 * assigned port, and closing. There is an unavoidable TOCTOU window —
 * the backend process has to (re-)bind immediately or another process
 * on the box can race in. In practice the window is <10 ms and the
 * backend binds on startup, so this is the standard pattern.
 */
function findFreePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.unref();
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      server.close((err) => {
        if (err) return reject(err);
        resolve(port);
      });
    });
  });
}

/**
 * Terminate a spawned backend and everything it started: SIGTERM the tree,
 * wait up to 3 s, then SIGKILL what is left. Without the tree walk, killing
 * the uv `gaia.exe` launcher on Windows left its Python running.
 * Accepts either a ChildProcess reference (preferred — lets us
 * short-circuit via `exitCode` so PID reuse can never hit us) or a raw
 * pid (the orphan cleanup and tests). Safe to call with nullish.
 */
async function killBackend(procOrPid, logger, { tableTimeoutMs } = {}) {
  const log = (logger && logger.log) || console.log;
  const logError = (logger && logger.error) || console.error;
  if (!procOrPid) return { killed: [], survivors: [], verified: true };
  const proc = typeof procOrPid === "object" ? procOrPid : null;
  if (proc && (proc.exitCode !== null || proc.signalCode !== null)) {
    log(`[port-manager] child pid ${proc.pid} already exited (exitCode=${proc.exitCode} signal=${proc.signalCode})`);
  }
  return killProcessTree(procOrPid, {
    graceMs: BACKEND_KILL_GRACE_MS,
    forceWaitMs: BACKEND_FORCE_WAIT_MS,
    log,
    logError,
    label: "backend",
    tableTimeoutMs,
  });
}

/** GAIA's own Lemonade key, from the state file Python reads it from. */
function embeddedLemonadeKey(logError) {
  const file = path.join(gaiaHome(), "lemonade", "state.json");
  if (!fs.existsSync(file)) return [];
  let state;
  try {
    state = JSON.parse(fs.readFileSync(file, "utf8"));
  } catch (err) {
    logError(`[port-manager] ${file} is unreadable (${err.message}); its key is masked only by its shape`);
    return [];
  }
  return typeof state?.api_key === "string" ? [state.api_key.trim()] : [];
}

/** The end of `file` as text, starting on a whole line when it was cut. */
function readLogTail(file) {
  const fd = fs.openSync(file, "r");
  try {
    const { size } = fs.fstatSync(fd);
    const start = Math.max(0, size - MAX_LOG_BYTES);
    const buf = Buffer.alloc(size - start);
    const text = buf.toString("utf8", 0, fs.readSync(fd, buf, 0, buf.length, start));
    return start > 0 ? text.slice(text.indexOf("\n") + 1) : text;
  } finally {
    fs.closeSync(fd);
  }
}

/**
 * Write a diagnostics bundle (.tgz) of the desktop app's and the backend's
 * logs, each with its credentials masked as `gaia diagnostics` masks them.
 * Without a working `tar`, writes the same masked text as one .txt file.
 *
 * Returns the absolute path of the written bundle. Throws, writing nothing,
 * when there is no log to save or one could not be masked.
 */
async function writeDiagnosticsBundle(destPath, logger) {
  const logError = (logger && logger.error) || console.error;
  const appDir = path.join(os.homedir(), ".gaia");
  const backendDir = gaiaHome();
  if (!destPath) {
    const ts = new Date().toISOString().replace(/[:.]/g, "-");
    destPath = path.join(appDir, `diagnostics-${ts}.tgz`);
  }

  const under = (dir) => (name) => ({ name, file: path.join(dir, name) });
  const exists = ({ file }) => fs.existsSync(file);
  const logs = [...APP_LOGS.map(under(appDir)), ...BACKEND_LOGS.map(under(backendDir))].filter(exists);
  if (logs.length === 0) {
    const folders = [...new Set([appDir, backendDir])].join(" or ");
    throw new Error(`no GAIA logs were found in ${folders}`);
  }

  const secrets = [...envSecrets(), ...embeddedLemonadeKey(logError)];
  const unreadable = [];
  const entries = [...logs, ...APP_STATE.map(under(appDir)).filter(exists)].map(({ name, file }) => {
    let raw;
    try {
      raw = readLogTail(file);
    } catch (err) {
      unreadable.push(name);
      logError(`[port-manager] could not read ${file}: ${err.message}`);
      raw = `(could not read ${name}: ${err.message})\n`;
    }
    return { name, text: redact(raw, secrets) };
  });
  if (logs.every(({ name }) => unreadable.includes(name))) {
    throw new Error(`GAIA's logs could not be read: ${unreadable.join(", ")}`);
  }

  fs.mkdirSync(path.dirname(destPath), { recursive: true });
  const staging = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-diagnostics-"));
  try {
    for (const { name, text } of entries) {
      const staged = path.join(staging, name);
      fs.mkdirSync(path.dirname(staged), { recursive: true });
      fs.writeFileSync(staged, text);
    }
    // -C so paths inside the archive are relative (no /home/... leakage).
    execFileSync("tar", ["-czf", destPath, "-C", staging, ...entries.map((e) => e.name)], {
      stdio: ["ignore", "ignore", "pipe"],
      timeout: 10000,
    });
    return destPath;
  } catch (err) {
    fs.rmSync(destPath, { force: true });
    // Not a tar archive, so not named like one.
    const fallback = destPath.replace(/\.tgz$/, ".txt");
    fs.writeFileSync(fallback, entries.map(({ name, text }) => `==== ${name} ====\n${text}\n`).join(""));
    logError(
      `[port-manager] tar unavailable (${err.message}); wrote plain-text bundle to ${fallback}`
    );
    return fallback;
  } finally {
    fs.rmSync(staging, { recursive: true, force: true });
  }
}

class PortManager {
  // Instance wrappers so callers can pattern-match the other services
  // (TrayManager, AgentProcessManager) and inject a logger once.
  constructor({ logger } = {}) {
    this.logger = logger || null;
  }

  findFreePort() {
    return findFreePort();
  }

  killBackend(procOrPid, opts) {
    return killBackend(procOrPid, this.logger, opts);
  }

  writeDiagnosticsBundle(destPath) {
    return writeDiagnosticsBundle(destPath, this.logger);
  }
}

module.exports = PortManager;
module.exports.PortManager = PortManager;
module.exports.findFreePort = findFreePort;
module.exports.killBackend = killBackend;
module.exports.BACKEND_KILL_GRACE_MS = BACKEND_KILL_GRACE_MS;
module.exports.BACKEND_FORCE_WAIT_MS = BACKEND_FORCE_WAIT_MS;
module.exports.writeDiagnosticsBundle = writeDiagnosticsBundle;
