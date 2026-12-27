#!/usr/bin/env node

// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// GAIA Agent UI CLI
// Usage:
//   gaia-ui                Start the app (backend + browser)
//   gaia-ui --serve        Serve frontend only (no backend auto-start)
//   gaia-ui --port 4200    Custom backend port
//   gaia-ui --help         Show help
//
// On first run, automatically installs the Python backend (amd-gaia[ui])
// using uv + Python 3.12 via the shared services/backend-installer.cjs
// module. That same module is used by main.cjs for the Electron app's
// first-run bootstrap.
//
// NOTE: This is .cjs (CommonJS) — package.json has `"type": "module"`, so
// .js files are ESM by default. The shared install module is pure CommonJS
// and is require()'d from both bin/gaia-ui.cjs and main.cjs.

"use strict";

const { spawn } = require("child_process");
const path = require("path");
const fs = require("fs");
const { createServer } = require("http");
const { readFile } = require("fs/promises");

const installer = require("../services/backend-installer.cjs");
const uiToken = require("../services/ui-token.cjs");

const ROOT_DIR = path.join(__dirname, "..");

const args = process.argv.slice(2);

function getArg(name, defaultValue) {
  const idx = args.indexOf(name);
  if (idx === -1) return defaultValue;
  return args[idx + 1] || defaultValue;
}

const hasFlag = (name) => args.includes(name);

const PORT = parseInt(getArg("--port", "4200"), 10);
const SERVE_ONLY = hasFlag("--serve");
const OPEN_BROWSER = !hasFlag("--no-open");
const GAIA_VERSION_OVERRIDE = getArg("--gaia-version", null);

function readPkg() {
  try {
    return JSON.parse(
      fs.readFileSync(path.join(ROOT_DIR, "package.json"), "utf-8")
    );
  } catch {
    return { version: "unknown" };
  }
}

/**
 * The npm dist-tag this build was published under. Release candidates go out
 * under `next`; pointing an RC user at `latest` would downgrade them.
 */
function npmDistTag(version) {
  return /^\d+\.\d+\.\d+-/.test(version || "") ? "next" : "latest";
}

function helpText(version) {
  const tag = npmDistTag(version);
  return `
GAIA - Run AI agents locally on your PC
Version: ${version}

Usage: gaia-ui [options]

Options:
  --port <port>          Backend port (default: 4200)
  --gaia-version <ver>   Install a specific GAIA version (e.g. 0.16.1)
  --serve                Serve frontend only (skip Python backend)
  --no-open              Don't auto-open browser
  --help, -h             Show this help
  --version, -v          Show version

On first run, GAIA automatically installs the Python backend
(uv, Python 3.12, amd-gaia[ui]==${installer.toPep440(version)}) into ~/.gaia/venv.
On subsequent runs, it auto-updates if the version doesn't match.

Logs: ~/.gaia/electron-install.log

Update:   npm install -g @amd-gaia/agent-ui@${tag}
Uninstall: npm uninstall -g @amd-gaia/agent-ui && rm -rf ~/.gaia

Documentation: https://amd-gaia.ai/docs/guides/agent-ui
`;
}

function printHelp() {
  console.log(helpText(readPkg().version));
}

function printVersion() {
  const pkg = readPkg();
  console.log(`gaia-ui v${pkg.version}`);
}

// ── Backend launch ──────────────────────────────────────────────────────────

/**
 * Wait for a URL to respond with 200.
 */
async function waitForServer(url, timeoutMs = 30000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const response = await fetch(url);
      if (response.ok) return true;
    } catch {
      // Server not ready yet
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  return false;
}

/**
 * A single-use link that signs a browser in to the backend at `port`: the
 * backend refuses the UI's API calls from a browser without its cookie.
 */
async function signInUrl(port, { fetchImpl = fetch, reader = uiToken.defaultReader } = {}) {
  const base = `http://localhost:${port}`;
  const token = reader.get();
  if (!token) {
    throw new Error(
      `GAIA's API token file ${reader.path()} does not exist, so no browser can sign in. ` +
        "The backend creates it at startup: check the [backend] lines above for why it didn't."
    );
  }
  let resp;
  try {
    resp = await fetchImpl(`${base}/api/auth/launch-code`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}`, "X-Gaia-UI": "1" },
    });
  } catch (err) {
    throw new Error(`Could not ask GAIA at ${base} for a sign-in link: ${err.message}`, { cause: err });
  }
  const body = await resp.text();
  if (!resp.ok) {
    const hint =
      resp.status === 401
        ? ` The token in ${reader.path()} is not the one this backend uses; is another GAIA (with a different GAIA_HOME or GAIA_UI_TOKEN_FILE) on port ${port}?`
        : "";
    throw new Error(`GAIA refused a sign-in link (HTTP ${resp.status}: ${body.slice(0, 200)}).${hint}`);
  }
  let reply;
  try {
    reply = JSON.parse(body);
  } catch (err) {
    throw new Error(`GAIA sent an unreadable sign-in reply: ${body.slice(0, 200)}`, { cause: err });
  }
  if (typeof reply.path !== "string" || !reply.path.startsWith("/")) {
    throw new Error(`GAIA's sign-in reply has no link path: ${body.slice(0, 200)}`);
  }
  return `${base}${reply.path}`;
}

