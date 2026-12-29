// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// GAIA Agent UI - Electron main process
// Self-contained entry point for the desktop installer.
//
// Starts the Python backend (gaia chat --ui), creates the system tray icon,
// manages OS agent subprocesses, and loads the frontend.
//
// Services (co-located per T0 decision):
//   services/tray-manager.js          — System tray icon + context menu (T1)
//   services/agent-process-manager.js — OS agent subprocess lifecycle (T2)
//   services/notification-service.js  — Desktop notifications + permission prompts (T5)
//   preload.cjs                       — contextBridge for IPC channels (T0/T1)

const {
  app,
  autoUpdater: electronAutoUpdater,
  BrowserWindow,
  clipboard,
  Menu,
  dialog,
  ipcMain,
  powerMonitor,
  safeStorage,
  session,
  shell,
} = require("electron");
const path = require("path");
const fs = require("fs");
const os = require("os");
const { spawn } = require("child_process");
const { once } = require("events");
const { pathToFileURL } = require("url");

// ── Shared log path ───────────────────────────────────────────────────────────
// Single source of truth used by installSafetyNet AND installMainLogTee so
// both write to the same file without independent path computations that
// could drift apart.
const _GAIA_DIR = path.join(os.homedir(), ".gaia");
const _MAIN_LOG_PATH = path.join(_GAIA_DIR, "electron-main.log");

// ── Safety net (issue #934) ───────────────────────────────────────────────────
// Install top-level error handlers BEFORE any service module is required so
// that synchronous throws at module-load time are caught and shown as a
// GAIA-branded error box instead of Electron's bare JS-error dialog.
// Extracted into main-safety-net.cjs so tests can require it without
// triggering main.cjs side effects (Electron modules, service requires).
// Wrapped in try/catch: a corrupt ASAR or bad path would otherwise bypass the
// very handler we are trying to install, falling through to Electron's bare
// JS-error dialog.
let installSafetyNet, installLogTee, _fatalHandler;
let readCount, runSafeModePrompt, SAFE_MODE_THRESHOLD;
let gaiaDirWriteError, showGaiaDirNotWritable;
// Set when a fatal error quits the app: the crash dialog was the question,
// so the quit guard must not ask again.
let fatalQuitting = false;
try {
  ({
    installSafetyNet,
    installLogTee,
    gaiaDirWriteError,
    readCount,
    runSafeModePrompt,
    SAFE_MODE_THRESHOLD,
    showGaiaDirNotWritable,
  } = require("./main-safety-net.cjs"));
  ({ fatal: _fatalHandler } = installSafetyNet({
    logPath: _MAIN_LOG_PATH,
    dialogModule: dialog,
    appModule: app,
    beforeQuit: () => {
      fatalQuitting = true;
    },
    // The install screen takes focus before anything has proved it can run.
    holdCrashCount: () => showingInstallScreen,
    onRendererGone: (contents, details) => {
      void handleRendererGone(contents, details);
    },
    // A pane tab's crash is the pane's to report ("Reload to try again"), not GAIA's.
    isPanePage: (contents) => contents.session === session.fromPartition(PANE_PARTITION),
  }));
} catch (err) {
  try { process.stderr.write(`[main] safety-net load failed: ${err.message}\n`); } catch { }
  try { dialog.showErrorBox("GAIA failed to start", String((err && err.stack) || err)); } catch { }
  // Synchronous exit: service module requires below have no uncaughtException
  // handler installed, so execution cannot safely continue.
  process.exit(1);
}

// ── Safe mode (issue #938) ────────────────────────────────────────────────────
// After SAFE_MODE_THRESHOLD crashes in a row, skip the log tee (the #934 crash
// path) and ask the user what to do before any other start-up work runs.
const _crashCount = readCount(() => os.homedir(), app.getVersion());
const _inSafeMode = _crashCount >= SAFE_MODE_THRESHOLD;

// Services (loaded after app.whenReady)
const TrayManager = require("./services/tray-manager.cjs");
const { probeTrayHost } = require("./services/tray-host.cjs");
const { installAppImageLauncher } = require("./services/appimage-launcher.cjs");
const { revealWhenReady } = require("./services/window-reveal.cjs");
const { appIconPath, appUserModelId } = require("./services/app-icon.cjs");
const {
  attachWindowGuards,
  confirmQuit,
  fetchWorkInProgress,
  installQuitGuard,
  QUIT,
  quitOnTermSignal,
  RESTART_FOR_UPDATE,
} = require("./services/quit-guard.cjs");
const { finishPageWork } = require("./services/quit-settle.cjs");
const AgentProcessManager = require("./services/agent-process-manager.cjs");
const NotificationService = require("./services/notification-service.cjs");
const KeepAwake = require("./services/keep-awake.cjs");
const PortManager = require("./services/port-manager.cjs");
const {
  cleanupOrphanedBackends,
  forgetBackend,
  recordBackend,
} = require("./services/backend-orphan.cjs");
const { showBackendCrashDialog } = require("./services/backend-crash-dialog.cjs");
const { showRendererGoneDialog } = require("./services/renderer-gone-dialog.cjs");
const { createBackendSupervisor } = require("./services/backend-supervisor.cjs");
const { DAMAGED_EXIT, damagedFileOf, repairDamagedFile } = require("./services/damaged-file.cjs");
const { createBackendHealthMonitor } = require("./services/backend-health-monitor.cjs");
const { buildIndexQuery, INSTALL_SCREEN_QUERY } = require("./services/index-query.cjs");
const backendInstaller = require("./services/backend-installer.cjs");
const { createEngineInstall } = require("./services/engine-install.cjs");
const autoUpdater = require("./services/auto-updater.cjs");
const agentSeeder = require("./services/agent-seeder.cjs");
const folderDialog = require("./services/folder-dialog.cjs");
const computerUse = require("./services/computer-use.cjs");
const { startTerminalService } = require("./services/terminal-manager.cjs");
const {
  isAllowedExternalUrl,
  isInAppNavigation,
  describeBlockedUrl,
  describeOpenFailure,
  openExternalSafely,
  linkNoticeText,
} = require("./services/link-policy.cjs");
const { installWindowKeys } = require("./services/window-keys.cjs");
const { keepZoom } = require("./services/window-zoom.cjs");
const { installContextMenu } = require("./services/context-menu.cjs");
const { keepSpellCheckLocal } = require("./services/spellcheck.cjs");
const { installQuitCleanup } = require("./services/quit-cleanup.cjs");
const { createWindowVisibility } = require("./services/window-visibility.cjs");
const { chromiumSwitches } = require("./services/chromium-switches.cjs");
const { titleBarKind, titleBarOptions } = require("./services/window-frame.cjs");
const { installBackendAuth } = require("./services/ui-token.cjs");
const { resolveDevQaMode } = require("./services/dev-qa-mode.cjs");
const { createBrowserPaneService, PANE_PARTITION } = require("./services/browser-pane/ipc.cjs");
const { DevServerSupervisor } = require("./services/browser-pane/dev-servers.cjs");
const { servicePorts } = require("./services/browser-pane/service-ports.cjs");
const {
  DISCOVERY_ENV: PANE_DISCOVERY_ENV,
  createHandlers: createPaneBridgeHandlers,
  discoveryPath: paneDiscoveryPath,
  startBridge: startPaneBridge,
} = require("./services/browser-pane/bridge-server.cjs");

// No ozone switch: Electron 38+ already picks Wayland or X11, and users override with --ozone-platform=x11.
for (const [name, value] of chromiumSwitches({ platform: process.platform, env: process.env })) {
  if (value === undefined) app.commandLine.appendSwitch(name);
  else app.commandLine.appendSwitch(name, value);
}

