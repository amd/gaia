// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The browser pane's bridge: how the GAIA agent, in the backend or in a
 * daemon sidecar, reaches the pane. A loopback HTTP server with a bearer
 * token, announced in a discovery file only the user can read.
 *
 * Thin by design. It refuses anything a web page or a rebound DNS name could
 * send, parses each body into a typed op, and hands it to PaneHost. Python's
 * half is gaia/browser/_pane_bridge.py; both test against
 * tests/fixtures/browser_pane/bridge/*.json.
 */

"use strict";

const crypto = require("crypto");
const fs = require("fs");
const http = require("http");
const path = require("path");
const { BridgeError } = require("./bridge-error.cjs");
const { KEYS } = require("./input.cjs");
const { siteOrigin } = require("./navigation-policy.cjs");
const { appendBrowserTrace } = require("./trace-log.cjs");

const TRACED_OPS = new Set(["tabs", "navigate", "act", "evaluate", "screenshot", "dialog", "script"]);
const { envNameAllowed } = require("./dev-servers.cjs");

/** @typedef {import("./contract").BridgeDiscovery} BridgeDiscovery */
/** @typedef {import("./contract").BridgeOp} BridgeOp */

const BRIDGE_PROTOCOL = 1;
/** Env var naming the discovery file for the backend main starts. Python reads it first. */
const DISCOVERY_ENV = "GAIA_BROWSER_PANE_DISCOVERY";
const MAX_BODY_BYTES = 1024 * 1024;
const MAX_SCRIPT_CHARS = 512 * 1024;
const MAX_LOG_LIMIT = 500;
const MAX_SHOT_WIDTH = 4096;
const MAX_TYPED_CHARS = 10000;
const MAX_UPLOAD_FILES = 10;
const MAX_EXPRESSION_CHARS = 2000;
const VIEWPORT_MIN = 200;
const VIEWPORT_MAX = 4000;
const SCROLL_MIN = -5000;
const SCROLL_MAX = 5000;
const MAX_ARGV = 64;
const MAX_READY_MS = 120000;
const TERMINAL_READ_MAX_MS = 5000;
const MAX_TERMINAL_INPUT = 2001;

const STATUS = {
  bad_request: 400,
  unauthorized: 401,
  forbidden: 403,
  unknown_op: 404,
  no_such_tab: 404,
  timeout: 504,
  internal: 500,
};

/**
 * Where the discovery file goes. Dev QA mode and custom `--user-data-dir`
 * launches keep it in their user data dir, so they never overwrite the
 * installed app's file.
 *
 * @param {{ devQa: boolean, customUserData?: boolean, userDataDir: string, gaiaDir: string }} where
 */
function discoveryPath({ devQa, customUserData = false, userDataDir, gaiaDir }) {
  return devQa || customUserData ? path.join(userDataDir, "run", "browser-pane.json") : path.join(gaiaDir, "run", "browser-pane.json");
}

// ── Parsing ─────────────────────────────────────────────────────────────

const bad = (message) => new BridgeError("bad_request", message);

function str(body, key, { max = 4096 } = {}) {
  const v = body[key];
  if (typeof v !== "string" || v === "" || v.length > max) throw bad(`"${key}" must be a non-empty string of at most ${max} characters.`);
  return v;
}

const session = (body) => str(body, "sessionId", { max: 200 });

function tabIdOrActive(body) {
  const v = body.tabId;
  if (v === null || v === undefined) return null;
  if (typeof v !== "string" || v === "") throw bad('"tabId" must be a tab id or null for the active tab.');
  return v;
}

function bool(body, key) {
  if (typeof body[key] !== "boolean") throw bad(`"${key}" must be true or false.`);
  return body[key];
}

function int(body, key, min, max) {
  const v = body[key];
  if (!Number.isInteger(v) || v < min || v > max) throw bad(`"${key}" must be a whole number from ${min} to ${max}.`);
  return v;
}

function oneOf(body, key, values) {
  if (!values.includes(body[key])) throw bad(`"${key}" must be one of ${values.join(", ")}.`);
  return body[key];
}

