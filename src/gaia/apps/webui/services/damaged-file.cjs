// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * A damaged chat list or settings file stops GAIA's backend from starting. The
 * backend names the file on stderr and exits with DAMAGED_EXIT (gaia/home_repair.py);
 * this reads that, and runs the repair once the user asks for it. No Electron
 * imports, so it unit-tests.
 *
 * DamagedFile: { kind: "chats"|"settings", path, reason }
 * Repair:      { kind, keptAt: string|null, chats: number, messages: number }; keptAt is null when
 *              the file turned out not to be damaged.
 */

"use strict";

const { spawn: nodeSpawn } = require("child_process");

// Both match gaia/home_repair.py; tests/unit/test_home_repair.py compares them.
const DAMAGED_EXIT = 65;
const DAMAGED_MARKER = "GAIA_DAMAGED_FILE ";
const KINDS = Object.freeze(["chats", "settings"]);

// A program the backend started can hold its pipes open after it has gone.
const DRAIN_MS = 3000;

/** The damaged file a process's stderr names, or null. */
function parseDamagedFile(stderr) {
  const line = String(stderr || "")
    .split(/\r?\n/)
    .reverse()
    .find((l) => l.startsWith(DAMAGED_MARKER));
  if (!line) return null;
  let named;
  try {
    named = JSON.parse(line.slice(DAMAGED_MARKER.length));
  } catch (err) {
    console.error(`[main] Unreadable damaged-file line (${err.message}): ${line}`);
    return null;
  }
  if (!named || !KINDS.includes(named.kind) || typeof named.path !== "string") {
    console.error(`[main] Unknown damaged file: ${line}`);
    return null;
  }
  return { kind: named.kind, path: named.path, reason: String(named.reason || "") };
}

/**
 * The file an exited backend named, once its stderr has drained.
 * @param {import("child_process").ChildProcess} child
 * @param {() => string} readStderr
 * @returns {Promise<object|null>}
 */
function damagedFileOf(child, readStderr, drainMs = DRAIN_MS) {
  return new Promise((resolve) => {
    const timer = setTimeout(done, drainMs);
    child.once("close", done);
    function done() {
      clearTimeout(timer);
      child.removeListener("close", done);
      resolve(parseDamagedFile(readStderr()));
    }
  });
}

/** Set the damaged file aside with `gaia repair`; rejects with gaia's own words. */
function repairDamagedFile({ gaiaBin, kind, spawn = nodeSpawn }) {
  return new Promise((resolve, reject) => {
    if (!KINDS.includes(kind)) {
      reject(new Error(`No damaged file of kind "${kind}" to repair.`));
      return;
    }
    const child = spawn(gaiaBin, ["repair", kind, "--json"], {
      stdio: ["ignore", "pipe", "pipe"],
      windowsHide: true,
      env: { ...process.env, PYTHONUTF8: "1" },
    });
    let stdout = "";
    let stderr = "";
    child.stdout.setEncoding("utf8").on("data", (d) => (stdout += d));
    child.stderr.setEncoding("utf8").on("data", (d) => (stderr += d));
    child.once("error", (err) => reject(new Error(`Could not run ${gaiaBin}: ${err.message}`, { cause: err })));
    child.once("close", (code) => {
      const said = stderr.trim().split(/\r?\n/);
      if (stderr.trim()) console.log(`[main] gaia repair ${kind}:\n${stderr.trim()}`);
      if (code !== 0) {
        const why = [...said].reverse().find((l) => l.startsWith("Error: ")) || said.pop();
        reject(new Error(why ? why.replace(/^Error: /, "") : `gaia repair ${kind} exited ${code}.`));
        return;
      }
      try {
        const result = JSON.parse(stdout.trim().split(/\r?\n/).pop());
        resolve({ kind: result.kind, keptAt: result.kept_at, chats: result.chats, messages: result.messages });
      } catch (err) {
        reject(new Error(`gaia repair ${kind} gave an unreadable answer: ${err.message}`, { cause: err }));
      }
    });
  });
}

module.exports = { DAMAGED_EXIT, DAMAGED_MARKER, damagedFileOf, parseDamagedFile, repairDamagedFile };
