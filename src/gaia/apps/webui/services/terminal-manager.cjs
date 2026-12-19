// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * GAIA Agent UI — the terminal panel's shells.
 *
 * Each tab in the panel is one real shell (PowerShell on Windows, the user's
 * login shell elsewhere) run under a pseudo-terminal in this process. The
 * renderer draws it and sends keystrokes; nothing here runs a command on its
 * own. Only the app window may open one: the web build has no preload, so a
 * browser tab or the phone link has no route to a shell.
 *
 * Channels (renderer → main):
 *   terminal:open        invoke {cwd?, cols, rows} → {id, shellName, cwd, integrated}
 *   terminal:write       send   {id, data}
 *   terminal:resize      send   {id, cols, rows}
 *   terminal:close       invoke id
 *   terminal:agent-runs  invoke enabled → [{id, sessionId, display, running, exitCode, screen}]
 *                        Says whether GAIA may run its commands here, and lists the ones running.
 * Events (main → renderer): terminal:data {id, data}, terminal:exit {id, exitCode},
 *   terminal:agent {kind: "start"|"end"|"reveal", ...}; start and reveal name the chat
 *
 * A shell GAIA knows (PowerShell, bash, zsh) is started with a prompt hook that
 * prints `OSC 133 ; D ; <exit code>` after each command, which is how the panel
 * says "Finished" or "Failed". Any other shell runs without it (`integrated`
 * is false) and the panel shows no status for it.
 *
 * GAIA's own commands (`agent`, below) arrive over the desktop bridge
 * (browser-pane/bridge-server.cjs, op "terminal"), from the backend or from a
 * sidecar agent alike. Each runs as one process, never a shell that reads
 * more, and is mirrored into the panel's GAIA tab. A headless terminal here
 * models its screen, so what GAIA is told it printed does not depend on the
 * window: a reload, or a hidden panel, changes nothing for the command.
 */

"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");
const { execFile, execFileSync } = require("child_process");
const { taskkillExe } = require("./process-tree.cjs");

const OPEN = "terminal:open";
const WRITE = "terminal:write";
const RESIZE = "terminal:resize";
const CLOSE = "terminal:close";
const AGENT_RUNS = "terminal:agent-runs";
const DATA = "terminal:data";
const EXIT = "terminal:exit";
const AGENT = "terminal:agent";

const MAX_TERMINALS = 8;

/** The size GAIA's commands start at; the GAIA tab resizes them to fit once shown. */
const AGENT_COLS = 120;
const AGENT_ROWS = 30;
/** How much of a command's output the screen model keeps. */
const AGENT_SCROLLBACK = 5000;
/** The most lines of output in one answer; the agent trims further for the model. */
const MAX_OUTPUT_LINES = 2000;
/** The longest a single read waits; the agent reads in short slices so its Stop is prompt. */
const MAX_READ_WAIT_MS = 5000;
/** ConPTY can report an exit before the last output arrives. */
const EXIT_SETTLE_MS = 150;
/** A command handed back to the agent is stopped here this long past its time limit; the agent's own check comes first. */
const LIMIT_GRACE_MS = 2000;
const MAX_INPUT_CHARS = 2000;
const COMMAND_DONE = /\x1b\]133;D;-?\d+\x07/;

/** Mirrors `is_internal_secret` in src/gaia/env.py: GAIA's own credentials stay out of a shell. */
const INTERNAL_SECRETS = new Set([
  "GAIA_MODEL_BROKER_TOKEN",
  "GAIA_MODEL_BROKER_TOKEN_FILE",
  "GAIA_HOST_CUSTODY_SECRET",
  "GAIA_HOST_KEYCHAIN_SECRET_FILE",
  "GAIA_ENGINEERING_TOKEN",
]);
const SIDECAR_TOKEN = /^GAIA_[A-Z0-9_]+_SIDECAR_TOKEN(_FILE)?$/;

/** How long a stopped command's processes get to exit before they are killed outright. */
const KILL_GRACE_MS = 2000;

/**
 * End a command and everything it started, as a hidden command is ended
 * (terminate_process_tree in shell_tools.py). A pseudo-terminal's own kill
 * reaches only one process: a server it spawned, or one that ignores SIGHUP,
 * would outlive the Stop.
 */
function killProcessTree(pid, platform = process.platform, then = () => {}) {
  if (platform === "win32") {
    let taskkill;
    try {
      taskkill = taskkillExe();
    } catch (error) {
      console.error(`[terminal] Could not end process tree ${pid}: ${error.message}`);
      then();
      return;
    }
    // /T follows parent links, so the command itself must still be alive: `then` closes it after.
    execFile(taskkill, ["/T", "/F", "/PID", String(pid)], { windowsHide: true }, (error) => {
      // 128: already gone.
      if (error && error.code !== 128) console.warn(`[terminal] Could not end process tree ${pid}: ${error.message}`);
      then();
    });
    return;
  }
  const signal = (name) => {
    try {
      // node-pty starts each command in its own session, so -pid is its whole group.
      process.kill(-pid, name);
    } catch (error) {
      if (error.code !== "ESRCH") console.warn(`[terminal] Could not send ${name} to process group ${pid}: ${error.message}`);
    }
  };
  signal("SIGTERM");
  setTimeout(() => signal("SIGKILL"), KILL_GRACE_MS).unref();
  then();
}