/** Origins exactly as siteOrigin() spells them; anything looser could widen the scope. */
function origins(body) {
  const v = body.allowedOrigins;
  if (!Array.isArray(v)) throw bad('"allowedOrigins" must be a list of origins.');
  for (const o of v) {
    if (typeof o !== "string" || siteOrigin(o) !== o) {
      throw bad(`"allowedOrigins" holds ${JSON.stringify(o)}, which is not an http(s) origin like https://example.com.`);
    }
  }
  return v;
}

/** An element: { frameId, selector }, with frameId null for the main frame. */
function element(value, key) {
  if (typeof value !== "object" || value === null || Array.isArray(value)) throw bad(`"${key}" must be { frameId, selector }.`);
  const frameId = value.frameId;
  if (frameId !== null && typeof frameId !== "string") throw bad(`"${key}.frameId" must be a frame id or null.`);
  return { frameId, selector: str(value, "selector", { max: 200 }) };
}

function action(body) {
  const a = body.action;
  if (typeof a !== "object" || a === null) throw bad('"action" must be { kind, ... }.');
  const kind = oneOf(a, "kind", ["click", "fill", "press", "scroll", "upload"]);
  const label = typeof a.label === "string" && a.label.trim() ? a.label.trim().slice(0, 80) : undefined;
  const withLabel = (obj) => (label ? { ...obj, label } : obj);
  if (kind === "click") return withLabel({ kind });
  if (kind === "press") return withLabel({ kind, key: oneOf(a, "key", Object.keys(KEYS)) });
  if (kind === "scroll") return withLabel({ kind, deltaY: int(a, "deltaY", SCROLL_MIN, SCROLL_MAX) });
  if (kind === "upload") {
    if (!Array.isArray(a.files) || a.files.length === 0 || a.files.length > MAX_UPLOAD_FILES) {
      throw bad(`"action.files" must be 1 to ${MAX_UPLOAD_FILES} absolute file paths.`);
    }
    const files = a.files.map((p, i) => {
      if (typeof p !== "string" || !p || p.length > 4096 || p.includes("\0") || !path.isAbsolute(p)) {
        throw bad(`"action.files[${i}]" must be an absolute file path.`);
      }
      return p;
    });
    return withLabel({ kind, files });
  }
  if (typeof a.text !== "string" || a.text.length > MAX_TYPED_CHARS) throw bad(`"action.text" must be text of at most ${MAX_TYPED_CHARS} characters.`);
  return withLabel({ kind, text: a.text, pressEnter: bool(a, "pressEnter") });
}

function viewportSize(body) {
  const v = body.size;
  if (v === null) return null;
  if (typeof v !== "object" || Array.isArray(v)) throw bad('"size" must be null or { width, height, mobile }.');
  return { width: int(v, "width", VIEWPORT_MIN, VIEWPORT_MAX), height: int(v, "height", VIEWPORT_MIN, VIEWPORT_MAX), mobile: bool(v, "mobile") };
}

const serverKey = (body) => {
  const key = str(body, "key", { max: 16 });
  if (!/^[0-9a-f]{16}$/.test(key)) throw bad('"key" must be 16 hex digits.');
  return key;
};

/** A dev server as Python resolved it from launch.json: argv only, an absolute cwd, allowed env names. */
function devServerSpec(value) {
  if (typeof value !== "object" || value === null || Array.isArray(value)) throw bad('"spec" must be a dev server spec.');
  const argv = value.argv;
  if (!Array.isArray(argv) || argv.length === 0 || argv.length > MAX_ARGV || !argv.every((a) => typeof a === "string" && a !== "" && a.length <= 4096 && !a.includes("\0"))) {
    throw bad(`"spec.argv" must be 1 to ${MAX_ARGV} non-empty strings.`);
  }
  const cwd = str(value, "cwd");
  if (!path.isAbsolute(cwd)) throw bad('"spec.cwd" must be an absolute folder.');
  const port = int(value, "port", 1024, 65535);
  const env = value.env;
  if (typeof env !== "object" || env === null || Array.isArray(env)) throw bad('"spec.env" must be an object.');
  for (const [k, v] of Object.entries(env)) {
    if (!envNameAllowed(k) || typeof v !== "string" || v.length > 4096) throw bad(`"spec.env" may not set ${JSON.stringify(k)}.`);
  }
  const url = str(value, "url");
  let parsed = null;
  try {
    parsed = new URL(url);
  } catch {
    parsed = null;
  }
  if (!parsed || parsed.protocol !== "http:" || parsed.hostname !== "localhost" || Number(parsed.port) !== port) {
    throw bad(`"spec.url" must be http://localhost:${port}/...`);
  }
  return {
    name: str(value, "name", { max: 64 }),
    argv: argv.slice(),
    cwd,
    port,
    env: { ...env },
    url,
    readyTimeoutMs: int(value, "readyTimeoutMs", 1000, MAX_READY_MS),
  };
}