// ── F7: Log tee to ~/.gaia/electron-main.log (issue #782) ───────────────────
// Users often launch AppImages by double-click, not from a terminal, so
// console output vanishes. Mirror console.log/error to a file so the
// diagnostics bundler has something to attach.
function installMainLogTee() {
  try {
    try { fs.mkdirSync(_GAIA_DIR, { recursive: true }); } catch { /* ignore */ }
    const logPath = _MAIN_LOG_PATH;

    // Rotate if > 5 MB — truncate to last ~5 MB on startup.
    try {
      const st = fs.statSync(logPath);
      if (st.size > 5 * 1024 * 1024) {
        const fd = fs.openSync(logPath, "r");
        const keep = 5 * 1024 * 1024;
        const buf = Buffer.alloc(keep);
        // readSync can return fewer bytes than requested; only write
        // what we actually read so we don't append zero-padding.
        const bytesRead = fs.readSync(
          fd,
          buf,
          0,
          keep,
          Math.max(0, st.size - keep),
        );
        fs.closeSync(fd);
        fs.writeFileSync(logPath, buf.subarray(0, bytesRead));
      }
    } catch {
      // ENOENT or permission — best-effort; just fall through.
    }

    const stream = fs.createWriteStream(logPath, { flags: "a" });
    // Root-cause fix for #934: stream.write() after end emits 'error'
    // asynchronously — the try/catch in wrap() below doesn't catch it.
    // This listener absorbs the event before it becomes uncaughtException.
    installLogTee({ stream, logPath });
    stream.write(
      `\n──── electron-main opened (${new Date().toISOString()}) pid=${process.pid} ────\n`
    );

    const flushAndEnd = () => {
      try { stream.end(); } catch { /* ignore */ }
    };
    process.on("exit", flushAndEnd);

    const wrap = (origFn, level) => (...args) => {
      try {
        const line = args
          .map((a) =>
            typeof a === "string"
              ? a
              : a instanceof Error
                ? (a.stack || a.message || String(a))
                : JSON.stringify(a)
          )
          .join(" ");
        stream.write(`[${new Date().toISOString()}] ${level} ${line}\n`);
      } catch {
        // swallow — we must not recurse into console.error from here
      }
      return origFn.apply(console, args);
    };
    console.log = wrap(console.log.bind(console), "INFO");
    console.warn = wrap(console.warn.bind(console), "WARN");
    console.error = wrap(console.error.bind(console), "ERROR");
  } catch (err) {
    // If this fails, we silently keep the original console — the app must
    // not refuse to launch over a log-tee failure.
    process.stderr.write(`[main] log tee failed: ${err.message}\n`);
  }
}
if (!_inSafeMode) installMainLogTee();

// ── Configuration ──────────────────────────────────────────────────────────

const APP_NAME = "GAIA";
// Default fallback only — at runtime we always allocate a free random port
// via PortManager.findFreePort() to avoid EADDRINUSE on zombie backends
// from prior aborted sessions (issue #782 / T5).
const DEFAULT_BACKEND_PORT = 4200;
const STARTUP_TIMEOUT = 30000;
// A slow PC can hold one answer up for many seconds; a stopped backend refuses at once.
const BACKEND_HEALTH_CHECK_TIMEOUT = 30000;
// A restart must answer within this, or it counts as a failed try. The first
// start gets as long: a slow PC takes over a minute to load the backend.
const RESTART_TIMEOUT = 5 * 60_000;
// Reading the process table before a restart. Longer than on quit, which has a
// deadline: a read cut short leaves the old tree unverified and costs a try.
const RESTART_TABLE_TIMEOUT = 60000;

// Parse CLI args (T11: --minimized flag for auto-start)
const startMinimized = process.argv.includes("--minimized");

// GAIA_BIN in an unpackaged build: use that backend and leave the user's install alone.
const devQa = resolveDevQaMode({ isPackaged: app.isPackaged, env: process.env });
if (devQa) console.log(`[main] Dev QA mode: backend ${devQa.gaiaBin}; installer and pidfile skipped`);

// Load app.config.json if available
let appConfig = {};
try {
  const configPath = path.join(__dirname, "app.config.json");
  if (fs.existsSync(configPath)) {
    appConfig = JSON.parse(fs.readFileSync(configPath, "utf8"));
  }
} catch (error) {
  console.warn("Could not load app.config.json:", error.message);
}

const windowConfig = appConfig.window || {
  width: 1200,
  height: 800,
  minWidth: 800,
  minHeight: 500,
};

// ── State ──────────────────────────────────────────────────────────────────

let backendProcess = null;
let backendCleanupPending = null;
let backendHealthMonitoringEnabled = false;
let backendHealthMonitor = null;
// The in-flight startBackend(), so a quit during startup can wait for the
// spawn and stop it instead of leaving it behind.
let backendStarting = null;
// Set as cleanup() begins; startup stops at its next step once it is.
let shutdownStarted = false;
// Set once an update install starts quitting the app.
let updateQuitStarted = false;
let backendPort = DEFAULT_BACKEND_PORT;
// The backend answered its health check and has not exited since.
let backendAnswering = false;
// The port of the backend this app spawned; only it is sent the API token.
let spawnedBackendPort = null;
let healthCheckUrl = `http://localhost:${backendPort}/api/health`;
let backendStderrTail = [];
// The damaged file the last backend to exit named, still being read; null for any other exit.
let backendDamage = null;
let isIntentionalKill = false;
let mainWindow = null;

// The window shows EngineInstallScreen, not the app, until the backend answers.
let showingInstallScreen = false;

/** @type {ReturnType<typeof createEngineInstall> | null} */
let engineInstall = null;

/** @type {TrayManager | null} */
let trayManager = null;
/** Settles once the tray knows whether this desktop shows tray icons. */
let trayHostReady = null;

/** @type {AgentProcessManager | null} */
let agentProcessManager = null;

/** @type {NotificationService | null} */
let notificationService = null;

/** @type {KeepAwake | null} */
let keepAwake = null;

/** @type {ReturnType<typeof createBrowserPaneService> | null} */
let browserPane = null;

/** @type {Awaited<ReturnType<typeof startPaneBridge>> | null} */
let paneBridge = null;

/** @type {DevServerSupervisor | null} */
let devServers = null;

/** Where the agent finds the pane's bridge; the backend is told through PANE_DISCOVERY_ENV. */
function paneDiscoveryFile() {
  return paneDiscoveryPath({
    devQa: Boolean(devQa),
    customUserData: app.commandLine.hasSwitch("user-data-dir"),
    userDataDir: app.getPath("userData"),
    gaiaDir: _GAIA_DIR,
  });
}
/** @type {ReturnType<typeof startTerminalService>} */
let terminalManager = null;

/** @type {PortManager} */
const portManager = new PortManager({
  logger: { log: console.log.bind(console), error: console.error.bind(console) },
});

/**
 * Set to true when the user explicitly quits (via tray "Quit" or Cmd+Q).
 * Prevents minimize-to-tray from intercepting the close event.
 */
let isQuitting = false;

/** Any quit is under way, an update install's included: start no backend. */
function quitStarted() {
  return shutdownStarted || isQuitting || updateQuitStarted;
}

// Tells the backend when the window is in the tray or minimised, so GAIA can
// give the models' memory back while nobody is looking at it.
const windowVisibility = createWindowVisibility({
  getPort: () => (backendAnswering ? backendPort : null),
  getWindows: () => (mainWindow && !mainWindow.isDestroyed() ? [mainWindow] : []),
  quitting: quitStarted,
});

// ── Backend Process ────────────────────────────────────────────────────────

/**
 * Terminate backends left running by a previous launch.
 *
 * The desktop app may crash, leaving an orphaned `gaia chat --ui` process. On
 * Windows that process keeps an open handle on `gaia.exe`, so the next
 * upgrade's `uv pip install --refresh` fails with `os error 32` (file in use)
 * — issue #1388. We MUST run this BEFORE the installer (`engineInstall.run()`),
 * not just before spawning the new backend, so the executable can be replaced.
 *
 * Each app records its backend under ~/.gaia/backend-pids/<app pid>.pid. Only
 * backends whose app is gone are stopped, and only once verified to be a GAIA
 * backend (issue #782): another copy of the app sharing ~/.gaia keeps its own
 * (issue #7062).
 */
async function cleanupOrphanedBackend() {
  await cleanupOrphanedBackends({
    gaiaDir: _GAIA_DIR,
    killBackend: (pid) => portManager.killBackend(pid),
    logger: console,
  });
}

/** What the user reads when GAIA's backend program can't be found: what to do, and where it looked. */
function missingBackendMessage() {
  const looked = [backendInstaller.BUNDLED_GAIA_BIN, backendInstaller.GAIA_BIN].filter(Boolean).join(", ");
  return (
    "GAIA's backend program is missing, so GAIA can't start: the app's files are incomplete. " +
    `Reinstall GAIA from https://amd-gaia.ai/#install. Looked for ${looked} and for gaia on PATH.`
  );
}

