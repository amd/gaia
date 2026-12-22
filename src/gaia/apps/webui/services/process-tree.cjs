// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Stop a child process together with everything it started.
 *
 * Killing only the direct child leaves its own children running after the app
 * is gone: the uv `gaia.exe` launcher's Python, a PyInstaller bootloader's
 * server, or the MCP servers and shell commands an agent spawned. They keep
 * ports and file handles, and the next launch trips over them.
 *
 * The tree is read from the OS process table (`ps` on Linux and macOS,
 * Win32_Process on Windows), walked by parent pid, and every member is
 * signalled. GAIA's shared servers (the daemon and Lemonade) are left alone:
 * every GAIA client shares them, so the daemon decides when they stop. Once
 * the last app is gone (GAIA_APP_PID) and nothing else uses it, the daemon
 * exits, stopping its agents and Lemonade.
 */

"use strict";

const childProcess = require("child_process");
const fs = require("fs");
const path = require("path");

const DEFAULT_GRACE_MS = 3000;
const DEFAULT_FORCE_WAIT_MS = 1000;
const pendingTreeState = new WeakMap();
// PowerShell's CIM query takes about a second on an idle PC and several on a
// loaded one; timing out strands every process the agent started. `ps` is fast.
const WINDOWS_LIST_TIMEOUT_MS = 20000;
const POSIX_LIST_TIMEOUT_MS = 5000;
const POLL_MS = 50;

// The daemon by its module or CLI verb; Lemonade by its executable's name,
// so a tool that merely mentions Lemonade (--lemonade-url) is still stopped.
const SHARED_SERVER_PATTERN =
  /(?:-m\s+gaia\.daemon\b)|(?:\bgaia(?:\.exe)?["']?\s+daemon\b)|(?:^|[\\/"'\s])(?:lemonade|lemonade-server|lemonadeserver|lemonade-tray|lemond)(?:\.exe)?(?=["'\s]|$)/i;

/** Longest one read of the process table may take on `platform` (ms). */
function listTimeoutMs(platform = process.platform) {
  return platform === "win32" ? WINDOWS_LIST_TIMEOUT_MS : POSIX_LIST_TIMEOUT_MS;
}

/**
 * Longest killProcessTree can take (ms): one table read, the grace period,
 * a second read outside Windows, and the SIGKILL wait.
 */
function worstCaseKillMs({
  platform = process.platform,
  graceMs = DEFAULT_GRACE_MS,
  forceWaitMs = DEFAULT_FORCE_WAIT_MS,
} = {}) {
  const reads = platform === "win32" ? 1 : 2;
  return reads * listTimeoutMs(platform) + graceMs + forceWaitMs;
}

/** True for a command line that belongs to a server shared by every GAIA client. */
function isSharedServer(command) {
  return SHARED_SERVER_PATTERN.test(command || "");
}

// Linux and macOS re-parent an orphan, so its ppid is always current.
function parsePosixTable(stdout) {
  const rows = [];
  for (const line of stdout.split(/\r?\n/)) {
    const m = /^\s*(\d+)\s+(\d+)\s?(.*)$/.exec(line);
    if (m) rows.push({ pid: Number(m[1]), ppid: Number(m[2]), command: m[3].trim(), started: null });
  }
  return rows;
}

// Windows never updates ParentProcessId when the parent dies, and reuses
// pids, so each row carries its creation time (FILETIME) for the walk to
// reject a "child" older than the parent it claims.
function parseWindowsTable(stdout) {
  const rows = [];
  for (const line of stdout.split(/\r?\n/)) {
    const parts = line.split("\t");
    if (parts.length < 3 || !/^\d+$/.test(parts[0]) || !/^\d+$/.test(parts[1])) continue;
    rows.push({
      pid: Number(parts[0]),
      ppid: Number(parts[1]),
      started: /^\d+$/.test(parts[2]) ? BigInt(parts[2]) : null,
      command: parts.slice(3).join("\t").trim(),
    });
  }
  return rows;
}

/**
 * Read the OS process table as `[{ pid, ppid, command }]`.
 * Rejects with what failed and which command ran; never returns an empty
 * table in place of an error.
 */