/** One of GAIA's approved commands, as the agent built it (terminal-manager.cjs runs it). */
function terminalSpec(value) {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw bad('"spec" must be an object.');
  // Absolute paths are checked by the terminal service, which knows the platform's rules.
  const file = str(value, "file", { max: 4096 });
  const cwd = str(value, "cwd", { max: 4096 });
  const args = value.args;
  const argsOk =
    (typeof args === "string" && args.length <= 32768) ||
    (Array.isArray(args) && args.length <= 256 && args.every((a) => typeof a === "string" && a.length <= 32768));
  if (!argsOk) throw bad('"args" must be one command line, or a list of at most 256 arguments.');
  const env = value.env;
  if (!env || typeof env !== "object" || Array.isArray(env) || Object.keys(env).length > 64) {
    throw bad('"env" must be an object of at most 64 names.');
  }
  for (const [name, val] of Object.entries(env)) {
    if (!/^[A-Za-z_][A-Za-z0-9_]{0,127}$/.test(name) || typeof val !== "string" || val.length > 32768) {
      throw bad(`"env" entry ${JSON.stringify(name).slice(0, 60)} is not a name with a text value.`);
    }
  }
  const pathPrepend = value.pathPrepend;
  if (!Array.isArray(pathPrepend) || pathPrepend.length > 32 || !pathPrepend.every((p) => typeof p === "string" && p.length <= 4096)) {
    throw bad('"pathPrepend" must be a list of at most 32 folders.');
  }
  const timeoutSeconds = value.timeoutSeconds;
  if (typeof timeoutSeconds !== "number" || !Number.isFinite(timeoutSeconds) || timeoutSeconds <= 0 || timeoutSeconds > 86400) {
    throw bad('"timeoutSeconds" must be a number of seconds up to a day.');
  }
  return {
    file,
    args,
    env,
    pathPrepend,
    pathAbsoluteOnly: bool(value, "pathAbsoluteOnly"),
    cwd,
    display: str(value, "display", { max: 4000 }),
    timeoutSeconds,
  };
}