/**
 * The program and argv that open `url` in the default browser, run without a shell.
 */
function browserCommand(url, platform = process.platform) {
  if (platform === "win32") return ["rundll32", ["url.dll,FileProtocolHandler", url]];
  if (platform === "darwin") return ["open", [url]];
  return ["xdg-open", [url]];
}

/**
 * Open a URL in the default browser.
 */
function openBrowser(url, { spawnFn = spawn, platform = process.platform } = {}) {
  const [file, args] = browserCommand(url, platform);
  const child = spawnFn(file, args, { shell: false, stdio: "ignore", detached: true });
  const openManually = () => console.log(`  Open manually: ${url}`);
  child.on("error", openManually);
  child.on("exit", (code) => {
    if (code) openManually();
  });
  child.unref();
}

let shuttingDown = false;

/**
 * Start the Python backend.
 * Uses "chat --ui" for compatibility with all gaia versions.
 */
function startBackend(gaiaBin, port, exit = process.exit) {
  console.log(`Starting GAIA backend on port ${port}...`);

  const child = spawn(
    gaiaBin, // nosemgrep: javascript.lang.security.detect-child-process.detect-child-process -- array-form spawn, shell defaults false, installer-resolved binary
    [
      "chat",
      "--ui",
      "--ui-port",
      String(port),
      "--ui-dist",
      path.join(ROOT_DIR, "dist"),
    ],
    {
      stdio: ["ignore", "pipe", "pipe"],
      // GAIA_APP_PID: GAIA's daemon unloads its models once this launcher
      // exits and no other GAIA client is using them.
      env: { ...process.env, GAIA_APP_PID: String(process.pid) },
      detached: false,
    }
  );

  child.stdout.on("data", (data) => {
    const line = data.toString().trim();
    if (line) console.log(`  [backend] ${line}`);
  });

  child.stderr.on("data", (data) => {
    const line = data.toString().trim();
    if (line) console.log(`  [backend] ${line}`);
  });

  child.on("error", (err) => {
    console.error(`Failed to start backend: ${err.message}`);
    exit(1);
  });

  // The backend serves the UI, so once it is gone there is nothing to open.
  child.on("exit", (code, signal) => {
    if (shuttingDown) return;
    console.error(
      `Backend exited with ${code !== null ? `code ${code}` : signal} — see the [backend] lines above.`
    );
    exit(code ?? 1);
  });

  return child;
}

/**
 * Stop the backend and exit as soon as it is gone; SIGKILL it if it lingers.
 */
function stopBackend(child, exit = process.exit, killAfterMs = 3000) {
  shuttingDown = true;
  console.log("\nShutting down GAIA...");
  if (child.exitCode !== null || child.signalCode !== null) {
    exit(0);
    return;
  }
  const killTimer = setTimeout(() => {
    try {
      child.kill("SIGKILL");
    } catch (err) {
      console.error(`Could not force-stop the backend: ${err.message}`);
    }
    exit(0);
  }, killAfterMs);
  child.once("exit", () => {
    clearTimeout(killTimer);
    exit(0);
  });
  child.kill("SIGTERM");
}

/**
 * Report a frontend server that could not listen, and exit.
 */
function reportServeError(port, err, exit = process.exit) {
  const reason = err.code === "EADDRINUSE" ? "another program is using it" : err.message;
  console.error(
    `Could not serve the GAIA Agent UI on port ${port}: ${reason}. Choose another port with --port.`
  );
  exit(1);
}

/**
 * Serve the pre-built frontend with a lightweight Node.js HTTP server.
 */