/** The backend program is there but the OS would not run it. */
function blockedBackendError(gaiaCmd, cause) {
  return Object.assign(
    new Error(
      `GAIA's backend program could not be started (${cause.message}). ` +
        `Security software may be blocking it: allow ${gaiaCmd}, then choose Restart GAIA. ` +
        `If that doesn't help, reinstall GAIA from https://amd-gaia.ai/#install. Logs: ${_MAIN_LOG_PATH}`,
      { cause }
    ),
    { terminal: true }
  );
}

/**
 * Start the GAIA Python backend. Expects the backend installer to have
 * already ensured the venv is populated — callers should await
 * `engineInstall.run()` first.
 *
 * Returns the ChildProcess, or null if the gaia binary cannot be found
 * (shouldn't happen post-ensureBackend, but we guard just in case).
 */
async function startBackend() {
  const gaiaCmd = devQa ? devQa.gaiaBin : backendInstaller.findGaiaBin();

  if (!gaiaCmd) {
    console.error(
      "[main] GAIA backend not found even after install — cannot start backend"
    );
    return null;
  }

  // F5: always spawn on a free random port. Never reuse/probe — the
  // probe-and-reuse path is spoofable and leaves orphans (issue #782).
  try {
    backendPort = await portManager.findFreePort();
  } catch (err) {
    throw new Error(
      `Could not reserve a local port for the GAIA backend: ${err.message}. ` +
        "Check that security software isn't blocking 127.0.0.1, then relaunch GAIA. " +
        `Logs: ${_MAIN_LOG_PATH}`,
      { cause: err }
    );
  }
  healthCheckUrl = `http://localhost:${backendPort}/api/health`;
  // Defensively clean up any orphaned backend in case bootstrap was skipped
  // on this path. A no-op once earlier startup removed the orphans' records.
  // Dev QA mode leaves it alone: it belongs to the installed app's backend.
  if (!devQa) await cleanupOrphanedBackend();

  console.log(`Starting backend: ${gaiaCmd} chat --ui --ui-port ${backendPort}`);
  spawnedBackendPort = backendPort;
  const childPort = backendPort;

  // Reset per-spawn state so a fresh crash dialog doesn't mix tails.
  backendStderrTail = [];
  backendDamage = null;
  isIntentionalKill = false;

  let child;
  try {
    child = spawn(
      gaiaCmd,
      ["chat", "--ui", "--ui-port", String(backendPort)],
      {
        cwd: os.homedir(),  // Electron's cwd is "/" on macOS when launched from Finder
        stdio: ["ignore", "pipe", "pipe"],
        // GAIA_APP_PID: GAIA's daemon unloads its models once this app exits
        // and no other GAIA client is using them.
        // GAIA_BUNDLED_LEMONADE_DIR: where EmbeddedLemonade.install() finds the
        // archive this app ships (electron-builder.yml) instead of downloading it.
        // GAIA_BROWSER_PANE_DISCOVERY: the agent finds this app's browser pane, never another app's.
        env: {
          ...process.env,
          GAIA_APP_PID: String(process.pid),
          [PANE_DISCOVERY_ENV]: paneDiscoveryFile(),
          // Piped stdout is block-buffered: a dying backend's last lines would never arrive.
          PYTHONUNBUFFERED: "1",
          ...(app.isPackaged && {
            GAIA_BUNDLED_LEMONADE_DIR: path.join(process.resourcesPath, "vendor", "lemonade"),
            // The daemon exits once this is deleted: a Trashed macOS app or a
            // deleted AppImage runs no uninstall step. An AppImage's exe is a mount.
            GAIA_APP_PATH: process.env.APPIMAGE || app.getPath("exe"),
          }),
        },
        detached: false,
        windowsHide: true, // Prevent console window flash on Windows
      }
    );
  } catch (err) {
    // Windows throws here, with no "error" event, when a policy blocks the program.
    spawnedBackendPort = null;
    throw blockedBackendError(gaiaCmd, err);
  }
  // No pid: it never ran, so "error" comes and "exit" never does.
  if (child.pid === undefined) {
    const [err] = await once(child, "error");
    spawnedBackendPort = null;
    throw blockedBackendError(gaiaCmd, err);
  }

  child.stdout.on("data", (data) => {
    const line = data.toString().trim();
    if (line) console.log(`[backend] ${line}`);
  });

  // Kept whole beside the tail: a line can arrive in two chunks.
  let stderrText = "";
  child.stderr.on("data", (data) => {
    const chunk = data.toString();
    stderrText = (stderrText + chunk).slice(-16384);
    chunk.split(/\r?\n/).forEach((line) => {
      if (!line) return;
      console.log(`[backend] ${line}`);
      // Cap per-line length so pathological no-newline backend output
      // can't balloon the in-memory tail or the crash-dialog body.
      const capped =
        line.length > 2048 ? line.slice(0, 2048) + "…[truncated]" : line;
      backendStderrTail.push(capped);
      if (backendStderrTail.length > 20) backendStderrTail.shift();
    });
  });

  child.on("error", (err) => {
    console.error("Failed to start backend:", err.message);
  });

  // Record this backend so a later launch can stop it if this app dies
  // without stopping it. The record is removed when the child exits.
  if (!devQa) {
    try {
      const file = recordBackend({ gaiaDir: _GAIA_DIR, ownerPid: process.pid, backendPid: child.pid });
      console.log(`[main] Wrote backend pidfile ${file} (pid=${child.pid})`);
    } catch (err) {
      console.warn(`[main] Could not write backend pidfile: ${err.message}`);
    }
  }

  child.on("exit", (code, signal) => {
    // Any exit we didn't ask for leaves the window without a backend, even code 0.
    const crashed = !isIntentionalKill && !isQuitting;
    if (crashed) {
      console.error(`Backend exited with code ${code} (signal=${signal}, pid=${child.pid})`);
    }
    if (backendProcess === child) backendProcess = null;
    if (!backendProcess) backendAnswering = false;
    // Whatever binds the port next is not ours, so it gets no token.
    if (spawnedBackendPort === childPort) spawnedBackendPort = null;
    if (trayManager && !isQuitting) trayManager.setBackendAlive(false);

    // Once restarts run out, the supervisor's onStopped shows the crash dialog.
    // A damaged file isn't a crash: retrying can't fix it, and the window offers the repair.
    if (crashed && code === DAMAGED_EXIT) {
      backendDamage = damagedFileOf(child, () => stderrText);
      void backendDamage.then((file) => {
        if (isQuitting) return;
        if (file) {
          backendSupervisor.damaged(file);
          // Started hidden in the tray, GAIA would otherwise wait unseen.
          bringWindowUp();
        } else backendSupervisor.crashed({ code, signal });
      });
    } else if (crashed) backendSupervisor.crashed({ code, signal });

    // Remove this app's record, unless a newer backend already replaced it.
    if (!devQa) {
      try {
        forgetBackend({ gaiaDir: _GAIA_DIR, ownerPid: process.pid, backendPid: child.pid });
      } catch (err) {
        console.warn(`[main] Failed to remove backend pidfile: ${err.message}`);
      }
    }
  });

  // "close" waits for stdio to drain, so the tail holds the backend's last words.
  child.once("close", (code, signal) => {
    if (isIntentionalKill || isQuitting) return;
    const tail = backendStderrTail.length ? backendStderrTail.join("\n") : "(nothing on stderr)";
    console.error(`[main] Backend pid ${child.pid} closed (code=${code}, signal=${signal}). Last stderr lines:\n${tail}`);
  });

  return child;
}

/** Stop a backend tree and keep its handle pending until termination is verified. */
async function stopBackendTree(proc, opts) {
  backendCleanupPending = proc;
  isIntentionalKill = true;
  try {
    const result = await portManager.killBackend(proc, opts);
    if (!result || !Array.isArray(result.survivors)) {
      throw new Error("The backend stop did not confirm that its process tree exited.");
    }
    if (result.survivors.length) {
      throw new Error(`The backend process tree is still running (pid ${result.survivors.join(", ")}).`);
    }
    if (result.verified !== true) {
      throw new Error(
        "The backend process tree could not be verified as stopped. " +
          "Quit GAIA, end any leftover GAIA or Python processes in Task Manager, then reopen GAIA."
      );
    }
  } catch (err) {
    isIntentionalKill = false;
    throw err;
  }
  if (backendCleanupPending === proc) backendCleanupPending = null;
  if (backendProcess === proc) backendProcess = null;
}

/**
 * Start a new backend for the supervisor and resolve once it answers.
 * Rejects when it exits first or never answers, so the supervisor retries.
 * A backend still alive here is a hung one Restart GAIA was pressed for:
 * stop it first, or the new backend would run beside it on a new port.
 */