/** One parser per op. A test asserts this table and the handler table have the same keys. */
const PARSERS = {
  hello: () => ({}),
  attach: (b) => ({ sessionId: str(b, "sessionId", { max: 200 }) }),
  checkUrl: (b) => ({ url: str(b, "url") }),
  pageFile: (b) => {
    const list = (v) => Array.isArray(v) && v.every((x) => typeof x === "string");
    const { names, extensions } = b.secrets || {};
    if (!list(names) || !list(extensions)) throw bad('"secrets" must name the files a page may not have.');
    const [root, file] = ["root", "file"].map((key) => path.normalize(str(b, key)));
    if (!path.isAbsolute(root) || !path.isAbsolute(file)) throw bad('"root" and "file" must be full paths.');
    return { root, file, secrets: { names, extensions }, offline: b.offline === true };
  },
  tabs: (b) => {
    const sessionId = session(b);
    const op = oneOf(b, "op", ["list", "open", "select", "show", "pause_for_login"]);
    if (op === "open") return { sessionId, op, url: str(b, "url"), allowedOrigins: origins(b) };
    if (op === "select") return { sessionId, op, tabId: str(b, "tabId", { max: 100 }) };
    if (op === "pause_for_login") {
      const reason = b.reason;
      if (reason !== undefined && reason !== null && (typeof reason !== "string" || reason.length > 500)) {
        throw bad('"reason" must be null or text of at most 500 characters.');
      }
      const trimmed = typeof reason === "string" ? reason.trim() : "";
      return { sessionId, op, tabId: tabIdOrActive(b), reason: trimmed || null };
    }
    return { sessionId, op };
  },
  navigate: (b) => ({ sessionId: session(b), tabId: tabIdOrActive(b), to: str(b, "to"), allowedOrigins: origins(b) }),
  evaluate: (b) => {
    if (!("args" in b)) throw bad('"args" is required (use null for none).');
    const label = typeof b.label === "string" && b.label.trim() ? b.label.trim().slice(0, 80) : null;
    return {
      sessionId: session(b),
      tabId: tabIdOrActive(b),
      script: str(b, "script", { max: MAX_SCRIPT_CHARS }),
      args: b.args,
      frames: oneOf(b, "frames", ["main", "all"]),
      allowedOrigins: origins(b),
      label,
    };
  },
  origin: (b) => ({ sessionId: session(b), tabId: tabIdOrActive(b) }),
  screenshot: (b) => {
    const clip = b.clip === null || b.clip === undefined ? null : element(b.clip, "clip");
    return { sessionId: session(b), tabId: tabIdOrActive(b), clip, maxWidth: int(b, "maxWidth", 100, MAX_SHOT_WIDTH), allowedOrigins: origins(b) };
  },
  logs: (b) => {
    const pattern = b.pattern;
    if (pattern !== null && pattern !== undefined && (typeof pattern !== "string" || pattern.length > 200)) {
      throw bad('"pattern" must be null or text of at most 200 characters.');
    }
    return {
      sessionId: session(b),
      tabId: tabIdOrActive(b),
      kind: oneOf(b, "kind", ["console", "network"]),
      afterSeq: int(b, "afterSeq", 0, Number.MAX_SAFE_INTEGER),
      errorsOnly: bool(b, "errorsOnly"),
      pattern: pattern || null,
      limit: int(b, "limit", 1, MAX_LOG_LIMIT),
      allowedOrigins: origins(b),
    };
  },
  act: (b) => {
    const act = action(b);
    const target = b.target === null || b.target === undefined ? null : element(b.target, "target");
    if (target === null && act.kind !== "press" && act.kind !== "scroll") throw bad(`A ${act.kind} needs a "target" element.`);
    return { sessionId: session(b), tabId: tabIdOrActive(b), action: act, target, allowedOrigins: origins(b) };
  },
  devServers: (b) => {
    const sessionId = session(b);
    const op = oneOf(b, "op", ["ensure", "stop", "list", "logs"]);
    if (op === "list") return { sessionId, op };
    if (op === "stop") return { sessionId, op, key: serverKey(b) };
    if (op === "ensure") {
      const searchPath = b.searchPath;
      if (searchPath !== null && (typeof searchPath !== "string" || searchPath.length > 32768)) {
        throw bad('"searchPath" must be null or a PATH string of at most 32768 characters.');
      }
      return { sessionId, op, key: serverKey(b), spec: devServerSpec(b.spec), searchPath: searchPath || null };
    }
    const pattern = b.pattern;
    if (pattern !== null && (typeof pattern !== "string" || pattern.length > 200)) throw bad('"pattern" must be null or text of at most 200 characters.');
    return { sessionId, op, key: serverKey(b), errorsOnly: bool(b, "errorsOnly"), pattern: pattern || null, limit: int(b, "limit", 1, MAX_LOG_LIMIT) };
  },
  dialog: (b) => {
    const sessionId = session(b);
    const op = oneOf(b, "op", ["get", "answer", "release"]);
    if (op === "release") return { sessionId, op };
    if (op === "get") return { sessionId, op, tabId: tabIdOrActive(b) };
    const text = b.text;
    if (text !== null && (typeof text !== "string" || text.length > MAX_TYPED_CHARS)) throw bad(`"text" must be null or text of at most ${MAX_TYPED_CHARS} characters.`);
    return { sessionId, op, tabId: tabIdOrActive(b), accept: bool(b, "accept"), text, allowedOrigins: origins(b) };
  },
  script: (b) => ({
    sessionId: session(b),
    tabId: tabIdOrActive(b),
    expression: str(b, "expression", { max: MAX_EXPRESSION_CHARS }),
    allowedOrigins: origins(b),
  }),
  viewport: (b) => ({
    sessionId: session(b),
    tabId: tabIdOrActive(b),
    size: viewportSize(b),
    colorScheme: b.colorScheme === null ? null : oneOf(b, "colorScheme", ["light", "dark"]),
  }),
  terminal: (b) => {
    const sessionId = session(b);
    const op = oneOf(b, "op", ["status", "run", "read", "input", "stop", "reveal"]);
    if (op === "status" || op === "reveal") return { sessionId, op };
    if (op === "run") return { sessionId, op, spec: terminalSpec(b.spec) };
    const runId = str(b, "runId", { max: 40 });
    if (op === "read") return { sessionId, op, runId, waitMs: int(b, "waitMs", 0, TERMINAL_READ_MAX_MS) };
    if (op === "input") return { sessionId, op, runId, data: str(b, "data", { max: MAX_TERMINAL_INPUT }) };
    return { sessionId, op, runId };
  },
};

