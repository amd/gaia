// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * What GAIA's background service (the daemon) is running, for the tray. It
 * outlives the window, so it is read from its own record and API rather than
 * from the GAIA service this app started.
 */

"use strict";

const fs = require("fs");
const { daemonInstanceFile } = require("./gaia-home.cjs");

const TIMEOUT_MS = 3000;

function pidAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    // EPERM: the process exists but belongs to someone else.
    return err.code === "EPERM";
  }
}

/**
 * @returns {Promise<{running: boolean, agents: string[]|null}>} `agents` holds the
 *   ids of the running sidecars; null when the daemon is alive but didn't say.
 */
async function readDaemonState({ file = daemonInstanceFile(), fetchImpl = fetch, isAlive = pidAlive } = {}) {
  const stopped = { running: false, agents: [] };
  let record;
  try {
    record = JSON.parse(fs.readFileSync(file, "utf8"));
  } catch (err) {
    if (err.code !== "ENOENT") console.warn(`[tray] Could not read ${file}: ${err.message}`);
    return stopped;
  }
  const { pid, port, token } = record || {};
  if (!Number.isInteger(pid) || pid <= 0 || !isAlive(pid)) return stopped;
  try {
    const resp = await fetchImpl(`http://127.0.0.1:${port}/daemon/v1/agents`, {
      headers: { Authorization: `Bearer ${token}` },
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const { agents } = await resp.json();
    return { running: true, agents: agents.filter((a) => a.state === "running").map((a) => a.agent_id) };
  } catch (err) {
    console.warn(`[tray] The GAIA daemon did not list its agents: ${err.message}`);
    return { running: true, agents: null };
  }
}

module.exports = { readDaemonState };