async function restartBackend() {
  const previousBackend = backendCleanupPending || backendProcess;
  const patient = { tableTimeoutMs: RESTART_TABLE_TIMEOUT };
  if (previousBackend) await stopBackendTree(previousBackend, patient);

  backendStarting = startBackend();
  const child = await backendStarting;
  if (!child) throw Object.assign(new Error(missingBackendMessage()), { terminal: true });
  if (quitStarted()) {
    await stopBackendTree(child);
    throw new Error("GAIA is quitting, so the restarted backend was stopped.");
  }
  backendProcess = child;
  const alive = () => child.exitCode === null && child.signalCode === null;
  const ready = await waitForBackend(RESTART_TIMEOUT, alive);
  if (!ready) {
    if (!alive()) {
      const damagedFile = await backendDamage;
      if (damagedFile) throw Object.assign(new Error(damagedFile.reason), { terminal: true, damagedFile });
      throw new Error(`The backend exited (code ${child.exitCode}, signal ${child.signalCode}) before it answered.`);
    }
    await stopBackendTree(child, patient);
    throw new Error(`The backend did not answer within ${RESTART_TIMEOUT / 1000} s.`);
  }
  enableBackendHealthMonitoring();
  console.log(`[main] Backend restarted on port ${backendPort} (pid=${child.pid})`);
  backendAnswering = true;
  windowVisibility.backendStarted();
  if (trayManager) {
    trayManager.setBackendPort(backendPort);
    trayManager.setBackendAlive(true);
  }
  return { port: backendPort };
}

/** What the renderer needs: the supervisor's state plus the API base to use. */
function backendStateForRenderer(state) {
  return { ...state, apiBase: state.port ? buildIndexQuery(state.port).api : null };
}

const backendSupervisor = createBackendSupervisor({
  start: restartBackend,
  onStopped: (state) => {
    void handleBackendCrash(state);
  },
  onState: (state) => {
    if (backendHealthMonitor) {
      if (backendHealthMonitoringEnabled && state.status === "running") backendHealthMonitor.start();
      else backendHealthMonitor.stop();
    }
    console.log(
      `[main] Backend ${state.status}` +
        (state.status === "restarting" ? ` (try ${state.attempt} of ${state.maxRestarts})` : "") +
        (state.lastError ? `: ${state.lastError}` : "")
    );
    // A backend up again after a failed start leaves nothing to roll back from.
    if (state.status === "running") autoUpdater.clearStartFailure();
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send("backend:state", backendStateForRenderer(state));
    }
  },
});

backendHealthMonitor = createBackendHealthMonitor({
  check: checkBackendHealth,
  isBusy: () => Boolean(trayManager && trayManager.answerRunning),
  onSlow: (error) => {
    console.warn(`[main] ${error.message} It is still running, so GAIA keeps waiting for it.`);
  },
  onUnhealthy: (error, failures) => {
    const message = error && error.message ? error.message : String(error);
    const reason = new Error(`Health check failed ${failures} consecutive times: ${message}`);
    console.warn(`[main] ${reason.message}`);
    backendSupervisor.healthFailed(reason);
  },
});

function enableBackendHealthMonitoring() {
  if (quitStarted()) return;
  backendHealthMonitoringEnabled = true;
  if (backendSupervisor.getState().status === "running") backendHealthMonitor.start();
}

ipcMain.handle("backend:get-state", () => backendStateForRenderer(backendSupervisor.getState()));
ipcMain.handle("backend:restart", () => {
  backendSupervisor.restartNow();
  return backendStateForRenderer(backendSupervisor.getState());
});

let repairing = null;
/** The user's click on the damaged-file screen. The file is the one main found, never the page's choice. */
ipcMain.handle("backend:repair-damaged", () => {
  const damaged = (engineInstall && engineInstall.damagedFile()) || backendSupervisor.getState().damagedFile;
  if (!damaged) throw new Error("No damaged file is waiting to be repaired.");
  if (!repairing) {
    console.log(`[main] Repairing the damaged ${damaged.kind} file ${damaged.path} (${damaged.reason})`);
    const gaiaBin = devQa ? devQa.gaiaBin : backendInstaller.findGaiaBin();
    repairing = repairDamagedFile({ gaiaBin, kind: damaged.kind }).finally(() => {
      repairing = null;
    });
  }
  return repairing;
});

/**
 * Tell the user the backend stopped and offer Restart / Save diagnostics /
 * Quit. Invoked by the supervisor's onStopped once automatic restarts run out.
 */
async function handleBackendCrash(state) {
  const { code = null, signal = null } = state.lastExit || {};
  autoUpdater.reportStartFailure();
  try {
    const choice = await showBackendCrashDialog({
      dialog,
      app,
      code,
      signal,
      reason: state.lastError,
      tailLines: backendStderrTail.slice(-8),
      writeDiagnostics: () => portManager.writeDiagnosticsBundle(),
      // The backend is gone, so there is no running work to ask about.
      beforeQuit: () => { fatalQuitting = true; },
      parent: mainWindow,
    });
    console.log(`[main] Backend crash: user chose ${choice}`);
  } catch (err) {
    console.error("[main] handleBackendCrash failed:", err.message);
  }
}

/**
 * The window's page died (a crash, or the PC ran out of memory) while the
 * backend and agents run on: offer to reload the window, or to quit.
 */
async function handleRendererGone(contents, { reason }) {
  if (!mainWindow || mainWindow.isDestroyed() || contents !== mainWindow.webContents) {
    _fatalHandler(new Error(`render-process-gone: reason=${reason} (not GAIA's window)`));
    return;
  }
  try {
    const choice = await showRendererGoneDialog({ dialog, parent: mainWindow, reason });
    console.log(`[main] Window stopped working (${reason}): user chose ${choice}`);
    if (choice === "reload") {
      // Built afresh, so a backend restarted on a new port is the one it reaches.
      try {
        await loadApp();
      } catch (err) {
        // A page that dies again while loading fires render-process-gone, which asks again.
        console.error(`[main] Reload after window crash failed: ${err.stack || err}`);
      }
    } else {
      app.quit();
    }
  } catch (err) {
    _fatalHandler(err);
  }
}

async function waitForBackend(timeoutMs, isAlive = () => true) {
  const start = Date.now();

  while (Date.now() - start < timeoutMs && isAlive()) {
    try {
      const left = timeoutMs - (Date.now() - start);
      await checkBackendHealth(undefined, Math.min(BACKEND_HEALTH_CHECK_TIMEOUT, Math.max(1, left)));
      return true;
    } catch {
      await new Promise((r) => setTimeout(r, 500));
    }
  }
  return false;
}

/** Rejects with `timedOut: true` when the backend took the request but never answered it. */
function checkBackendHealth(signal, timeoutMs = BACKEND_HEALTH_CHECK_TIMEOUT) {
  const http = require("http");
  return new Promise((resolve, reject) => {
    let settled = false;
    let deadline = null;
    let req = null;
    const onAbort = () => {
      const error = new Error("Health check was cancelled.");
      finish(reject, error);
      req.destroy(error);
    };
    const finish = (handler, value) => {
      if (settled) return;
      settled = true;
      if (deadline) clearTimeout(deadline);
      if (signal) signal.removeEventListener("abort", onAbort);
      handler(value);
    };
    req = http.get(healthCheckUrl, (res) => {
      if (res.statusCode !== 200) {
        finish(reject, new Error(`Health endpoint returned status ${res.statusCode}.`));
        res.destroy();
        return;
      }
      res.once("end", () => finish(resolve));
      res.once("aborted", () => finish(reject, new Error("Health endpoint response was aborted.")));
      res.once("close", () => {
        if (!res.complete) finish(reject, new Error("Health endpoint response closed before completion."));
      });
      res.once("error", (error) => finish(reject, error));
      res.resume();
    });
    deadline = setTimeout(() => {
      const error = new Error(`Health endpoint did not answer within ${timeoutMs / 1000} s.`);
      error.timedOut = true;
      finish(reject, error);
      req.destroy(error);
    }, timeoutMs);
    req.once("error", (error) => finish(reject, error));
    if (signal) {
      if (signal.aborted) onAbort();
      else signal.addEventListener("abort", onAbort, { once: true });
    }
  });
}

// ── Window ─────────────────────────────────────────────────────────────────