/**
 * @param {string} op
 * @param {unknown} body
 * @returns {{ op: BridgeOp, req: any }}
 */
function parseRequest(op, body) {
  if (!Object.prototype.hasOwnProperty.call(PARSERS, op)) {
    throw new BridgeError("unknown_op", `Unknown bridge op "${op}". Known: ${Object.keys(PARSERS).join(", ")}.`);
  }
  if (!body || typeof body !== "object" || Array.isArray(body)) throw bad("The request body must be a JSON object.");
  return { op, req: PARSERS[op](body) };
}

// ── Handlers ────────────────────────────────────────────────────────────

/**
 * @param {{
 *   getHost: () => import("./pane-host.cjs").PaneHost | null,
 *   devServers: import("./dev-servers.cjs").DevServerSupervisor,
 *   appVersion: string,
 * }} deps
 */
// Dev servers in these states may still answer on their port.
const LIVE_SERVER = new Set(["starting", "ready"]);

/** Where a dev server GAIA started answers. Python's dev_server_origins is the same rule (bridge/dev_server_origins.json). */
function devServerOrigins(port) {
  return ["localhost", "127.0.0.1", "[::1]"].map((host) => `http://${host}:${port}`);
}

function createHandlers({ getHost, devServers, appVersion, pageFiles, getTerminals = () => null }) {
  // The chat's own running dev servers need no approval; any other page, localhost included, does.
  const liveOrigins = (sessionId) =>
    devServers.list(sessionId).filter((s) => LIVE_SERVER.has(s.status)).flatMap((s) => devServerOrigins(s.port));
  const scope = (req) => [...req.allowedOrigins, ...liveOrigins(req.sessionId)];
  const desktop = () => {
    const h = getHost();
    if (!h) throw new BridgeError("no_page", "GAIA desktop's window is closed, so its browser pane is too. Ask the user to reopen it.");
    return h;
  };
  // Every page operation rechecks the shown chat, even after attach.
  const host = (sessionId) => {
    const h = desktop();
    h.requireSession(sessionId);
    return h;
  };
  return {
    hello: async () => ({ protocol: BRIDGE_PROTOCOL, appVersion, ops: Object.keys(PARSERS) }),
    attach: async ({ sessionId }) => {
      const h = getHost();
      return h ? h.attachSession(sessionId) : { status: "not_in_desktop" };
    },
    // Asked before the user is, so an approval card never leads to a refusal.
    checkUrl: async ({ url }) => {
      const h = getHost();
      return { refusal: h ? h.urlRefusal(url) : "" };
    },
    pageFile: async (page) => ({ url: pageFiles.urlFor(page) }),
    tabs: async (req) => {
      const h = host(req.sessionId);
      if (req.op === "open") return h.agentOpen(req.sessionId, req.url, scope(req));
      if (req.op === "show") return h.agentShow(req.sessionId);
      if (req.op === "pause_for_login") return h.agentPauseForLogin(req.sessionId, req.tabId, req.reason);
      const listing = req.op === "select" ? h.agentSelect(req.sessionId, req.tabId) : h.listTabs(req.sessionId);
      const devServerOrigins = liveOrigins(req.sessionId);
      return devServerOrigins.length ? { ...listing, devServerOrigins } : listing;
    },
    navigate: async (req) => host(req.sessionId).agentNavigate(req.sessionId, req.tabId, req.to, scope(req)),
    evaluate: async (req) => host(req.sessionId).agentEvaluate(req.sessionId, req.tabId, req.script, req.args, req.frames, scope(req), req.label),
    origin: async (req) => host(req.sessionId).agentOrigin(req.sessionId, req.tabId),
    screenshot: async (req) => host(req.sessionId).agentScreenshot(req.sessionId, req.tabId, req.clip, req.maxWidth, scope(req)),
    logs: async (req) =>
      host(req.sessionId).agentLogs(
        req.sessionId,
        req.tabId,
        { kind: req.kind, afterSeq: req.afterSeq, errorsOnly: req.errorsOnly, pattern: req.pattern, limit: req.limit },
        scope(req)
      ),
    act: async (req) => host(req.sessionId).agentAct(req.sessionId, req.tabId, req.action, req.target, scope(req)),
    dialog: async (req) => {
      // A hidden chat may finish its turn, but cannot read or answer a box.
      if (req.op === "release") return desktop().endTurn(req.sessionId);
      const h = host(req.sessionId);
      if (req.op === "get") return h.agentDialog(req.sessionId, req.tabId);
      return h.agentAnswerDialog(req.sessionId, req.tabId, req.accept, req.text, scope(req));
    },
    script: async (req) => host(req.sessionId).agentScript(req.sessionId, req.tabId, req.expression, scope(req)),
    viewport: async (req) => host(req.sessionId).agentViewport(req.sessionId, req.tabId, { size: req.size, colorScheme: req.colorScheme }),
    devServers: async (req) => {
      host(req.sessionId);
      if (req.op === "list") return { servers: devServers.list(req.sessionId) };
      if (req.op === "stop") return { server: await devServers.stop(req.key, req.sessionId) };
      if (req.op === "logs") return devServers.logs(req.key, { errorsOnly: req.errorsOnly, pattern: req.pattern, limit: req.limit }, req.sessionId);
      return devServers.ensure(req.key, req.spec, req.sessionId, req.searchPath);
    },
    // GAIA's own commands, shown in the panel's GAIA tab. A chat starts one only
    // while it is the chat open in the window; it can follow it after that.
    terminal: async (req) => {
      const terminals = getTerminals();
      if (!terminals) throw new BridgeError("terminal_off", "This GAIA desktop has no terminal.");
      try {
        if (req.op === "status") {
          const h = getHost();
          const attached = Boolean(h) && h.attachSession(req.sessionId).status === "attached";
          return { ...terminals.status(req.sessionId), attached };
        }
        if (req.op === "run") {
          host(req.sessionId);
          return terminals.run(req.sessionId, req.spec);
        }
        if (req.op === "read") return await terminals.read(req.sessionId, req.runId, req.waitMs);
        if (req.op === "input") return await terminals.input(req.sessionId, req.runId, req.data);
        if (req.op === "reveal") return terminals.reveal(req.sessionId);
        return await terminals.stop(req.sessionId, req.runId);
      } catch (err) {
        if (!(err instanceof BridgeError) && err && typeof err.code === "string" && TERMINAL_CODES.has(err.code)) {
          throw new BridgeError(err.code, err.message);
        }
        throw err;
      }
    },
  };
}