async function serveFrontend(port) {
  const distDir = path.join(ROOT_DIR, "dist");

  if (!fs.existsSync(path.join(distDir, "index.html"))) {
    console.error("Error: Frontend build not found.");
    console.error(`Expected: ${path.join(distDir, "index.html")}`);
    console.error("");
    console.error("The npm package may be corrupted. Try reinstalling:");
    console.error(
      `  npm install -g @amd-gaia/agent-ui@${npmDistTag(readPkg().version)}`
    );
    process.exit(1);
  }

  const MIME_TYPES = {
    ".html": "text/html",
    ".js": "application/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
  };

  /**
   * Sanitize a URL path and return a safe file path within distDir.
   * Returns the index.html path for invalid or non-file requests (SPA fallback).
   */
  function safeLookup(urlPath) {
    const indexPath = path.join(distDir, "index.html");

    if (urlPath.includes("\0")) return indexPath;
    if (urlPath.includes("..")) return indexPath;
    if (!/^[a-zA-Z0-9._\-/]+$/.test(urlPath)) return indexPath;

    const candidate = path.resolve(distDir, "." + urlPath);
    const resolvedDistDir = path.resolve(distDir);

    const sep = resolvedDistDir.includes("\\") ? "\\" : "/";
    if (
      !candidate.startsWith(resolvedDistDir + sep) &&
      candidate !== resolvedDistDir
    ) {
      return indexPath;
    }

    if (!fs.existsSync(candidate) || !path.extname(candidate)) {
      return indexPath;
    }

    return candidate;
  }

  const server = createServer(async (req, res) => {
    const urlPath = req.url.split("?")[0];
    const safePath =
      urlPath === "/" ? path.join(distDir, "index.html") : safeLookup(urlPath);

    try {
      const data = await readFile(safePath);
      const ext = path.extname(safePath);
      res.writeHead(200, {
        "Content-Type": MIME_TYPES[ext] || "application/octet-stream",
      });
      res.end(data);
    } catch {
      res.writeHead(404);
      res.end("Not found");
    }
  });

  server.on("error", (err) => reportServeError(port, err));
  server.listen(port, () => {
    console.log(`GAIA Agent UI serving at http://localhost:${port}`);
  });

  return server;
}

// ── Main ──────────────────────────────────────────────────────────────────────

async function main() {
  if (hasFlag("--help") || hasFlag("-h")) {
    printHelp();
    process.exit(0);
  }

  if (hasFlag("--version") || hasFlag("-v")) {
    printVersion();
    process.exit(0);
  }

  const pkg = readPkg();
  console.log("");
  console.log("========================================");
  console.log(`  GAIA Agent UI v${pkg.version}`);
  console.log("========================================");
  console.log("");

  let backendProcess = null;

  if (SERVE_ONLY) {
    console.log("Mode: Frontend-only (--serve)");
    console.log(`Port: ${PORT}`);
    console.log("");

    await serveFrontend(PORT);

    if (OPEN_BROWSER) {
      openBrowser(`http://localhost:${PORT}`);
    }
  } else {
    // Full mode: ensure backend is installed, start it, open browser.
    // `ensureBackend` uses the shared install module — same code path as
    // the Electron app — and writes logs to ~/.gaia/electron-install.log.
    let gaiaBin;
    try {
      gaiaBin = await installer.ensureBackend({
        version: GAIA_VERSION_OVERRIDE || undefined,
        onProgress: (stage, percent, message) => {
          // Simple CLI progress formatting
          process.stdout.write(
            `  [${stage}] ${percent === null ? "" : `${percent}% `}${message}\n`
          );
        },
      });
    } catch (err) {
      console.error("");
      console.error(`Install failed: ${err.message}`);
      if (err.suggestion) {
        console.error("");
        console.error(err.suggestion);
      }
      console.error("");
      console.error(`See log: ${installer.getLogPath()}`);
      process.exit(1);
    }

    backendProcess = startBackend(gaiaBin, PORT);

    console.log("Waiting for backend to start...");
    const ready = await waitForServer(
      `http://localhost:${PORT}/api/health`,
      30000
    );

    if (ready) {
      let url;
      try {
        url = await signInUrl(PORT);
      } catch (err) {
        console.error("");
        console.error(`Could not sign the browser in to GAIA: ${err.message}`);
        shuttingDown = true;
        backendProcess.kill("SIGTERM");
        process.exit(1);
      }
      console.log("Backend is ready!");
      console.log("");
      console.log(`  Open: ${url}`);
      console.log("  (The link works once, within 10 minutes. Run gaia-ui again for a new one.)");
      console.log("");

      if (OPEN_BROWSER) {
        openBrowser(url);
      }
    } else {
      console.log("WARNING: Backend did not respond within 30 seconds.");
      console.log(`  Try opening manually: http://localhost:${PORT}`);
      console.log("");
    }
  }

  // Graceful shutdown
  function cleanup() {
    if (backendProcess) {
      stopBackend(backendProcess);
    } else {
      shuttingDown = true;
      process.exit(0);
    }
  }

  process.on("SIGINT", cleanup);
  process.on("SIGTERM", cleanup);
}

if (require.main === module) {
  main().catch((err) => {
    console.error("Fatal error:", err && err.stack ? err.stack : err);
    process.exit(1);
  });
}

module.exports = {
  npmDistTag,
  helpText,
  startBackend,
  stopBackend,
  reportServeError,
  browserCommand,
  openBrowser,
  signInUrl,
};