function findDistPath() {
  // Check multiple locations (dev vs packaged)
  const candidates = [
    path.join(__dirname, "dist", "index.html"), // Development
    path.join(process.resourcesPath || "", "dist", "index.html"), // Packaged (extraResource)
    path.join(__dirname, "..", "dist", "index.html"), // Alternative packaged
  ];

  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) {
      return path.dirname(candidate);
    }
  }
  return null;
}

/** Refuse a link loudly — the user clicked it, so they get told why nothing happened. */
function reportBlockedLink(url) {
  const locale = app.getLocale();
  warnAboutLink(
    linkNoticeText(locale).blockedTitle,
    describeBlockedUrl(url, locale),
    describeBlockedUrl(url),
    locale,
  );
}

function reportLinkNotOpened(url, err) {
  const locale = app.getLocale();
  warnAboutLink(
    linkNoticeText(locale).notOpenedTitle,
    describeOpenFailure(url, err, locale),
    describeOpenFailure(url, err),
    locale,
  );
}

// The log line stays English so bug reports stay readable.
function warnAboutLink(title, message, logMessage, locale) {
  console.error(`[main] ${logMessage}`);
  // Non-blocking and parented: showErrorBox would freeze the main process.
  dialog
    .showMessageBox(mainWindow && !mainWindow.isDestroyed() ? mainWindow : null, {
      type: "warning",
      title,
      message: title,
      detail: message,
      buttons: [linkNoticeText(locale).ok],
      noLink: true,
    })
    .catch((err) =>
      console.error(
        `[main] Could not show the "${title}" dialog: ${err && err.message ? err.message : err}`
      )
    );
}

// Windows and macOS draw the native controls into the app's own top row; Linux
// keeps the system frame (services/window-frame.cjs).
const TITLE_BAR_KIND = titleBarKind(process.platform);
const HEX_COLOR = /^#[0-9a-fA-F]{6}$/;

// The renderer sends its canvas and text colors so the controls match the theme.
ipcMain.handle("window:set-titlebar-colors", (_event, colors) => {
  const { color, symbolColor } = colors || {};
  if (!HEX_COLOR.test(color) || !HEX_COLOR.test(symbolColor)) {
    throw new Error(`Title bar colors must be #rrggbb, got ${JSON.stringify(colors)}`);
  }
  if (TITLE_BAR_KIND === "overlay" && mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.setTitleBarOverlay({ color, symbolColor });
  }
  return true;
});

// Settings › Quit GAIA. The quit guard still asks when work would be lost.
ipcMain.handle("app:quit", () => {
  app.quit();
});

// Registered once: createWindow runs again on every macOS reopen, and the session is shared.
function titleDownloadSaveDialogs() {
  // An export is a blob: download, and Chromium titles its Save dialog with the blob URL.
  session.defaultSession.on("will-download", (_event, item) => {
    item.setSaveDialogOptions({
      title: "Save from GAIA",
      defaultPath: saveFolderFor(item.getFilename()),
    });
  });
}

// Windows throws when the user's Downloads folder is missing or redirected away; the dialog still lets them pick one.
function saveFolderFor(filename) {
  try {
    return path.join(app.getPath("downloads"), filename);
  } catch (err) {
    console.warn(`[GAIA] No Downloads folder to suggest for ${filename}: ${err.message}`);
    return filename;
  }
}

let setDesktopDock;
ipcMain.handle("computer-use:dock", (event, active, beside = false, repair = false) => {
  if (!mainWindow || mainWindow.isDestroyed() || event.sender !== mainWindow.webContents ||
      event.senderFrame !== mainWindow.webContents.mainFrame || typeof active !== "boolean" || typeof beside !== "boolean") {
    throw new Error("Invalid desktop window request");
  }
  return setDesktopDock(active, beside, repair === true);
});

function createWindow() {
  mainWindow = new BrowserWindow({
    ...titleBarOptions(process.platform),
    width: windowConfig.width,
    height: windowConfig.height,
    minWidth: windowConfig.minWidth,
    minHeight: windowConfig.minHeight,
    title: APP_NAME,
    icon: appIconPath(),
    show: false, // Don't show until ready (prevents flash)
    webPreferences: {
      nodeIntegration: false,
      contextIsolation: true,
      sandbox: true,
      webSecurity: true,
      preload: path.join(__dirname, "preload.cjs"), // C2 fix: expose IPC via contextBridge
    },
  });

  const zoom = keepZoom(mainWindow, { getStore: () => trayManager });
  setDesktopDock = require("./services/desktop-dock.cjs").desktopDock(mainWindow, require("electron").screen);

  // No File/Edit/View menu: hiding the bar alone still lets Alt bring it back.
  // macOS keeps its menu, which carries copy, paste and quit.
  if (process.platform !== "darwin") {
    Menu.setApplicationMenu(null);
    installWindowKeys(mainWindow.webContents, {
      devTools: !app.isPackaged,
      onZoom: zoom.remember,
      onQuit: () => app.quit(),
    });
  }
  mainWindow.setMenuBarVisibility(false);
  installContextMenu(mainWindow, { Menu, clipboard, locale: app.getLocale() });

  // Open external links in the default browser. The URL here is already
  // RESOLVED against the file:// document, so a scheme-less markdown link
  // arrives as file:///C:/… — check the scheme before handing it to the OS.
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (isAllowedExternalUrl(url)) {
      openExternalSafely(shell, url, (err) => reportLinkNotOpened(url, err));
    } else {
      reportBlockedLink(url);
    }
    return { action: "deny" };
  });

  // Nothing may navigate the app window away from its own document. In-page
  // anchors pass; web links open in the browser; everything else is refused.
  mainWindow.webContents.on("will-navigate", (event, url) => {
    const currentUrl = mainWindow.webContents.getURL();
    if (isInAppNavigation(url, currentUrl)) return;
    event.preventDefault();
    if (isAllowedExternalUrl(url)) {
      openExternalSafely(shell, url, (err) => reportLinkNotOpened(url, err));
      return;
    }
    reportBlockedLink(url);
  });

  // ── Minimize-to-tray on close (C4 fix), first-close notice, quit guard ──
  attachWindowGuards(mainWindow, {
    app,
    guard: quitGuard,
    getTray: () => trayManager,
    isQuitting: () => isQuitting,
    platform: process.platform,
    reportNoticeError: (err) => {
      console.error("[main] First-close notice failed:", err.message);
      const { message, detail } = trayManager.closeNoticeText();
      dialog.showErrorBox(
        "GAIA is still running",
        `${message} ${detail}\n\n(The usual notice failed: ${err.message})`
      );
    },
  });

  mainWindow.on("closed", () => {
    mainWindow = null;
    if (trayManager) trayManager.windowClosed();
  });
  windowVisibility.watch(mainWindow);

  // Show window when ready (unless --minimized or startMinimized config)
  revealWhenReady(mainWindow, (via) => {
    console.log(`[main] Window ready to show (${via})`);
    Promise.resolve(trayHostReady).then(() => {
      if (!mainWindow || mainWindow.isDestroyed()) return;
      // Never start hidden where no tray icon would bring the window back.
      const canHide = Boolean(trayManager && trayManager.trayHost.available);
      const shouldStartMinimized =
        canHide && (startMinimized || trayManager.startMinimized);

      if (!shouldStartMinimized) {
        console.log("[main] mainWindow.show() called");
        mainWindow.show();
      } else {
        console.log("[main] Starting minimized to tray");
      }
    });
  });

  return mainWindow;
}