/** The codes terminal-manager.cjs raises, passed on as they are. */
const TERMINAL_CODES = new Set(["bad_request", "internal", "no_such_run", "secret_prompt", "terminal_busy", "terminal_off"]);

// ── Server ──────────────────────────────────────────────────────────────

function send(res, status, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(status, { "content-type": "application/json", "content-length": Buffer.byteLength(body), "cache-control": "no-store" });
  res.end(body);
}

function sendError(res, err) {
  send(res, STATUS[err.code] || 409, { error: { code: err.code, message: err.message, data: err.data || {} } });
}

function tokenMatches(header, token) {
  const expected = Buffer.from(`Bearer ${token}`);
  const given = Buffer.from(typeof header === "string" ? header : "");
  return given.length === expected.length && crypto.timingSafeEqual(given, expected);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    const collect = (chunk) => {
      size += chunk.length;
      if (size > MAX_BODY_BYTES) {
        // Discard the rest unread, so the caller gets this error instead of a reset connection.
        req.off("data", collect);
        req.resume();
        reject(bad(`The request body is over ${MAX_BODY_BYTES} bytes.`));
        return;
      }
      chunks.push(chunk);
    };
    req.on("data", collect);
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    req.on("error", reject);
  });
}

/** True while `pid` is a valid positive integer referencing a running process. */
function pidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    // EPERM means the process exists under another user.
    return Boolean(err && err.code === "EPERM");
  }
}