function isInternalSecret(name) {
  const upper = name.toUpperCase();
  return INTERNAL_SECRETS.has(upper) || SIDECAR_TOKEN.test(upper);
}

// ── Windows PATH ─────────────────────────────────────────────────────────

const MACHINE_ENV_KEY = "HKLM\\SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Environment";
const USER_ENV_KEY = "HKCU\\Environment";

/** The value in `reg query <key> /v Path` output, or "" when the output has none. */
function parseRegPath(output) {
  const match = /^\s*Path\s+REG_(?:EXPAND_)?SZ\s+(.*)$/im.exec(output);
  return match ? match[1].trim() : "";
}

function expandWindowsVars(text, env) {
  const byUpper = new Map(Object.entries(env).map(([k, v]) => [k.toUpperCase(), v]));
  return text.replace(/%([^%;]+)%/g, (whole, name) => byUpper.get(name.toUpperCase()) ?? whole);
}

/**
 * This process's PATH, then whatever Windows' machine and user PATH have that it
 * lacks: a program installed since the app started. The app's own order comes
 * first so a command finds the same program here as when GAIA runs it hidden.
 */
function mergeWindowsPath(machine, user, current, env) {
  const seen = new Set();
  const out = [];
  for (const source of [current, machine, user]) {
    for (const raw of expandWindowsVars(source || "", env).split(";")) {
      const entry = raw.trim();
      const key = entry.replace(/[\\/]+$/, "").toLowerCase();
      if (!entry || seen.has(key)) continue;
      seen.add(key);
      out.push(entry);
    }
  }
  return out.join(";");
}

function readWindowsPath(env, exec = execFileSync) {
  const reg = path.join(env.SystemRoot || env.SYSTEMROOT || "C:\\Windows", "System32", "reg.exe");
  const query = (key) => exec(reg, ["query", key, "/v", "Path"], { encoding: "utf8", windowsHide: true });
  let machine;
  try {
    machine = parseRegPath(query(MACHINE_ENV_KEY));
  } catch (err) {
    throw new Error(
      `The terminal couldn't read this PC's program list (PATH) from the registry: ${err.message}. ` +
        "Restart GAIA and open the terminal again.",
      { cause: err }
    );
  }
  let user = "";
  try {
    user = parseRegPath(query(USER_ENV_KEY));
  } catch (err) {
    // reg.exe exits 1 when the user has no Path value of their own, which is normal.
    if (err.status !== 1) throw err;
  }
  return { machine, user };
}

// ── Shell choice and prompt hooks ────────────────────────────────────────

const POWERSHELL_HOOK = [
  "$Global:__gaiaPrompt = $function:prompt",
  "function Global:prompt {",
  "  $ok = $?; $code = $global:LASTEXITCODE",
  "  $exit = if ($ok) { 0 } elseif ($code) { $code } else { 1 }",
  "  $text = & $Global:__gaiaPrompt",
  "  $global:LASTEXITCODE = $code",
  '  "$([char]27)]133;D;$exit$([char]7)$text"',
  "}",
].join("\n");

const POSIX_HOOK = "printf '\\033]133;D;%s\\007' \"$__gaia_code\"";

const BASH_RC = [
  // macOS terminals start login shells; --rcfile can't be one, so read what a login shell reads.
  'if [ "$(uname)" = Darwin ]; then',
  "  [ -f /etc/profile ] && . /etc/profile",
  "  if [ -f ~/.bash_profile ]; then . ~/.bash_profile; elif [ -f ~/.profile ]; then . ~/.profile; fi",
  "elif [ -f ~/.bashrc ]; then . ~/.bashrc; fi",
  `__gaia_prompt() { local __gaia_code=$?; ${POSIX_HOOK}; return $__gaia_code; }`,
  'PROMPT_COMMAND="__gaia_prompt${PROMPT_COMMAND:+;$PROMPT_COMMAND}"',
  "",
].join("\n");

// zsh reads each startup file from ZDOTDIR; ours hand over to the user's own, which may move ZDOTDIR again.
const zshFile = (name, extra = "") =>
  [
    `if [ -f "$GAIA_USER_ZDOTDIR/${name}" ]; then ZDOTDIR="$GAIA_USER_ZDOTDIR"; . "$GAIA_USER_ZDOTDIR/${name}"; GAIA_USER_ZDOTDIR="\${ZDOTDIR:-$GAIA_USER_ZDOTDIR}"; ZDOTDIR="$GAIA_ZDOTDIR"; fi`,
    extra,
    "",
  ].join("\n");