async function loadApp() {
  const distPath = findDistPath();

  if (distPath) {
    // Always load the bundled frontend from the asar. The backend only
    // serves the API (no frontend files in the pip package), so loading
    // http://localhost:4200/ would show raw JSON instead of the UI.
    //
    // Pass the real backend base URL as a query parameter so the renderer
    // can reach whatever random port port-manager picked (see #851). The
    // renderer (apiBase.ts) validates this value against an allowlist
    // before using it — keep buildIndexQuery in sync with TRUSTED_API_RE.
    const indexPath = path.join(distPath, "index.html");
    const indexQuery = showingInstallScreen ? INSTALL_SCREEN_QUERY : buildIndexQuery(backendPort);
    console.log("Loading app from:", indexPath, "query:", indexQuery);
    // Use pathToFileURL so the file:// URL always has forward slashes on
    // Windows — Chromium 130+ (Electron 40) rejects backslash file URLs
    // that Node's url.format() (used by loadFile) produces on Windows.
    const fileUrl = pathToFileURL(indexPath);
    fileUrl.search = new URLSearchParams(indexQuery).toString();
    await mainWindow.loadURL(fileUrl.href);
  } else {
    // Show a simple loading/error page. Percent-encoded: an unescaped `#`
    // in a data: URL starts the fragment and truncates the document there.
    const waitingHtml = `<!DOCTYPE html>
      <html lang="en">
        <head>
          <title>${APP_NAME}</title>
          <style>
            /* Standalone page: it loads from a data: URL and never sees
             * src/styles/index.css, so the dark theme's role values are
             * mirrored here. Keep them in step with that file. */
            :root {
              --bg-primary: #20201E;
              --text-primary: #F3F1EE;
              --text-secondary: #B2B0AE;
            }
            body {
              font-family: -apple-system, BlinkMacSystemFont, sans-serif;
              display: flex;
              align-items: center;
              justify-content: center;
              height: 100vh;
              margin: 0;
              background: var(--bg-primary);
              color: var(--text-primary);
            }
            .hint { color: var(--text-secondary); font-size: 12px; }
          </style>
        </head>
        <body>
          <div style="text-align:center;">
            <h1>${APP_NAME}</h1>
            <p>Waiting for backend to start...</p>
            <p class="hint">Backend: http://localhost:${backendPort}</p>
          </div>
        </body>
      </html>`;
    mainWindow
      .loadURL("data:text/html;charset=utf-8," + encodeURIComponent(waitingHtml))
      .catch((err) =>
        console.error(`[main] Could not show the waiting page: ${err && err.message ? err.message : err}`)
      );
  }
}

// ── Services Setup ─────────────────────────────────────────────────────────

/**
 * Recreate the window after it was closed (macOS keeps the app running).
 * Services are re-pointed at it, not re-created: their IPC handlers stay.
 * @returns {Electron.BrowserWindow}
 */
function reopenWindow() {
  createWindow();
  // Asked for from the tray or the dock: show it even when starting minimized.
  const reopened = mainWindow;
  revealWhenReady(reopened, () => !reopened.isDestroyed() && reopened.show());
  if (trayManager) trayManager.mainWindow = mainWindow;
  if (notificationService) notificationService.mainWindow = mainWindow;
  if (browserPane) browserPane.attach(mainWindow);
  loadApp().catch((err) => {
    console.error("[main] Failed to load the reopened window:", err.message);
    dialog.showErrorBox("GAIA", `GAIA couldn't reopen its window: ${err.message}`);
  });
  return mainWindow;
}

function startTerminal() {
  return startTerminalService({
    ipcMain,
    loadPty: () => require("node-pty"),
    loadHeadless: () => require("@xterm/headless").Terminal,
    log: (message) => console.error(`[main] ${message}`),
    isTrustedSender: (sender) =>
      Boolean(mainWindow) && !mainWindow.isDestroyed() && sender === mainWindow.webContents,
    hookDir: path.join(app.getPath("userData"), "terminal"),
    windowContents: () => (mainWindow && !mainWindow.isDestroyed() ? mainWindow.webContents : null),
  });
}

function initializeServices() {
  console.log("[main] Initializing services...");

  // T2: Agent Process Manager (manages OS agent subprocesses)
  agentProcessManager = new AgentProcessManager();

  // T1: Tray Manager (system tray icon + context menu)
  trayManager = new TrayManager(mainWindow, {
    backendPort,
    reopenWindow: () => reopenWindow(),
  });
  trayManager.create();
  trayHostReady = probeTrayHost()
    .then((host) => {
      if (trayManager) trayManager.setHost(host);
    })
    .catch((err) => {
      // The host stays unknown, so closing quits instead of hiding.
      console.error(`[main] Could not record the tray host: ${err.message}`);
    });
  try {
    trayManager.syncLoginItem();
  } catch (err) {
    console.error(`[main] Could not read the sign-in start setting: ${err.message}`);
  }

  // T5: Notification Service (routes agent notifications to OS + renderer)
  notificationService = new NotificationService(
    mainWindow,
    agentProcessManager,
    trayManager
  );

  // #5226: hold off idle sleep while a chat turn runs
  keepAwake = new KeepAwake();

  folderDialog.registerIpcHandlers();
  computerUse.registerIpcHandlers({ getPort: () => backendPort });

  // GAIA's backend, the pane bridge, and GAIA's other local services: no pane page may reach any.
  const appPorts = () => [backendPort, ...(paneBridge ? [paneBridge.port] : []), ...servicePorts()];

  // Dev servers the agent starts; ones a crash left running are stopped first.
  devServers = new DevServerSupervisor({
    dir: path.join(app.getPath("userData"), "dev-servers"),
    blockedPorts: appPorts,
    onChange: () => {
      if (browserPane) browserPane.publish();
    },
  });
  devServers.start();

  // A browser beside the chat; its pages can't reach GAIA's own backend.
  browserPane = createBrowserPaneService({
    ipcMain,
    session: session.fromPartition(PANE_PARTITION),
    shell,
    safeStorage,
    isPackaged: app.isPackaged,
    userDataDir: app.getPath("userData"),
    savePathFor: saveFolderFor,
    locale: app.getLocale(),
    // GAIA's backend, the bridge and GAIA's other local services: no pane page may reach any.
    blockedPorts: appPorts,
    devServers,
  });
  browserPane.attach(mainWindow);

  // Before the bridge: the agent runs its commands in the terminal through it.
  terminalManager = startTerminal();

  // The agent reaches the pane and the terminal through this loopback bridge, in-process or from a sidecar.
  startPaneBridge({
    discoveryFile: paneDiscoveryFile(),
    handlers: createPaneBridgeHandlers({
      getHost: () => browserPane.getHost(),
      devServers,
      appVersion: app.getVersion(),
      getTerminals: () => (terminalManager ? terminalManager.agent : null),
    }),
  })
    .then((bridge) => {
      paneBridge = bridge;
    })
    .catch((err) => {
      console.error(`[main] The desktop bridge did not start, so the agent can't use the pane or the terminal: ${err.message}`);
    });

  console.log("[main] Services initialized");
}

// ── Windows Jump List (T11) ────────────────────────────────────────────────

function setupJumpList() {
  if (process.platform !== "win32") return;

  try {
    app.setJumpList([
      {
        type: "tasks",
        items: [
          {
            type: "task",
            title: "Open GAIA",
            description: "Show the GAIA window",
            program: process.execPath,
            args: "",
            iconPath: process.execPath,
            iconIndex: 0,
          },
        ],
      },
    ]);
    console.log("[main] Windows Jump List configured");
  } catch (err) {
    console.warn("[main] Could not set Jump List:", err.message);
  }
}

// ── Backend Bootstrap (Phase A) ───────────────────────────────────────────

/** A failed install is on screen, even for a launch that started in the tray. */
function showInstallFailure(err) {
  // No frontend build to show it in: a source checkout that never ran `npm run build`.
  if (!findDistPath()) {
    _fatalHandler(err);
    return;
  }
  bringWindowUp();
}

function bringWindowUp() {
  const win = mainWindow && !mainWindow.isDestroyed() ? mainWindow : reopenWindow();
  if (win.isMinimized()) win.restore();
  win.show();
}

/** Lets an update fetch its backend before the restart, so the first launch is offline. */
function updateBackendHooks() {
  return {
    prefetchBackend: (version) => backendInstaller.prefetchBackend(version, { isPackaged: app.isPackaged }),
    isBackendPrefetched: backendInstaller.isBackendPrefetched,
  };
}

/** Setup failed after an update: download the version before it and restart into it. */
async function goBackToPreviousVersion() {
  autoUpdater.init(null, { confirmRestart: async () => true, ...updateBackendHooks() });
  await autoUpdater.revertUpdate();
}

// ── App Lifecycle ──────────────────────────────────────────────────────────

// Note: electron-squirrel-startup was removed in Phase C of the
// desktop-installer plan. electron-builder's NSIS target does not need
// Squirrel's first-run shortcut bookkeeping — NSIS creates the Start Menu
// and Desktop shortcuts itself at install time.