/** Probe a loopback bridge discovery entry to verify a live GAIA bridge answers on it. */
function probeLocalBridge({ port, token }) {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (ok) => {
      if (settled) return;
      settled = true;
      resolve(ok);
    };
    const body = "{}";
    let req;
    try {
      req = http.request(
        {
          host: "127.0.0.1",
          port,
          path: "/v1/hello",
          method: "POST",
          agent: false,
          timeout: 300,
          headers: {
            host: `127.0.0.1:${port}`,
            authorization: `Bearer ${token}`,
            "content-type": "application/json",
            "content-length": Buffer.byteLength(body),
          },
        },
        (res) => {
          if (res.statusCode !== 200) {
            req.destroy();
            finish(false);
            return;
          }
          const chunks = [];
          let size = 0;
          res.on("data", (chunk) => {
            size += chunk.length;
            if (size > MAX_BODY_BYTES) {
              req.destroy();
              finish(false);
              return;
            }
            chunks.push(chunk);
          });
          res.on("end", () => {
            try {
              const parsed = JSON.parse(Buffer.concat(chunks).toString("utf8"));
              finish(Boolean(parsed && typeof parsed === "object" && parsed.protocol === BRIDGE_PROTOCOL));
            } catch {
              finish(false);
            }
          });
          res.on("error", () => {
            req.destroy();
            finish(false);
          });
          res.on("close", () => finish(false));
        }
      );
    } catch {
      finish(false);
      return;
    }
    req.on("timeout", () => {
      req.destroy();
      finish(false);
    });
    req.on("error", () => {
      req.destroy();
      finish(false);
    });
    req.end(body);
  });
}

/** Return the PID of another live bridge owning `file`, or null if safe to write. */
async function liveDiscoveryOwner(file, { isPidAlive, probeBridge }) {
  let current;
  try {
    current = JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return null;
  }
  if (!current || typeof current !== "object" || Array.isArray(current)) return null;
  const { pid, port, token } = current;
  if (
    !Number.isInteger(pid) ||
    pid <= 0 ||
    pid === process.pid ||
    !Number.isInteger(port) ||
    port < 1 ||
    port > 65535 ||
    typeof token !== "string" ||
    token === ""
  ) {
    return null;
  }
  if (!isPidAlive(pid)) return null;
  try {
    return (await probeBridge({ port, token, pid })) ? pid : null;
  } catch {
    return null;
  }
}

/** Write the file atomically at mode 0600, in a folder only the user can open. */
function writeDiscovery(file, discovery) {
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
  const tmp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(discovery), { mode: 0o600 });
  fs.chmodSync(tmp, 0o600);
  fs.renameSync(tmp, file);
}

/** Remove the file, unless another app run has written its own since. */
function removeDiscovery(file, token) {
  let current;
  try {
    current = JSON.parse(fs.readFileSync(file, "utf8"));
  } catch (err) {
    if (err.code !== "ENOENT") console.error(`[browser-pane] Could not read ${file} to remove it: ${err.message}`);
    return;
  }
  if (current && typeof current === "object" && current.token === token) fs.rmSync(file, { force: true });
}

/**
 * Start the bridge and announce it.
 *
 * @param {{
 *   discoveryFile: string,
 *   handlers: ReturnType<typeof createHandlers>,
 *   logger?: { log: Function, error: Function },
 *   isPidAlive?: (pid: number) => boolean,
 *   probeBridge?: (owner: { port: number, token: string, pid: number }) => Promise<boolean>,
 * }} opts
 * @returns {Promise<{ port: number, discovery: BridgeDiscovery, close: () => Promise<void> }>}
 */