function listProcesses({
  platform = process.platform,
  execFile = childProcess.execFile,
  tableTimeoutMs = listTimeoutMs(platform),
} = {}) {
  const [cmd, args, parse] =
    platform === "win32"
      ? [
          "powershell.exe",
          [
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId)`t$($_.ParentProcessId)`t$(if ($_.CreationDate) { $_.CreationDate.ToFileTimeUtc() })`t$($_.CommandLine)\" }",
          ],
          parseWindowsTable,
        ]
      : ["ps", ["-A", "-ww", "-o", "pid=", "-o", "ppid=", "-o", "command="], parsePosixTable];
  return new Promise((resolve, reject) => {
    execFile(
      cmd,
      args,
      { windowsHide: true, timeout: tableTimeoutMs, maxBuffer: 32 * 1024 * 1024 },
      (err, stdout) => {
        if (err) {
          reject(new Error(`could not read the process table with ${cmd}: ${err.message}`, { cause: err }));
          return;
        }
        resolve(parse(String(stdout)));
      }
    );
  });
}

/**
 * Every descendant of `rootPid`, parents before children, skipping shared
 * servers and anything they started.
 * @returns {{ descendants: {pid:number, command:string}[], skipped: {pid:number, command:string}[] }}
 */
function descendantsFromTable(table, rootPid) {
  const byPid = new Map(table.map((r) => [r.pid, r]));
  const children = new Map();
  for (const row of table) {
    if (row.pid === row.ppid) continue;
    if (!children.has(row.ppid)) children.set(row.ppid, []);
    children.get(row.ppid).push(row);
  }
  const descendants = [];
  const skipped = [];
  const seen = new Set([rootPid]);
  const queue = [rootPid];
  while (queue.length) {
    const parent = queue.shift();
    const parentRow = byPid.get(parent);
    for (const row of children.get(parent) || []) {
      if (seen.has(row.pid)) continue;
      // Older than its "parent": the real parent died and its pid was reused.
      if (parentRow && parentRow.started != null && row.started != null && row.started < parentRow.started) {
        continue;
      }
      seen.add(row.pid);
      if (isSharedServer(row.command)) {
        skipped.push({ pid: row.pid, command: row.command });
        continue;
      }
      descendants.push({ pid: row.pid, command: row.command });
      queue.push(row.pid);
    }
  }
  return { descendants, skipped };
}

/** Snapshot the descendants of a live process (see descendantsFromTable). */
async function listDescendants(rootPid, opts = {}) {
  const table = await (opts.listProcesses || listProcesses)(opts);
  return descendantsFromTable(table, rootPid);
}

/** True while `pid` is a running process, this account's or another's. */
function pidAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    // EPERM: it exists but belongs to someone else.
    return err.code === "EPERM";
  }
}

function rootAlive(proc, pid) {
  if (proc) return proc.exitCode === null && proc.signalCode === null;
  return pidAlive(pid);
}

/**
 * Signal the root and every descendant, wait up to `graceMs`, then SIGKILL
 * whatever is left — including anything the tree started in the meantime —
 * and wait up to `forceWaitMs` for it to go.
 *
 * On Windows every signal is TerminateProcess, so the grace period only
 * matters for processes that are already exiting.
 *
 * @param {import('child_process').ChildProcess|number} target
 *   Prefer the ChildProcess: its exitCode is set before the pid can be
 *   reused, so a finished child is never signalled.
 * @param {object} [opts]
 * @param {number} [opts.tableTimeoutMs] Longest one read of the process table
 *   may take, for a caller with no quit deadline to meet.
 * @param {{pid:number, command:string}[]} [opts.knownDescendants]
 *   Descendants snapshotted earlier, while the root was still alive. Needed
 *   on Linux and macOS when the root may already have exited: its children
 *   are then re-parented and can no longer be found from it. Each is killed
 *   only while its command line still matches, so a reused pid is spared.
 * @returns {Promise<{ killed: number[], survivors: number[], verified: boolean }>}
 */
async function killProcessTree(target, opts = {}) {
  const {
    graceMs = DEFAULT_GRACE_MS,
    forceWaitMs = DEFAULT_FORCE_WAIT_MS,
    knownDescendants = [],
    log = console.log,
    logError = console.error,
    label = "process",
    platform = process.platform,
  } = opts;
  const proc = target && typeof target === "object" ? target : null;
  const pid = proc ? proc.pid : target;
  if (!pid) return { killed: [], survivors: [], verified: true };

  const readTable = () => (opts.listProcesses || listProcesses)(opts);

  // pid -> command, for every non-root member we intend to stop.
  const priorState = proc ? pendingTreeState.get(proc) : null;
  const known = new Map((priorState && priorState.descendants ? priorState.descendants : []).map((d) => [d.pid, d]));
  for (const d of knownDescendants) known.set(d.pid, d);
  let unknownTree = Boolean(priorState && priorState.unknown);
  if (!rootAlive(proc, pid) && known.size === 0) unknownTree = true;
  const members = new Map();
  const unverifiedMembers = new Map();
  const absorb = (table) => {
    const live = new Map(table.map((r) => [r.pid, r.command]));
    for (const [memberPid, descendant] of [...known]) {
      const command = live.get(memberPid);
      if (command === descendant.command) {
        unverifiedMembers.delete(memberPid);
        continue;
      }
      if (command !== undefined || !pidAlive(memberPid)) {
        known.delete(memberPid);
        members.delete(memberPid);
        unverifiedMembers.delete(memberPid);
      } else {
        unverifiedMembers.set(memberPid, descendant);
      }
    }
    // A member that exited, or whose pid now runs something else, is no
    // longer ours to signal.
    for (const [memberPid, command] of [...members]) {
      if (live.get(memberPid) !== command) {
        members.delete(memberPid);
        if (live.has(memberPid) || !pidAlive(memberPid)) known.delete(memberPid);
      }
    }
    for (const d of known.values()) {
      if (live.has(d.pid) && live.get(d.pid) === d.command) members.set(d.pid, d.command);
    }
    if (live.has(pid) && rootAlive(proc, pid)) {
      for (const d of descendantsFromTable(table, pid).descendants) {
        members.set(d.pid, d.command);
        known.set(d.pid, d);
      }
    }
    // Children of members that outlived their parent's handle.
    for (const memberPid of [...members.keys()]) {
      for (const d of descendantsFromTable(table, memberPid).descendants) {
        members.set(d.pid, d.command);
        known.set(d.pid, d);
      }
    }
  };

  let tableError = null;
  try {
    const table = await readTable();
    if (rootAlive(proc, pid) && !table.some((row) => row.pid === pid)) {
      tableError = new Error(`the live root pid ${pid} was missing from the process table`);
      unknownTree = true;
      logError(`[process-tree] ${label} ${pid}: ${tableError.message}; descendants may keep running.`);
    }
    absorb(table);
    if (!rootAlive(proc, pid) && known.size === 0 && unverifiedMembers.size === 0) unknownTree = false;
  } catch (err) {
    tableError = err;
    unknownTree = true;
    for (const d of known.values()) unverifiedMembers.set(d.pid, d);
    members.clear();
    logError(
      `[process-tree] ${label} ${pid}: ${err.message} — only the ${label} itself will be stopped; ` +
        "any process it started may keep running. Check them with Task Manager or `ps`."
    );
  }

  const signal = (p, sig) => {
    try {
      if (p === pid && proc) {
        if (!rootAlive(proc, pid)) return false;
        return proc.kill(sig) !== false;
      } else {
        process.kill(p, sig);
      }
      return true;
    } catch (err) {
      if (err.code !== "ESRCH") {
        logError(`[process-tree] ${sig} to pid ${p} (${label} ${pid}) failed: ${err.message}`);
      }
      return false;
    }
  };
  const alive = (p) => (p === pid ? rootAlive(proc, pid) : pidAlive(p));
  const waitAllGone = async (pids, ms) => {
    const deadline = Date.now() + ms;
    while (Date.now() < deadline) {
      if (!pids.some(alive)) return true;
      await new Promise((r) => setTimeout(r, POLL_MS));
    }
    return !pids.some(alive);
  };

  const all = () => [pid, ...members.keys()];
  const observed = () => [...new Set([...all(), ...unverifiedMembers.keys()])];
  const killed = [];
  for (const p of all()) {
    if (alive(p) && signal(p, "SIGTERM")) killed.push(p);
  }
  if (killed.length) {
    log(`[process-tree] SIGTERM sent to ${label} ${pid} and ${killed.length - (killed.includes(pid) ? 1 : 0)} descendant(s)`);
  }

  const finish = (survivors, verified) => {
    if (!rootAlive(proc, pid)) {
      for (const memberPid of known.keys()) {
        if (!pidAlive(memberPid)) known.delete(memberPid);
      }
      for (const memberPid of unverifiedMembers.keys()) {
        if (!pidAlive(memberPid)) unverifiedMembers.delete(memberPid);
      }
      if (!tableError && known.size === 0 && unverifiedMembers.size === 0) unknownTree = false;
      verified = !unknownTree && !tableError && survivors.length === 0;
    }
    const result = { killed, survivors: [...new Set(survivors)], verified };
    if (proc) {
      if (verified) pendingTreeState.delete(proc);
      else pendingTreeState.set(proc, { descendants: [...known.values()], unknown: unknownTree });
    }
    return result;
  };

  if (await waitAllGone(observed(), graceMs)) {
    const survivors = [...unverifiedMembers.keys()].filter(pidAlive);
    return finish(survivors, !unknownTree && !tableError && survivors.length === 0);
  }

  if (platform === "win32") {
    // SIGTERM was already TerminateProcess, so a member still listed is one
    // that could not be ended or a pid already reused: only the root, through
    // its handle, is worth a second try. Skipping the re-read also keeps a
    // slow PowerShell from eating the quit's time limit.
    for (const [memberPid, command] of members) {
      if (alive(memberPid)) unverifiedMembers.set(memberPid, { pid: memberPid, command });
    }
    members.clear();
  } else if (!tableError) {
    try {
      absorb(await readTable());
    } catch (err) {
      // Without a fresh table a member's pid may already belong to a stranger.
      for (const [memberPid, command] of members) unverifiedMembers.set(memberPid, { pid: memberPid, command });
      members.clear();
      unknownTree = true;
      logError(
        `[process-tree] ${label} ${pid}: re-reading the tree before SIGKILL failed (${err.message}); ` +
          `only the ${label} itself gets SIGKILL — any process it started may keep running.`
      );
    }
  }
  const stubborn = all().filter(alive);
  for (const p of stubborn) {
    if (signal(p, "SIGKILL") && !killed.includes(p)) killed.push(p);
  }
  log(`[process-tree] SIGKILL sent to ${stubborn.length} process(es) of ${label} ${pid} that ignored SIGTERM`);

  await waitAllGone([...stubborn, ...unverifiedMembers.keys()], forceWaitMs);
  const survivors = [...new Set([...stubborn.filter(alive), ...[...unverifiedMembers.keys()].filter(pidAlive)])];
  if (survivors.length) {
    logError(
      `[process-tree] ${label} ${pid}: pid(s) ${survivors.join(", ")} still running ${forceWaitMs} ms after SIGKILL — ` +
        "end them with Task Manager or `kill -9` before relaunching GAIA."
    );
  }
  return finish(survivors, !unknownTree && !tableError && survivors.length === 0);
}

/** System32's taskkill by absolute path; a bare name would search the working folder first. */
function taskkillExe(env = process.env, exists = fs.existsSync) {
  const root = env.SystemRoot || env.SYSTEMROOT;
  if (!root) throw new Error("SystemRoot is not set, so taskkill.exe cannot be located.");
  const exe = path.win32.join(root, "System32", "taskkill.exe");
  if (!exists(exe)) throw new Error(`taskkill.exe not found at ${exe}`);
  return exe;
}

module.exports = {
  taskkillExe,
  pidAlive,
  listTimeoutMs,
  worstCaseKillMs,
  killProcessTree,
  listDescendants,
  listProcesses,
  descendantsFromTable,
  isSharedServer,
  parsePosixTable,
  parseWindowsTable,
};