// ── Single-instance lock ─────────────────────────────────────────────────
//
// GAIA Agent UI is a desktop app that the user may inadvertently launch
// twice (double-click in Finder, second click on the dock icon, second
// click in the Start Menu, autostart firing while the user already has
// the app open, etc.). Without a lock, two Electron instances would race:
//
//   • Both call backend-installer.cjs concurrently — interleaved log
//     writes, state file (~/.gaia/electron-install-state.json) flapping
//     between INSTALLING records, possibly half-installed venvs.
//   • Both spawn the Python backend on port 4200 — second crashes.
//   • Both register IPC handlers via ipcMain.handle(...) — Electron
//     throws "Attempted to register a second handler" and the second
//     instance dies.
//   • Two tray icons, two auto-updater singletons.
//
// requestSingleInstanceLock() is the standard Electron pattern: the first
// process to call it gets `true`, every subsequent launch on the same
// machine gets `false` and should immediately quit. The first instance
// receives a `second-instance` event and surfaces its window.
const gotTheSingleInstanceLock = app.requestSingleInstanceLock();
if (!gotTheSingleInstanceLock) {
  console.log("[main] Another GAIA Agent UI instance is already running — quitting");
  app.quit();
  // Use process.exit so we bail BEFORE app.whenReady() fires below.
  // app.quit() alone is async and the rest of this file would still
  // execute, racing with the first instance.
  process.exit(0);
}

// Before any window: the taskbar reads the ID when a window first appears.
if (process.platform === "win32") {
  app.setAppUserModelId(appUserModelId(app.isPackaged));
}

// Older builds registered gaia:// at runtime; nothing handles it any more.
if (app.isPackaged && app.isDefaultProtocolClient("gaia")) {
  const removed = app.removeAsDefaultProtocolClient("gaia");
  console.log(`[main] Removed stale gaia:// registration: ${removed}`);
}

app.on("second-instance", () => {
  // A second launch happened while we were running. Surface our window
  // (the user almost certainly wanted to see it).
  if (typeof mainWindow !== "undefined" && mainWindow && !mainWindow.isDestroyed()) {
    if (mainWindow.isMinimized()) mainWindow.restore();
    if (!mainWindow.isVisible()) mainWindow.show();
    mainWindow.focus();
  }
});

app.whenReady().then(async () => {
  // Every start-up step writes to ~/.gaia, so an unwritable one is a crash loop.
  const gaiaDirError = gaiaDirWriteError();
  if (gaiaDirError) {
    showGaiaDirNotWritable({
      error: gaiaDirError,
      dialogModule: dialog,
      appModule: app,
      locale: app.getLocale(),
    });
    return;
  }

  if (_inSafeMode) {
    await runSafeModePrompt({
      count: _crashCount,
      dialogModule: dialog,
      appModule: app,
      shellModule: shell,
    });
    return;
  }

  // The window, and the tray that keeps a closed one reachable, come before
  // anything that can take time, so an install runs in plain sight.
  titleDownloadSaveDialogs();
  installBackendAuth(session.defaultSession, { getPort: () => spawnedBackendPort });
  for (const ses of [session.defaultSession, session.fromPartition(PANE_PARTITION)]) {
    keepSpellCheckLocal(ses, {
      platform: process.platform,
      dictionariesDir: path.join(app.getPath("userData"), "dictionaries"),
    });
  }
  // Before the window: the desktop ties a window to its launcher when it appears.
  if (app.isPackaged) {
    try {
      const launcher = installAppImageLauncher();
      if (launcher.status !== "not-appimage") {
        console.log(`[main] AppImage launcher ${launcher.status}: ${launcher.entry}`);
      }
    } catch (err) {
      console.error(`[main] ${err.message}`);
    }
  }
  createWindow();
  initializeServices();
  engineInstall = createEngineInstall({
    installer: backendInstaller,
    ipcMain,
    shell,
    getWindow: () => mainWindow,
    isPackaged: app.isPackaged,
    onFailed: showInstallFailure,
    previousVersion: () => autoUpdater.previousVersion(),
    revert: goBackToPreviousVersion,
  });

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      reopenWindow();
    } else if (mainWindow) {
      mainWindow.show();
    }
  });

  // Decided before the window has a page, so a current backend never sees this screen.
  // Dev QA mode runs GAIA_BIN's backend and never installs one.
  if (!devQa) showingInstallScreen = !backendInstaller.isBackendCurrent();
  if (showingInstallScreen) await loadApp();

  // Both write to the user's ~/.gaia, so dev QA mode skips them.
  if (!devQa) {
    // Phase 0: seed bundled agents BEFORE the Python backend starts, so the
    // agent registry sees them on its first discovery pass. Failures here are
    // non-fatal — the app must still launch even if seeding is blocked (e.g.
    // permission error on ~/.gaia/agents).
    try {
      const seedResult = await agentSeeder.seedBundledAgents();
      if (seedResult.seeded.length > 0) {
        console.log("[main] Seeded agents:", seedResult.seeded);
      }
      if (seedResult.cleaned.length > 0) {
        console.log("[main] Cleaned legacy agents:", seedResult.cleaned);
      }
      if (seedResult.errors.length > 0) {
        console.warn(
          "[main] Agent seeding errors:",
          seedResult.errors.map((e) => e.id)
        );
      }
    } catch (err) {
      console.warn("[main] Agent seeding failed (non-fatal):", err);
    }

    // Phase A0: kill any orphaned backend from a previous launch BEFORE the
    // installer runs. On Windows a live `gaia chat --ui` holds an open handle on
    // gaia.exe, so an upgrade's `uv pip install --refresh` fails with os error 32
    // unless that process is gone first (issue #1388).
    await cleanupOrphanedBackend();
  }

  // Phase A: install or upgrade the Python backend behind EngineInstallScreen.
  if (showingInstallScreen) {
    const installed = await engineInstall.run();
    if (!installed) {
      console.log("[main] Quit during the backend install");
      return;
    }
    engineInstall.starting();
  }

  // Start the Python backend
  if (shutdownStarted) return;
  backendStarting = startBackend();
  let startFailure = null;
  try {
    backendProcess = await backendStarting;
  } catch (err) {
    if (!err.terminal) throw err;
    console.error(`[main] ${err.message}`);
    startFailure = err.message;
  }
  // The window reads this state and shows the failure instead of waiting for a backend.
  if (backendProcess) backendSupervisor.running(backendPort);
  else backendSupervisor.failedToStart(startFailure || missingBackendMessage());
  if (shutdownStarted) {
    console.log("[main] Quit during startup — not opening the window");
    return;
  }
  if (trayManager) trayManager.setBackendPort(backendPort);
  // macOS: the user closed the window during a long install.
  if (!mainWindow) reopenWindow();

  // Phase F: start the auto-updater (non-blocking). First check runs on
  // a 10s delay inside the module so it never competes with app launch.
  // Any failure here is logged and swallowed — the app continues to run
  // even if auto-update is unavailable.
  try {
    autoUpdater.init(mainWindow, { confirmRestart: confirmUpdateRestart, ...updateBackendHooks() });
  } catch (err) {
    console.error(
      "[main] Failed to init auto-updater:",
      err && err.message ? err.message : err
    );
  }

  // Setup Windows Jump List (T11)
  setupJumpList();

  // The install screen stays until the backend answers, then gives way to the app.
  if (!showingInstallScreen) await loadApp();

  // Wait for backend API to be reachable. The bundled frontend
  // (loaded from dist/index.html in the asar) auto-detects when the
  // API becomes available and dismisses its "Cannot connect" banner.
  // We do NOT reload the window with http://localhost:4200/ because
  // the pip-installed backend has no frontend files — only the API.
  let backendReady = false;
  if (backendProcess) {
    console.log("Waiting for backend to start...");
    backendReady = await waitForBackend(
      STARTUP_TIMEOUT,
      () => !quitStarted() && !backendSupervisor.getState().damagedFile
    );
    if (backendReady) {
      console.log("Backend API is ready on port", backendPort);
      backendAnswering = true;
      windowVisibility.backendStarted();
      enableBackendHealthMonitoring();
    } else {
      console.warn("Backend did not respond within timeout.");
    }
  }
  // Neither an older version nor more waiting gets past a damaged file.
  if (!backendReady && !backendSupervisor.getState().damagedFile) {
    autoUpdater.reportStartFailure();
    if (backendProcess) {
      waitForBackend(STARTUP_TIMEOUT * 10, () => !quitStarted()).then((ready) => {
        if (ready) {
          autoUpdater.clearStartFailure();
          backendAnswering = true;
          windowVisibility.backendStarted();
          enableBackendHealthMonitoring();
        } else if (backendProcess && !quitStarted() && backendSupervisor.getState().status === "running") {
          backendHealthMonitoringEnabled = true;
          backendSupervisor.healthFailed(
            new Error("The backend health endpoint did not respond during the startup grace period.")
          );
        }
      });
    }
  }

  if (showingInstallScreen) {
    showingInstallScreen = false;
    if (mainWindow) await loadApp();
  }

  // Auto-start enabled agents (T2); in dev QA mode the installed app owns them.
  if (agentProcessManager && !devQa) {
    try {
      await agentProcessManager.startAllEnabled();
    } catch (err) {
      console.error("Failed to auto-start agents:", err.message);
    }
  }

  // macOS and Linux: the shutdown is the OS's, so don't ask.
  powerMonitor.on("shutdown", () => quitGuard.allow());
}).catch((err) => {
  // Route explicit rejection through the safety-net so the user gets a
  // GAIA-branded dialog and a stack trace in the log (issue #934).
  _fatalHandler(err);
});