async function startBridge({ discoveryFile, handlers, logger = console, isPidAlive = pidAlive, probeBridge = probeLocalBridge }) {
  const token = crypto.randomBytes(32).toString("hex");
  let port = 0;

  const server = http.createServer(async (req, res) => {
    try {
      // A browser always sends Origin on a cross-site POST: no page, pane tabs included, gets in.
      if (req.headers.origin !== undefined) throw new BridgeError("forbidden", "Requests from web pages are refused.");
      // A name rebound to 127.0.0.1 still carries its own Host.
      const hostHeader = String(req.headers.host || "").toLowerCase();
      if (hostHeader !== `127.0.0.1:${port}` && hostHeader !== `localhost:${port}`) {
        throw new BridgeError("forbidden", `Host ${JSON.stringify(req.headers.host || "")} is not this bridge.`);
      }
      if (!tokenMatches(req.headers.authorization, token)) throw new BridgeError("unauthorized", "Missing or wrong bridge token.");
      const match = /^\/v1\/([A-Za-z]+)$/.exec(req.url || "");
      if (req.method !== "POST" || !match) throw new BridgeError("unknown_op", "Use POST /v1/<op>.");
      let body;
      try {
        body = JSON.parse(await readBody(req));
      } catch (err) {
        throw err instanceof BridgeError ? err : bad(`The request body is not JSON: ${err.message}`);
      }
      const { op, req: parsed } = parseRequest(match[1], body);
      const t0 = Date.now();
      const traceBase = TRACED_OPS.has(op)
        ? {
            source: "electron",
            op,
            sessionId: parsed.sessionId || null,
            tabId: parsed.tabId || null,
            url: parsed.url || (op === "navigate" ? parsed.to : null) || null,
            actionKind: parsed.action ? parsed.action.kind : parsed.op || null,
            label: (parsed.action && parsed.action.label) || parsed.label || null,
            selector: parsed.target ? parsed.target.selector : null,
            deltaY: parsed.action && typeof parsed.action.deltaY === "number" ? parsed.action.deltaY : null,
            textLen: parsed.action && typeof parsed.action.text === "string" ? parsed.action.text.length : null,
          }
        : null;
      try {
        const result = await handlers[op](parsed);
        if (traceBase && !(op === "tabs" && parsed.op === "list")) {
          appendBrowserTrace({
            ...traceBase,
            url: (result && result.url) || traceBase.url,
            tabId: (result && result.tabId) || traceBase.tabId,
            ok: true,
            durationMs: Date.now() - t0,
          });
        }
        send(res, 200, result);
      } catch (handlerErr) {
        if (traceBase) {
          appendBrowserTrace({
            ...traceBase,
            ok: false,
            errorCode: handlerErr instanceof BridgeError ? handlerErr.code : "internal",
            error: String((handlerErr && handlerErr.message) || handlerErr).slice(0, 240),
            durationMs: Date.now() - t0,
          });
        }
        throw handlerErr;
      }
    } catch (err) {
      if (err instanceof BridgeError) {
        sendError(res, err);
        return;
      }
      logger.error(`[browser-pane] Bridge ${req.url} failed: ${(err && err.stack) || err}`);
      sendError(res, new BridgeError("internal", `The browser pane failed: ${err && err.message}`));
    }
  });

  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  port = server.address().port;
  /** @type {BridgeDiscovery} */
  const discovery = { port, token, pid: process.pid, protocol: BRIDGE_PROTOCOL };
  const liveOwner = await liveDiscoveryOwner(discoveryFile, { isPidAlive, probeBridge });
  let ownsDiscovery = false;
  if (liveOwner !== null) {
    logger.error(
      `[browser-pane] Refusing to overwrite discovery file ${discoveryFile} owned by live pid ${liveOwner}; bridge listening on 127.0.0.1:${port}`
    );
  } else {
    // Written only once listening, so a reader never finds a port nobody answers.
    writeDiscovery(discoveryFile, discovery);
    ownsDiscovery = true;
    logger.log(`[browser-pane] Bridge listening on 127.0.0.1:${port}; discovery file ${discoveryFile}`);
  }

  let closed = false;
  return {
    port,
    discovery,
    close: async () => {
      if (closed) return;
      closed = true;
      if (ownsDiscovery) removeDiscovery(discoveryFile, token);
      const stopped = new Promise((resolve) => server.close(() => resolve()));
      server.closeAllConnections();
      await stopped;
    },
  };
}

module.exports = {
  BRIDGE_PROTOCOL,
  DISCOVERY_ENV,
  LIMITS: { MAX_BODY_BYTES, MAX_SCRIPT_CHARS, MAX_TYPED_CHARS, MAX_EXPRESSION_CHARS, MAX_ARGV },
  PARSERS,
  createHandlers,
  devServerOrigins,
  discoveryPath,
  parseRequest,
  startBridge,
};