const ZSH_FILES = {
  ".zshenv": zshFile(".zshenv"),
  ".zprofile": zshFile(".zprofile"),
  ".zshrc": zshFile(
    ".zshrc",
    [
      `__gaia_precmd() { local __gaia_code=$?; ${POSIX_HOOK}; return $__gaia_code; }`,
      "precmd_functions=(__gaia_precmd $precmd_functions)",
      'ZDOTDIR="$GAIA_USER_ZDOTDIR"',
    ].join("\n")
  ),
};

function findOnPath(name, pathValue, exists, paths = path) {
  for (const dir of pathValue.split(paths.delimiter)) {
    if (!dir) continue;
    const candidate = paths.join(dir, name);
    if (exists(candidate)) return candidate;
  }
  return null;
}

/**
 * Which shell to start and how.
 *
 * @returns {{file: string, args: string[], env: object, shellName: string, integrated: boolean}}
 */
function resolveShell({ platform, env, hookDir, exists = fs.existsSync, userShell = () => os.userInfo().shell }) {
  if (platform === "win32") {
    // Windows' own path rules, whichever system runs this (tests run it on Linux).
    const pwsh = findOnPath("pwsh.exe", env.PATH || env.Path || "", exists, path.win32);
    const file =
      pwsh ||
      path.win32.join(env.SystemRoot || env.SYSTEMROOT || "C:\\Windows", "System32", "WindowsPowerShell", "v1.0", "powershell.exe");
    const encoded = Buffer.from(POWERSHELL_HOOK, "utf16le").toString("base64");
    return { file, args: ["-NoLogo", "-NoExit", "-EncodedCommand", encoded], env: {}, shellName: "PowerShell", integrated: true };
  }
  const file = env.SHELL || userShell();
  if (!file) {
    throw new Error("The terminal couldn't tell which shell you use: SHELL is not set and your account lists none.");
  }
  const shellName = path.basename(file);
  if (shellName === "bash") {
    return { file, args: ["--rcfile", path.join(hookDir, "bashrc"), "-i"], env: {}, shellName, integrated: true };
  }
  if (shellName === "zsh") {
    const zdotdir = path.join(hookDir, "zsh");
    return {
      file,
      // Terminal.app starts login shells, which is where macOS builds PATH.
      args: platform === "darwin" ? ["-l", "-i"] : ["-i"],
      env: { ZDOTDIR: zdotdir, GAIA_ZDOTDIR: zdotdir, GAIA_USER_ZDOTDIR: env.ZDOTDIR || env.HOME || os.homedir() },
      shellName,
      integrated: true,
    };
  }
  return { file, args: platform === "darwin" ? ["-l"] : [], env: {}, shellName, integrated: false };
}

function writeHookFiles(hookDir) {
  fs.mkdirSync(path.join(hookDir, "zsh"), { recursive: true });
  fs.writeFileSync(path.join(hookDir, "bashrc"), BASH_RC);
  for (const [name, text] of Object.entries(ZSH_FILES)) {
    fs.writeFileSync(path.join(hookDir, "zsh", name), text);
  }
}

// ── The manager ──────────────────────────────────────────────────────────

/** An error the desktop bridge reports with its own code (browser-pane/bridge-error.cjs shape). */
class TerminalError extends Error {
  /** @param {string} code @param {string} message */
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}

/**
 * A prompt that asks for a secret. GAIA never types into one; the panel opens
 * so the user can. Python's `_SECRET_PROMPT` in shell_tools.py is the same rule.
 */
const SECRET_PROMPT =
  /pass(word|phrase|code)|secret|\btoken\b|\botp\b|\bpin\b|verification code|one[- ]time|2fa|two[- ]factor|api[ _-]?key/i;

/** Set on every command GAIA runs here, so a program can tell GAIA started it (gaia.computer.origin). */
const AGENT_SHELL_ENV = "GAIA_AGENT_SHELL";

/** How much of what GAIA typed into a command is kept, to read a word it typed in pieces. */
const TYPED_TAIL_CHARS = 400;

/** Text with only its letters and digits, lower case: quotes, spaces and hyphens can't hide a word. */
const lettersOf = (text) => String(text || "").toLowerCase().replace(/[^a-z0-9]+/g, "");

/** Whether text is about turning computer use on, which only a person does. */
function aboutComputerUse(text) {
  const letters = lettersOf(text);
  return letters.includes("computeruse") || letters.includes("keepiton");
}

const PERSON_ONLY =
  "Only the user turns computer use on, so GAIA does not type into a command that is about it. " +
  "The user does it in Settings > Permissions > Computer use, or from their own terminal outside GAIA.";

/** The first row of the line that row `y` belongs to: a long line wraps onto rows below it. */
function lineStart(buffer, y) {
  let row = y;
  while (row > 0 && buffer.getLine(row)?.isWrapped) row--;
  return row;
}

/** The screen's logical lines from `start` up to (not including) `end`, wrapped rows joined. */
function readLines(term, start, end) {
  const buffer = term.buffer.active;
  const lines = [];
  for (let y = Math.max(0, start); y < end; y++) {
    const line = buffer.getLine(y);
    if (!line) continue;
    const text = line.translateToString(true);
    if (line.isWrapped && lines.length > 0) lines[lines.length - 1] += text;
    else lines.push(text);
  }
  return lines;
}