// ── Window-all-closed (C4 fix) ────────────────────────────────────────────
// Don't quit when window is hidden — tray keeps app alive
app.on("window-all-closed", () => {
  // If minimize-to-tray is active, the window is just hidden, not closed.
  // Only quit on macOS if the user explicitly quit (Cmd+Q).
  const trayActive = trayManager && trayManager.minimizeToTray;

  if (!trayActive && process.platform !== "darwin") {
    // Trigger the will-quit path which handles async cleanup properly
    app.quit();
  }
  // Otherwise: no-op. App stays running via system tray.
});

// ── Quit lifecycle ─────────────────────────────────────────────────────────
// Electron's before-quit does NOT await async handlers.
// We use will-quit + event.preventDefault() to perform async cleanup, then re-quit.

/** Only while the GAIA service runs: without it, no answer is running. */
function workCanBeLost() {
  return Boolean(trayManager && backendProcess);
}

function busyTerminals() {
  return terminalManager ? terminalManager.busyCount() : 0;
}

/** The backend's running work, plus terminal tabs with a command still running. */
async function workInProgress() {
  const work = workCanBeLost() ? await fetchWorkInProgress(backendPort) : { answers: [], indexing: [] };
  return { ...work, terminals: busyTerminals() };
}

/** Ask about losing work in front of the window, even when it was hidden or minimized. */
function askAboutRunningWork(action) {
  return confirmQuit({
    action,
    getWork: workInProgress,
    showMessageBox: (opts) => {
      if (!mainWindow || mainWindow.isDestroyed()) return dialog.showMessageBox(opts);
      const wasMinimized = mainWindow.isMinimized();
      if (wasMinimized) mainWindow.restore();
      if (!mainWindow.isVisible()) mainWindow.show();
      // Wayland can't un-minimize a window, and a modal would stay minimized with it.
      if (process.platform === "linux" && wasMinimized && !mainWindow.isFocused()) {
        return dialog.showMessageBox(opts);
      }
      return dialog.showMessageBox(mainWindow, opts);
    },
  });
}

/** Restarting into an update: the installer starts at once, so ask first. */
async function confirmUpdateRestart() {
  if (!workCanBeLost() && busyTerminals() === 0) return true;
  if (!(await askAboutRunningWork(RESTART_FOR_UPDATE))) return false;
  await settlePage();
  return true;
}

/** Finish what the page still owes the backend, while both are up. */
async function settlePage() {
  const failed = await finishPageWork(mainWindow);
  if (failed.length > 0) dialog.showErrorBox("GAIA", failed.join("\n\n"));
}

// Every quit asks first while an answer or index job would be lost; an
// update restart (asked in confirmUpdateRestart) and an OS shutdown don't.
const quitGuard = installQuitGuard({
  app,
  updater: electronAutoUpdater,
  shouldAsk: () => !fatalQuitting && (workCanBeLost() || busyTerminals() > 0),
  confirm: () => askAboutRunningWork(QUIT),
  settle: settlePage,
  onQuitting: () => {
    isQuitting = true;
    // Mark any subsequent backend exit as intentional so we don't pop the
    // crash dialog during normal shutdown.
    isIntentionalKill = true;
    backendHealthMonitor.stop();
    backendSupervisor.stop();
  },
  onError: (err) => {
    console.error("[main] Quit check failed:", err);
    dialog.showErrorBox(
      "GAIA",
      `GAIA couldn't ask whether to stop the running work: ${err.message}\n\n` +
        "Quit again within a minute to quit anyway; any answer still being written will be lost."
    );
  },
});

// The installer is already running: a restart now would hold its files open.
electronAutoUpdater.on("before-quit-for-update", () => {
  updateQuitStarted = true;
  backendHealthMonitor.stop();
  backendSupervisor.stop();
});

quitOnTermSignal({ proc: process, app, guard: quitGuard });

installQuitCleanup({ app, cleanup });

async function cleanup() {
  shutdownStarted = true;
  backendHealthMonitor.stop();
  backendSupervisor.stop();
  const installStopped = engineInstall ? engineInstall.stop() : null;
  const updating = app.isPackaged && autoUpdater.installsOnQuit();

  // Phase F: tear down auto-updater timers and IPC handlers.
  try {
    autoUpdater.destroy();
  } catch (err) {
    console.error(
      "[main] Error tearing down auto-updater:",
      err && err.message ? err.message : err
    );
  }

  // Clean up notification timers
  if (notificationService) {
    notificationService.destroy();
    notificationService = null;
  }

  if (keepAwake) {
    keepAwake.destroy();
    keepAwake = null;
  }

  if (terminalManager) {
    terminalManager.destroy();
    terminalManager = null;
  }

  if (paneBridge) {
    await paneBridge.close().catch((err) => console.error(`[main] Closing the browser pane bridge failed: ${err.message}`));
    paneBridge = null;
  }

  // The install, the agents, the backend and the dev servers stop side by side: each
  // waits out its own grace period, and in series they could overrun the quit's time limit.
  await Promise.all([installStopped, stopAgentsForQuit(), stopBackendForQuit(), stopDevServersForQuit()]);
  if (updating) await stopDaemonForUpdate();

  // Destroy tray icon
  if (trayManager) {
    trayManager.destroy();
    trayManager = null;
  }
}

async function stopDevServersForQuit() {
  if (!devServers) return;
  try {
    await devServers.stopAll();
  } catch (err) {
    console.error(`[main] Stopping dev servers failed: ${err.message}. Any left running are stopped on the next launch.`);
  }
}

/**
 * The daemon runs from the app's own files, which the update is about to
 * replace, and macOS has no installer step that stops it first.
 */
async function stopDaemonForUpdate() {
  const gaia = backendInstaller.findGaiaBin();
  if (!gaia) return;
  console.log("Stopping the GAIA daemon before the update replaces its files...");
  try {
    await backendInstaller.stopRunningDaemon({ gaiaBin: gaia, timeoutMs: 30000 });
  } catch (err) {
    console.error(`[main] Couldn't stop the GAIA daemon before the update: ${err.message}`);
  }
}

async function stopAgentsForQuit() {
  if (!agentProcessManager) return;
  console.log("Stopping all managed agents...");
  try {
    await agentProcessManager.stopAll();
  } catch (err) {
    console.error("Error stopping agents:", err.message);
  }
  agentProcessManager = null;
}

async function stopBackendForQuit() {
  // A quit during startup: wait for the spawn so it can be stopped below.
  if (backendStarting) {
    try {
      const started = await backendStarting;
      if (started && !backendProcess && !backendCleanupPending && started.exitCode === null && started.signalCode === null) {
        backendProcess = started;
      }
    } catch (err) {
      console.error("[main] Backend start failed during quit:", err.message);
    }
  }

  // Stop the Python backend and everything it started via the port-manager
  // (SIGTERM → wait 3 s → SIGKILL).
  // F5: previously we did this inline; extracted so main.cjs stays lean and
  // to prevent orphan leaks across runs (issue #782).
  const processToStop = backendCleanupPending || backendProcess;
  if (processToStop) {
    console.log("Stopping backend process...");
    const proc = processToStop;
    backendProcess = null;

    try {
      // Pass the ChildProcess handle so the process-tree tracker can safely
      // retry descendants if the launcher exits during termination.
      await stopBackendTree(proc);
    } catch (err) {
      console.error("Error stopping backend:", err.message);
    }

    // If the child object still reports alive (race), give its exit
    // listener a brief moment to fire before we continue teardown.
    if (proc.exitCode === null) {
      await new Promise((resolve) => {
        const timer = setTimeout(resolve, 500);
        proc.once("exit", () => {
          clearTimeout(timer);
          resolve();
        });
      });
    }
  }
}
