// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Append-only, size-capped JSONL trace log of GAIA Browser actions for
 * developer debugging. Never logs raw typed text (only text length), so
 * passwords and credentials are never written to disk.
 */

"use strict";

const fs = require("fs");
const { gaiaHome } = require("../gaia-home.cjs");
const path = require("path");

const MAX_BYTES = 5 * 1024 * 1024;
const TRACE_ENV = "GAIA_BROWSER_TRACE_LOG";

function resolveTracePath(env = process.env) {
  const override = env[TRACE_ENV];
  if (typeof override === "string") {
    const trimmed = override.trim();
    if (!trimmed || trimmed === "0" || trimmed.toLowerCase() === "off") return null;
    return trimmed;
  }
  if (env.JEST_WORKER_ID) return null;
  return path.join(gaiaHome({ env }), "logs", "browser-actions.jsonl");
}

function appendBrowserTrace(entry) {
  const filePath = resolveTracePath();
  if (!filePath) return;
  try {
    fs.mkdirSync(path.dirname(filePath), { recursive: true });
    try {
      const st = fs.statSync(filePath);
      if (st.size >= MAX_BYTES) {
        fs.renameSync(filePath, `${filePath}.1`);
      }
    } catch {
      // File may not exist yet.
    }
    const line = JSON.stringify({ ts: new Date().toISOString(), ...entry }) + "\n";
    fs.appendFileSync(filePath, line, "utf8");
  } catch {
    // Logging must never break browser automation.
  }
}

module.exports = { appendBrowserTrace, resolveTracePath };