/**
 * @param {object} deps
 * @param {{spawn: Function}} deps.pty  node-pty.
 * @param {object} deps.ipcMain
 * @param {(sender: object) => boolean} deps.isTrustedSender  True only for the app window's own page.
 * @param {string} deps.hookDir  A writable folder for the bash and zsh prompt hooks.
 * @param {new (options: object) => object} [deps.HeadlessTerminal]  @xterm/headless's Terminal.
 * @param {() => object | null} [deps.windowContents]  The app window's page, where GAIA's commands are shown.
 */
function createTerminalManager({
  pty,
  ipcMain,
  isTrustedSender,
  hookDir,
  HeadlessTerminal = null,
  windowContents = () => null,
  platform = process.platform,
  env = process.env,
  homedir = os.homedir,
  isDirectory = (p) => fs.statSync(p, { throwIfNoEntry: false })?.isDirectory() === true,
  windowsPath = readWindowsPath,
  writeHooks = writeHookFiles,
  killTree = (pid, then) => killProcessTree(pid, platform, then),
  now = Date.now,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
}) {
  // Paths of the PC this serves; tests run one platform's rules on another.
  const hostPath = platform === "win32" ? path.win32 : path.posix;
  /** Absolute on this platform: on Windows a drive or a share, never a path from the current drive's root. */
  const absolute = (p) => hostPath.isAbsolute(p) && (platform !== "win32" || /^([A-Za-z]:[\\/]|[\\/]{2})/.test(p));
  /** @type {Map<string, {proc: object, sender: object | null, integrated: boolean, hooked: boolean, running: boolean, tail: string, agent?: object}>} */
  const terminals = new Map();
  const watched = new WeakSet();
  let nextId = 1;
  let hooksWritten = false;
  /** The window says whether GAIA may run its commands here (off until it does). */
  let agentRunsEnabled = false;

  function requireTrusted(event) {
    if (!isTrustedSender(event.sender)) {
      throw new Error("Only the GAIA app window can use the terminal.");
    }
  }

  function owned(event, id) {
    const term = terminals.get(id);
    return term && term.sender === event.sender ? term : null;
  }

  function buildEnv(shellEnv) {
    const out = {};
    // Names the user keeps from every program GAIA starts (GAIA_CHILD_ENV_DENY, as in src/gaia/env.py).
    const denied = new Set((env.GAIA_CHILD_ENV_DENY || "").toUpperCase().split(/[,\s]+/).filter(Boolean));
    for (const [name, value] of Object.entries(env)) {
      if (value === undefined || isInternalSecret(name) || denied.has(name.toUpperCase())) continue;
      if (name !== "ELECTRON_RUN_AS_NODE") out[name] = value;
    }
    if (platform === "win32") {
      const { machine, user } = windowsPath(env);
      const current = env.PATH || env.Path || "";
      for (const name of Object.keys(out)) if (name.toUpperCase() === "PATH") delete out[name];
      out.Path = mergeWindowsPath(machine, user, current, env);
    }
    return { ...out, ...shellEnv, TERM_PROGRAM: "GAIA" };
  }

  function closeAllFor(sender) {
    for (const [id, term] of terminals) {
      // GAIA's commands belong to this process, not the page: a reload re-shows them.
      if (term.sender === sender && !term.agent) kill(id);
    }
  }

  function watch(sender) {
    if (!sender || watched.has(sender)) return;
    watched.add(sender);
    sender.once("destroyed", () => closeAllFor(sender));
    // A reload forgets the panel's tabs, so their shells must not outlive it.
    sender.on("did-start-navigation", (_e, _url, isInPlace, isMainFrame) => {
      if (isMainFrame && !isInPlace) closeAllFor(sender);
    });
  }

  function send(sender, channel, payload) {
    if (sender && !sender.isDestroyed()) sender.send(channel, payload);
  }

  function kill(id) {
    const term = terminals.get(id);
    if (!term) return;
    terminals.delete(id);
    // GAIA's command takes what it started with it. A user's tab does not: closing it
    // must not end an app they launched from it.
    if (term.agent) {
      killTree(term.proc.pid, () => term.proc.kill());
      term.agent.end(null, true);
      return;
    }
    term.proc.kill();
  }

  function open(event, options = {}) {
    requireTrusted(event);
    const { cwd, cols, rows } = options;
    if (!Number.isInteger(cols) || !Number.isInteger(rows) || cols < 2 || rows < 1) {
      throw new TypeError(`A terminal needs a size in whole columns and rows, got ${cols}x${rows}.`);
    }
    if (cwd !== undefined && typeof cwd !== "string") {
      throw new TypeError(`The terminal's start folder must be a path, got ${typeof cwd}.`);
    }
    if (terminals.size >= MAX_TERMINALS) {
      throw new Error(`GAIA keeps at most ${MAX_TERMINALS} terminal tabs open. Close one to open another.`);
    }
    const startIn = cwd || homedir();
    if (!isDirectory(startIn)) {
      throw new Error(`The terminal can't start in ${startIn}: that folder doesn't exist.`);
    }
    if (platform !== "win32" && !hooksWritten) {
      writeHooks(hookDir);
      hooksWritten = true;
    }
    const baseEnv = buildEnv({});
    const shell = resolveShell({ platform, env: baseEnv, hookDir });
    const proc = pty.spawn(shell.file, shell.args, {
      name: "xterm-256color",
      cols,
      rows,
      cwd: startIn,
      env: { ...baseEnv, ...shell.env },
    });

    const id = track(proc, event.sender, { integrated: shell.integrated, running: false });
    return { id, shellName: shell.shellName, cwd: startIn, integrated: shell.integrated };
  }

  /** Register a started process as a terminal and pass its output and exit to the window. */
  function track(proc, sender, { integrated, running, agent = undefined }) {
    const id = `t${nextId++}`;
    const term = { proc, sender, integrated, hooked: false, running, tail: "", agent };
    terminals.set(id, term);
    watch(sender);

    proc.onData((data) => {
      if (term.integrated) {
        // A marker can straddle two chunks; carry an unfinished one into the next.
        const text = term.tail + data;
        if (COMMAND_DONE.test(text)) {
          term.hooked = true;
          term.running = false;
        }
        const esc = text.lastIndexOf("\x1b");
        const unfinished = esc !== -1 && text.length - esc < 24 && !text.includes("\x07", esc);
        term.tail = unfinished ? text.slice(esc) : "";
      }
      if (term.agent) term.agent.screen.write(data);
      send(term.sender, DATA, { id, data });
    });
    proc.onExit(({ exitCode }) => {
      if (!terminals.delete(id)) return; // closed on purpose
      if (term.agent) {
        term.agent.end(exitCode, false);
        return;
      }
      send(term.sender, EXIT, { id, exitCode });
    });
    return id;
  }

  function write(event, { id, data } = {}) {
    const term = owned(event, id);
    if (!term || typeof data !== "string") return;
    // Until its first marker the hook is unproven: startup files may have replaced the shell.
    if (term.hooked && /[\r\n]/.test(data)) term.running = true;
    term.proc.write(data);
  }

  function resize(event, { id, cols, rows } = {}) {
    const term = owned(event, id);
    if (!term || !Number.isInteger(cols) || !Number.isInteger(rows) || cols < 2 || rows < 1) return;
    term.proc.resize(cols, rows);
    if (term.agent) term.agent.screen.resize(cols, rows);
  }

  function close(event, id) {
    requireTrusted(event);
    if (owned(event, id)) kill(id);
  }

  // ── GAIA's own commands ────────────────────────────────────────────────

  /** @type {Map<string, object>} Each chat's latest command, until its end has been read. */
  const agentRuns = new Map();

  const isStringMap = (value) =>
    value !== null &&
    typeof value === "object" &&
    !Array.isArray(value) &&
    Object.values(value).every((v) => typeof v === "string");

  function runFor(sessionId, runId) {
    const run = agentRuns.get(sessionId);
    if (!run || run.id !== runId) {
      throw new TerminalError(
        "no_such_run",
        "That command is not running in GAIA's terminal. It may have ended, or GAIA desktop was restarted."
      );
    }
    return run;
  }

  /** What the command printed since the last answer; the next answer starts where this one ends. */
  function outputSince(run) {
    const { screen } = run;
    const buffer = screen.buffer.active;
    const cursorLine = buffer.baseY + buffer.cursorY;
    // A cleared screen can take the marker with it. Lines only ever leave the
    // screen upwards, so everything from the lines scrolled off since then is this command's.
    const marked = run.from && !run.from.isDisposed ? run.from.line : -1;
    // The marker goes when its line does: dropped from a full scrollback (more was printed than is
    // kept), or erased with the history (ESC[3J). Either way, every line still kept is new.
    const trimmed = marked < 0 && buffer.length >= AGENT_SCROLLBACK + screen.rows;
    const start = marked >= 0 ? marked : 0;
    // While it runs, the cursor's line may be half printed: it goes in the next answer, whole.
    const end = run.ended ? cursorLine + 1 : Math.max(start, lineStart(buffer, cursorLine));
    const all = readLines(screen, start, end);
    const lines = all.slice(-MAX_OUTPUT_LINES).map((line) => line.trimEnd());
    while (lines.length > 0 && lines[lines.length - 1] === "") lines.pop();
    // A clear leaves the rest of the old screen blank above the new output.
    while (lines.length > 0 && lines[0] === "") lines.shift();
    if (lines.length > 0 && (trimmed || all.length > MAX_OUTPUT_LINES)) {
      lines.unshift(`[Earlier output since the last read is not kept; these are its last ${lines.length} lines.]`);
    }
    run.from?.dispose();
    // The next answer starts where this one stopped (an offset from the cursor's line).
    run.from = screen.registerMarker(run.ended ? 0 : end - cursorLine) ?? null;
    return lines.length > 0 ? `${lines.join("\n")}\n` : "";
  }

  /** The cursor's whole line, wrapped rows and all: a long prompt still reads as one. */
  function lastLine(run) {
    const buffer = run.screen.buffer.active;
    const y = buffer.baseY + buffer.cursorY;
    return (readLines(run.screen, lineStart(buffer, y), y + 1)[0] || "").trimEnd();
  }

  /** The screen's whole text, for a reloaded window to show again. */
  function transcript(run) {
    const buffer = run.screen.buffer.active;
    const lines = readLines(run.screen, 0, buffer.baseY + buffer.cursorY + 1).map((line) => line.trimEnd());
    while (lines.length > 0 && lines[lines.length - 1] === "") lines.pop();
    return lines.join("\r\n");
  }

  /** The screen model has drawn everything the process printed. */
  const drawn = (run) => new Promise((resolve) => run.screen.write("", resolve));

  /** An answer about the command: output since the last one, and where it stands. */
  async function answer(run) {
    await drawn(run);
    const reply = {
      output: outputSince(run),
      exitCode: run.ended ? run.exitCode : null,
      running: !run.ended,
      stopped: run.ended ? run.stopped : false,
      lastLine: run.ended ? "" : lastLine(run),
      ...(run.timedOut ? { timedOut: true } : {}),
    };
    // Its end has been reported; the next command may start.
    if (run.ended && agentRuns.get(run.sessionId) === run) agentRuns.delete(run.sessionId);
    return reply;
  }

  /** The command's end, or `ms` passing, whichever is first. */
  function waitForEnd(run, ms) {
    if (run.ended || ms <= 0) return Promise.resolve();
    return new Promise((resolve) => {
      const timer = setTimer(done, ms);
      function done() {
        clearTimer(timer);
        run.waiters.delete(done);
        resolve();
      }
      run.waiters.add(done);
    });
  }

  function validateSpec(spec) {
    const { file, args, env: added, pathPrepend, cwd, display, timeoutSeconds } = spec;
    if (typeof file !== "string" || !file) {
      throw new TerminalError("bad_request", "A command to run in the terminal needs a program to start.");
    }
    // Windows takes a ready-made command line; everywhere else it is a list of arguments.
    const argsOk = typeof args === "string" ? platform === "win32" : Array.isArray(args) && args.every((a) => typeof a === "string");
    if (!argsOk) {
      throw new TerminalError("bad_request", "A terminal command's arguments must be a list of strings (or one command line on Windows).");
    }
    if (!isStringMap(added) || !Array.isArray(pathPrepend) || !pathPrepend.every((p) => typeof p === "string")) {
      throw new TerminalError(
        "bad_request",
        "A terminal command's environment must be names and values, and its PATH additions a list of folders."
      );
    }
    if (typeof display !== "string" || display.length > 4000) {
      throw new TerminalError("bad_request", "A terminal command needs the line it shows the user, of at most 4000 characters.");
    }
    if (!Number.isFinite(timeoutSeconds) || timeoutSeconds <= 0 || timeoutSeconds > 24 * 3600) {
      throw new TerminalError("bad_request", "A terminal command needs a time limit in seconds.");
    }
    // Relative, either would be found from this app's folder and PATH, not the command's.
    if (!absolute(file)) {
      throw new TerminalError("bad_request", `A terminal command's program must be an absolute path, got ${JSON.stringify(file)}.`);
    }
    if (typeof cwd !== "string" || !absolute(cwd)) {
      throw new TerminalError("bad_request", `A terminal command's folder must be an absolute path, got ${JSON.stringify(cwd)}.`);
    }
    if (!isDirectory(cwd)) {
      throw new TerminalError("bad_request", `The command can't run in ${cwd}: that folder doesn't exist.`);
    }
  }

  /**
   * Run one of GAIA's approved commands for `sessionId`: a single process, not
   * a shell that reads more. The agent has already checked and approved it; it
   * sends the exact program, arguments and folder it would otherwise start
   * itself. `env` holds only what it adds for this command, laid over a fresh
   * copy of this PC's environment, and `pathPrepend` goes in front of its PATH.
   */
  function agentRun(sessionId, spec) {
    if (!agentRunsEnabled) {
      throw new TerminalError("terminal_off", "GAIA desktop is not running GAIA's commands in its terminal.");
    }
    if (!HeadlessTerminal) {
      throw new TerminalError("internal", "This build of GAIA desktop has no screen model for GAIA's commands.");
    }
    const current = agentRuns.get(sessionId);
    if (current) {
      // An end GAIA has not read would be lost under the next command.
      throw new TerminalError(
        "terminal_busy",
        current.ended || current.ending
          ? `'${current.display}' has ended, but GAIA has not read how. Call read_terminal for its result before running another command there.`
          : `'${current.display}' is still running in the terminal for this chat. Read its output, or stop it, before running another command there.`
      );
    }
    validateSpec(spec);
    if (terminals.size >= MAX_TERMINALS) {
      throw new TerminalError("terminal_busy", `GAIA keeps at most ${MAX_TERMINALS} terminals open. Close one to run this command.`);
    }
    const base = buildEnv({});
    if (platform === "win32") {
      // Windows names are one name in any case: the command's value replaces this PC's, never sits beside it.
      const added = new Set(Object.keys(spec.env).map((name) => name.toUpperCase()));
      for (const name of Object.keys(base)) if (added.has(name.toUpperCase())) delete base[name];
    }
    const commandEnv = { ...base, ...spec.env };
    // Whatever the command asked for, what it starts can tell GAIA started it.
    for (const name of Object.keys(commandEnv)) if (name.toUpperCase() === AGENT_SHELL_ENV) delete commandEnv[name];
    commandEnv[AGENT_SHELL_ENV] = "1";
    const pathName = Object.keys(commandEnv).find((key) => key.toUpperCase() === "PATH") || "PATH";
    let entries = [...spec.pathPrepend, ...String(commandEnv[pathName] || "").split(hostPath.delimiter)].filter(Boolean);
    // As the agent does for a read it runs unasked: nothing on PATH may mean the command's own folder.
    if (spec.pathAbsoluteOnly) {
      const kept = entries.filter((entry) => absolute(entry));
      // As _segment_env does: with none left, an empty PATH would itself mean the current folder.
      if (kept.length > 0) entries = kept;
    }
    commandEnv[pathName] = entries.join(hostPath.delimiter);
    const screen = new HeadlessTerminal({
      cols: AGENT_COLS,
      rows: AGENT_ROWS,
      scrollback: AGENT_SCROLLBACK,
      allowProposedApi: true,
      // A program that clears the screen (every new process does on Windows) pushes
      // what was there into the scrollback instead of erasing it.
      scrollOnEraseInDisplay: true,
    });
    const run = {
      id: "",
      sessionId,
      display: spec.display,
      startedAt: now(),
      screen,
      // Fixed at the start: the command line never changes under a running command.
      personOnly: aboutComputerUse([spec.display, ...[].concat(spec.args || []), spec.env?.GAIA_SHELL_COMMAND].join(" ")),
      typed: "",
      from: screen.registerMarker(0) ?? null,
      ended: false,
      exitCode: null,
      stopped: false,
      waiters: new Set(),
      abandon: null,
      end: (exitCode, stopped) => {
        if (run.ended || run.ending) return;
        run.ending = true;
        const finish = () => {
          run.ended = true;
          run.exitCode = stopped ? null : exitCode;
          run.stopped = stopped;
          clearTimer(run.abandon);
          send(run.sender, AGENT, { kind: "end", id: run.id, exitCode: run.exitCode, stopped });
          for (const wake of [...run.waiters]) wake();
        };
        // Output can trail an exit; a stop has nothing more to wait for.
        if (stopped) finish();
        else setTimer(finish, EXIT_SETTLE_MS);
      },
    };
    const contents = windowContents();
    run.sender = contents && !contents.isDestroyed() ? contents : null;
    const proc = pty.spawn(spec.file, spec.args, {
      name: "xterm-256color",
      cols: AGENT_COLS,
      rows: AGENT_ROWS,
      cwd: spec.cwd,
      env: commandEnv,
    });
    run.id = track(proc, run.sender, { integrated: false, running: true, agent: run });
    // Its time limit holds after it is handed back, and if the agent never comes back.
    run.abandon = setTimer(() => {
      run.timedOut = true;
      kill(run.id);
    }, spec.timeoutSeconds * 1000 + LIMIT_GRACE_MS);
    agentRuns.set(sessionId, run);
    send(run.sender, AGENT, { kind: "start", id: run.id, sessionId, display: spec.display });
    return { runId: run.id };
  }

  /** What the command has printed since the last answer, waiting up to `waitMs` for it to end. */
  async function agentRead(sessionId, runId, waitMs) {
    const run = runFor(sessionId, runId);
    await waitForEnd(run, Math.min(Math.max(0, waitMs), MAX_READ_WAIT_MS));
    return answer(run);
  }

  /** Type into the command. The agent reads what follows separately. */
  async function agentInput(sessionId, runId, data) {
    const run = runFor(sessionId, runId);
    if (typeof data !== "string" || data.length === 0 || data.length > MAX_INPUT_CHARS + 1) {
      throw new TerminalError("bad_request", `What to type must be text of at most ${MAX_INPUT_CHARS} characters.`);
    }
    // The prompt it is about to answer may have only just arrived: judge the screen with it drawn.
    await drawn(run);
    if (run.ended || run.ending) return { typed: false };
    if (SECRET_PROMPT.test(lastLine(run))) {
      throw new TerminalError(
        "secret_prompt",
        "The command is asking for a secret. GAIA does not type passwords, codes or keys; the user types it in the terminal."
      );
    }
    // Not the gate (the command itself refuses under GAIA_AGENT_SHELL), a second lock on the same door.
    const typed = (run.typed + data).slice(-TYPED_TAIL_CHARS);
    if (run.personOnly || aboutComputerUse(typed) || aboutComputerUse(lastLine(run))) {
      throw new TerminalError("person_only", PERSON_ONLY);
    }
    run.typed = typed;
    terminals.get(run.id)?.proc.write(data);
    return { typed: true };
  }

  /** Stop the command and return what it printed since the last answer. */
  async function agentStop(sessionId, runId) {
    const run = runFor(sessionId, runId);
    if (!run.ended && !run.ending) kill(run.id);
    // It had already exited: report that end, once its last output has arrived.
    await waitForEnd(run, EXIT_SETTLE_MS * 2);
    return answer(run);
  }

  /** Whether GAIA may run commands here, and this chat's command whose end it has not read, if any. */
  function agentStatus(sessionId) {
    const run = agentRuns.get(sessionId);
    // A run that ended unread is still reported: its exit code is the agent's to collect.
    const live = run
      ? { runId: run.id, display: run.display, seconds: (now() - run.startedAt) / 1000, ended: run.ended || Boolean(run.ending) }
      : null;
    return { enabled: agentRunsEnabled && Boolean(HeadlessTerminal), liveRun: live };
  }

  /** Open the panel on GAIA's tab: a command is waiting for the user. */
  function agentReveal(sessionId) {
    const run = agentRuns.get(sessionId);
    const contents = windowContents();
    send(contents && !contents.isDestroyed() ? contents : null, AGENT, { kind: "reveal", id: run ? run.id : null, sessionId });
    return { revealed: Boolean(run) };
  }

  /** The window's switch, and the commands it should show (after a reload, the ones already running). */
  async function listForWindow(event, enabled) {
    requireTrusted(event);
    if (typeof enabled !== "boolean") throw new TypeError("Say whether GAIA may run its commands in the terminal.");
    agentRunsEnabled = enabled;
    const shown = [];
    for (const run of agentRuns.values()) {
      run.sender = event.sender;
      const term = terminals.get(run.id);
      if (term) term.sender = event.sender;
      await drawn(run);
      shown.push({
        id: run.id,
        sessionId: run.sessionId,
        display: run.display,
        running: !run.ended,
        exitCode: run.exitCode,
        stopped: run.stopped,
        screen: transcript(run),
      });
    }
    return shown;
  }

  function registerIpcHandlers() {
    ipcMain.handle(OPEN, open);
    ipcMain.handle(CLOSE, close);
    ipcMain.handle(AGENT_RUNS, listForWindow);
    ipcMain.on(WRITE, write);
    ipcMain.on(RESIZE, resize);
  }

  return {
    registerIpcHandlers,
    agent: {
      run: agentRun,
      read: agentRead,
      input: agentInput,
      stop: agentStop,
      status: agentStatus,
      reveal: agentReveal,
    },
    /** Tabs whose shell reported no end to the last command entered, and GAIA's commands still running. */
    busyCount: () => [...terminals.values()].filter((t) => t.running).length,
    destroy: () => {
      for (const id of [...terminals.keys()]) kill(id);
    },
  };
}

/**
 * Start the terminal, or return null when its native parts don't load on this computer.
 * Then opening a tab shows why and GAIA's commands run hidden; the rest of the app starts as usual.
 * @param {object} options  createTerminalManager's options, with loadPty/loadHeadless in place of pty/HeadlessTerminal
 * @param {() => object} options.loadPty
 * @param {() => Function} options.loadHeadless
 * @param {(message: string) => void} options.log
 */
function startTerminalService({ loadPty, loadHeadless, log, ...options }) {
  const { ipcMain } = options;
  try {
    const manager = createTerminalManager({ ...options, pty: loadPty(), HeadlessTerminal: loadHeadless() });
    manager.registerIpcHandlers();
    return manager;
  } catch (err) {
    const reason =
      `The terminal can't start on this computer: ${err.message}. ` +
      "Report it at https://github.com/amd/gaia/issues with this message.";
    log(reason);
    ipcMain.handle(OPEN, async () => {
      throw new Error(reason);
    });
    ipcMain.handle(CLOSE, () => undefined);
    ipcMain.handle(AGENT_RUNS, () => []);
    return null;
  }
}

module.exports = {
  CHANNELS: { OPEN, WRITE, RESIZE, CLOSE, AGENT_RUNS, DATA, EXIT, AGENT },
  LIMITS: { MAX_READ_WAIT_MS, MAX_OUTPUT_LINES, MAX_INPUT_CHARS, LIMIT_GRACE_MS, KILL_GRACE_MS },
  MAX_TERMINALS,
  SECRET_PROMPT,
  TerminalError,
  createTerminalManager,
  startTerminalService,
  mergeWindowsPath,
  parseRegPath,
  readWindowsPath,
  resolveShell,
  isInternalSecret,
  killProcessTree,
};
