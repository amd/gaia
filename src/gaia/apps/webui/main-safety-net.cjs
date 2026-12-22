// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * main-safety-net.cjs — Hardened Electron main-process error handling.
 *
 * Extracted from main.cjs so tests can require this module without triggering
 * main.cjs side effects. All Electron objects are dependency-injected.
 *
 * Fixes for issue #934 (ERR_STREAM_WRITE_AFTER_END after fresh install):
 *   - process.on('uncaughtException') catches stream 'error' events that
 *     propagate because the write stream has no listener.
 *   - process.on('unhandledRejection') catches rejected app.whenReady() chain.
 *   - installLogTee() attaches stream.on('error') so stream errors are handled
 *     before they can become uncaughtException (root-cause fix).
 *
 * A fatal error quits through app.quit(), not process.exit(): only the quit
 * path (will-quit in main.cjs) stops the backend and the agents, so exiting
 * directly left them running after the window was gone (#3498). A timer
 * still forces the exit if that cleanup hangs.
 */

"use strict";

const fs = require("fs");
const path = require("path");
const os = require("os");

// ── Counter helpers ───────────────────────────────────────────────────────────
// ~/.gaia/electron-startup-failures.json counts crashes since the last time a
// window was focused. At SAFE_MODE_THRESHOLD the next launch enters safe mode.
// The count carries the app version that wrote it: a count from another
// version, or from one too old to record it, is that version's crash loop,
// not this one's, so it reads as 0.

/** Crashes in a row, with no focused window between them, that make the next launch start in safe mode. */
const SAFE_MODE_THRESHOLD = 3;

function warn(msg) {
  try { process.stderr.write(`[safety-net] ${msg}\n`); } catch { }
}

function counterPath(homedir) {
  return path.join(homedir(), ".gaia", "electron-startup-failures.json");
}

function readCount(homedir, version) {
  const p = counterPath(homedir);
  let raw;
  try {
    raw = fs.readFileSync(p, "utf8");
  } catch (err) {
    if (err && err.code === "ENOENT") return 0;
    warn(`cannot read ${p}, treating the crash count as 0: ${err.message}`);
    return 0;
  }
  let count;
  let written;
  try {
    ({ count, version: written } = JSON.parse(raw));
  } catch (err) {
    warn(`${p} is not valid JSON, treating the crash count as 0: ${err.message}`);
    return 0;
  }
  if (count === undefined) return 0;
  if (version && written !== version) return 0;
  if (!Number.isInteger(count) || count < 0) {
    warn(`${p} has an invalid count ${JSON.stringify(count)}, treating it as 0`);
    return 0;
  }
  return count;
}

function writeCount(n, homedir, version) {
  const p = counterPath(homedir);
  try {
    fs.mkdirSync(path.dirname(p), { recursive: true });
    const record = version ? { count: n, version } : { count: n };
    fs.writeFileSync(p, JSON.stringify(record), { encoding: "utf8" });
  } catch (err) {
    try { process.stderr.write(`[safety-net] writeCount failed: ${err.message}\n`); } catch { }
  }
}

// ── Log helper ────────────────────────────────────────────────────────────────

function appendLog(logPath, msg) {
  try {
    fs.mkdirSync(path.dirname(logPath), { recursive: true });
    fs.appendFileSync(logPath, msg + "\n", { encoding: "utf8" });
  } catch (err) {
    try { process.stderr.write(`[safety-net] log append failed: ${err.message}\n`); } catch { }
  }
}

// Chats live in the backend's database, written as each message is sent.
const FATAL_MESSAGE = "GAIA ran into a problem and needs to restart. Your chats are saved.";

/** How long a fatal error's quit may take before the process is ended outright (ms). */
const FATAL_EXIT_GRACE_MS = 25000;

// ── Core installer ────────────────────────────────────────────────────────────

/**
 * Install the safety-net handlers on the current process.
 *
 * @param {object} opts
 * @param {string}   opts.logPath       - Path to append FATAL lines into.
 * @param {object}   opts.dialogModule  - Electron dialog (injected for tests).
 * @param {object}   opts.appModule     - Electron app EventEmitter (injected).
 * @param {Function} [opts.homedirFn]   - Override for os.homedir (tests).
 * @param {Function} [opts.beforeQuit]  - Called before the fatal quit, e.g.
 *   so the quit guard does not ask the user to confirm it.
 * @param {number}   [opts.exitGraceMs] - Override for FATAL_EXIT_GRACE_MS.
 * @param {Function} [opts.onRendererGone] - Called with (webContents, details)
 *   when a window's page dies while GAIA runs on, e.g. to offer a reload.
 *   Without it, or if it throws synchronously, the crash is fatal; an async
 *   handler must handle its own failures.
 * @param {Function} [opts.isPanePage] - Called with a webContents whose page
 *   died; true means it is a browser-pane tab, which shows its own notice, so
 *   the crash is logged only: no dialog, no quit, no crash count.
 */
function installSafetyNet({
  logPath,
  dialogModule,
  appModule,
  homedirFn,
  beforeQuit,
  exitGraceMs = FATAL_EXIT_GRACE_MS,
  holdCrashCount = () => false,
  onRendererGone,
  isPanePage,
}) {
  const homedir = homedirFn || (() => os.homedir());
  const version = typeof appModule.getVersion === "function" ? appModule.getVersion() : undefined;

  // Per-handler re-entry guard (closure-scoped — each installSafetyNet
  // call gets its own, intentionally; see test_main_error_handling.js).
  let _inFatalHandler = false;

  // Quit through will-quit so its cleanup stops the backend and agents; the
  // timer ends the process if that cleanup never finishes.
  function quitAfterFatal() {
    const timer = setTimeout(() => {
      appendLog(
        logPath,
        `[${new Date().toISOString()}] FATAL_EXIT cleanup did not finish within ${exitGraceMs} ms; exiting`
      );
      process.exit(1);
    }, exitGraceMs);
    if (typeof beforeQuit === "function") {
      try {
        beforeQuit();
      } catch (hookErr) {
        appendLog(logPath, `[${new Date().toISOString()}] FATAL_QUIT beforeQuit failed: ${hookErr.stack || hookErr}`);
      }
    }
    try {
      appModule.quit();
    } catch (quitErr) {
      clearTimeout(timer);
      appendLog(logPath, `[${new Date().toISOString()}] FATAL_QUIT app.quit() failed, exiting now: ${quitErr.stack || quitErr}`);
      process.exit(1);
    }
  }

  function fatal(err) {
    const stack = (err && err.stack) ? err.stack : String(err);
    const ts = new Date().toISOString();

    // A second fatal while the first is still showing its dialog or quitting
    // (an EPIPE from a child that died during cleanup, say) is logged only:
    // exiting here would skip the cleanup that is already under way.
    if (_inFatalHandler) {
      appendLog(logPath, `[${ts}] FATAL (while already quitting) ${stack}`);
      return;
    }
    _inFatalHandler = true;

    // Write to log BEFORE showing dialog so the entry survives even if
    // dialog.showErrorBox itself crashes.
    appendLog(logPath, `[${ts}] FATAL ${stack}`);

    // Increment crash-loop counter.
    writeCount(readCount(homedir, version) + 1, homedir, version);

    // Pre-app.ready on Windows, showMessageBoxSync silently no-ops;
    // showErrorBox is the only dialog that works in that window.
    // Bare catch: intentional swallow — we are already in the fatal-exit
    // path with no upstream caller to surface errors to.
    try {
      if (appModule.isReady()) {
        dialogModule.showMessageBoxSync({
          type: "error",
          title: "GAIA crashed",
          message: FATAL_MESSAGE,
          detail: stack,
          buttons: ["OK"],
        });
      } else {
        dialogModule.showErrorBox("GAIA failed to start", `${FATAL_MESSAGE}\n\n${stack}`);
      }
    } catch { } // intentional: fatal path, no upstream

    quitAfterFatal();
  }

  // Wire process-level handlers.
  process.on("uncaughtException", (err) => fatal(err));
  process.on("unhandledRejection", (reason) => {
    const err = reason instanceof Error ? reason : new Error(String(reason));
    fatal(err);
  });

  // Reset counter on the first successful user interaction. Resetting at
  // loadApp() is too early — the user may crash before their first focus.
  appModule.on("browser-window-focus", () => {
    if (!holdCrashCount()) writeCount(0, homedir, version);
  });

  // Renderer and GPU-process crashes don't fire uncaughtException — route
  // them through fatal() so they get the same dialog + counter treatment,
  // unless onRendererGone can bring the window back.
  appModule.on("render-process-gone", (_event, webContents, details) => {
    const reason = details && details.reason;
    // The renderer exits cleanly when the app is signalled to stop (logout, a
    // stopped app unit); that is a shutdown, not a crash.
    if (reason === "clean-exit") {
      appendLog(logPath, `[${new Date().toISOString()}] RENDER_PROCESS_EXITED reason=${reason}`);
      return;
    }
    if (typeof isPanePage === "function") {
      let panePage = false;
      try {
        panePage = isPanePage(webContents) === true;
      } catch (err) {
        appendLog(logPath, `[${new Date().toISOString()}] RENDER_PROCESS_GONE pane check failed: ${err.stack || err}`);
      }
      if (panePage) {
        appendLog(
          logPath,
          `[${new Date().toISOString()}] PANE_PAGE_GONE reason=${reason} exitCode=${details && details.exitCode}`
        );
        return;
      }
    }
    if (typeof onRendererGone === "function") {
      // Only the page died: the backend and agents still run, so the window can come back.
      appendLog(
        logPath,
        `[${new Date().toISOString()}] RENDER_PROCESS_GONE reason=${reason} exitCode=${details && details.exitCode}`
      );
      try {
        onRendererGone(webContents, details);
        writeCount(readCount(homedir, version) + 1, homedir, version);
        return;
      } catch (err) {
        appendLog(logPath, `[${new Date().toISOString()}] RENDER_PROCESS_GONE handler failed: ${err.stack || err}`);
      }
    }
    fatal(new Error(`render-process-gone: reason=${reason}`));
  });

  appModule.on("child-process-gone", (_event, details) => {
    const reason = details && details.reason;
    const type = details && details.type;
    // Ignore expected terminations during shutdown so the crash dialog
    // doesn't flash on a clean quit.
    if (reason === "clean-exit" || reason === "killed") return;
    // A GPU-process crash is recoverable — Chromium relaunches the GPU process
    // and falls back to software rendering. It fires routinely in GPU-less
    // environments (Windows Sandbox, VMs, RDP), so log it and keep running
    // instead of killing an otherwise-healthy app.
    if (type === "GPU") {
      appendLog(
        logPath,
        `[${new Date().toISOString()}] GPU_PROCESS_GONE reason=${reason}`
      );
      return;
    }
    fatal(new Error(`child-process-gone: type=${type} reason=${reason}`));
  });

  return { fatal };
}

// ── Safe mode ─────────────────────────────────────────────────────────────────

const SAFE_MODE_BUTTONS = ["Try again", "Open log folder", "Quit"];
const SAFE_MODE_RESET = 0;
const SAFE_MODE_OPEN_LOGS = 1;
const SAFE_MODE_QUIT = 2;

/**
 * Ask a user whose last launches crashed what to do, before any other start-up
 * work runs. Must be called after app ready: before it, showMessageBoxSync
 * does nothing on Windows.
 *
 * Try again deletes the crash counter and relaunches; Open log folder opens
 * ~/.gaia and asks again; Quit exits. If the dialog itself fails, GAIA exits
 * with code 1 rather than retry the start-up that kept crashing.
 *
 * @param {object} opts
 * @param {number}   opts.count         - The crash count read at launch.
 * @param {object}   opts.dialogModule  - Electron dialog (injected for tests).
 * @param {object}   opts.appModule     - Electron app (injected for tests).
 * @param {object}   opts.shellModule   - Electron shell (injected for tests).
 * @param {Function} [opts.homedirFn]   - Override for os.homedir (tests).
 * @returns {Promise<"reset"|"quit"|"error">}
 */
async function runSafeModePrompt({ count, dialogModule, appModule, shellModule, homedirFn }) {
  const homedir = homedirFn || (() => os.homedir());
  const gaiaDir = path.join(homedir(), ".gaia");
  let openFailure = "";
  try {
    for (;;) {
      const choice = dialogModule.showMessageBoxSync({
        type: "warning",
        title: "GAIA keeps crashing",
        message: `GAIA has crashed ${count} times in a row.`,
        detail:
          "Try again clears the crash count and starts GAIA normally. " +
          `Open log folder shows the logs in ${gaiaDir} to attach to a bug report.` +
          openFailure,
        buttons: SAFE_MODE_BUTTONS,
        defaultId: SAFE_MODE_RESET,
        cancelId: SAFE_MODE_QUIT,
        noLink: true,
      });
      if (choice === SAFE_MODE_RESET) {
        fs.rmSync(counterPath(homedir), { force: true });
        appModule.relaunch();
        appModule.exit(0);
        return "reset";
      }
      if (choice === SAFE_MODE_OPEN_LOGS) {
        const err = await shellModule.openPath(gaiaDir);
        openFailure = err ? `\n\nCould not open ${gaiaDir}: ${err}` : "";
        continue;
      }
      appModule.exit(0);
      return "quit";
    }
  } catch (err) {
    const detail = (err && err.stack) || String(err);
    warn(`safe mode failed: ${detail}`);
    try { dialogModule.showErrorBox("GAIA could not recover", detail); } catch { } // intentional: exiting next
    appModule.exit(1);
    return "error";
  }
}

// ── Writable ~/.gaia ──────────────────────────────────────────────────────────

/**
 * Why ~/.gaia can't be written, or null when it can. Writes a real file:
 * on Windows fs.accessSync ignores ACL denies.
 *
 * @param {Function} [homedirFn] - Override for os.homedir (tests).
 * @returns {Error|null}
 */
function gaiaDirWriteError(homedirFn) {
  const homedir = homedirFn || (() => os.homedir());
  const gaiaDir = path.join(homedir(), ".gaia");
  const probe = path.join(gaiaDir, `.write-test-${process.pid}`);
  try {
    fs.mkdirSync(gaiaDir, { recursive: true });
    fs.writeFileSync(probe, "");
    fs.unlinkSync(probe);
    return null;
  } catch (err) {
    return err;
  }
}

// U+2068/U+2069 keep a path or OS error left-to-right inside Arabic text.
const isolate = (text) => `⁨${text}⁩`;

const GAIA_DIR_TEXT = {
  en: {
    title: "GAIA can't start",
    message: (dir) => `GAIA can't write to its folder ${dir}.`,
    detail: (reason) =>
      "GAIA keeps its settings, logs and engine there. Give your account permission " +
      "to change that folder and what is in it, then start GAIA again.\n\n" +
      `Error: ${reason}`,
    quit: "Quit",
  },
  de: {
    title: "GAIA kann nicht starten",
    message: (dir) => `GAIA kann nicht in seinen Ordner ${dir} schreiben.`,
    detail: (reason) =>
      "Dort speichert GAIA seine Einstellungen, Protokolle und die Engine. Gib deinem " +
      "Konto die Berechtigung, diesen Ordner und seinen Inhalt zu ändern, und starte " +
      "GAIA dann erneut.\n\n" +
      `Fehler: ${reason}`,
    quit: "Beenden",
  },
  es: {
    title: "GAIA no puede iniciarse",
    message: (dir) => `GAIA no puede escribir en su carpeta ${dir}.`,
    detail: (reason) =>
      "Ahí GAIA guarda su configuración, sus registros y su motor. Dale a tu cuenta " +
      "permiso para modificar esa carpeta y su contenido, y luego vuelve a iniciar GAIA.\n\n" +
      `Error: ${reason}`,
    quit: "Salir",
  },
  pt: {
    title: "O GAIA não pode iniciar",
    message: (dir) => `O GAIA não consegue gravar na pasta ${dir}.`,
    detail: (reason) =>
      "É lá que o GAIA guarda as configurações, os logs e o mecanismo. Dê à sua conta " +
      "permissão para alterar essa pasta e o que há nela e inicie o GAIA de novo.\n\n" +
      `Erro: ${reason}`,
    quit: "Sair",
  },
  ar: {
    title: "تعذّر تشغيل GAIA",
    message: (dir) => `لا يستطيع GAIA الكتابة في مجلده ${isolate(dir)}.`,
    detail: (reason) =>
      "يحفظ GAIA في هذا المجلد إعداداته وسجلاته ومحرّكه. امنح حسابك صلاحية تعديل " +
      "هذا المجلد وما فيه، ثم شغّل GAIA مرة أخرى.\n\n" +
      `الخطأ: ${isolate(reason)}`,
    quit: "إنهاء",
  },
};

/** The folder-dialog strings for an OS locale such as "de-DE"; English for any language without them. */
function gaiaDirNoticeText(locale) {
  const lang = String(locale || "").toLowerCase().split(/[-_]/)[0];
  return GAIA_DIR_TEXT[lang] || GAIA_DIR_TEXT.en;
}

/**
 * Tell the user GAIA can't write to ~/.gaia and quit. Must be called after
 * app ready, like runSafeModePrompt.
 *
 * @param {object} opts
 * @param {Error}    opts.error         - What gaiaDirWriteError returned.
 * @param {object}   opts.dialogModule  - Electron dialog (injected for tests).
 * @param {object}   opts.appModule     - Electron app (injected for tests).
 * @param {string}   [opts.locale]      - The OS locale, as `app.getLocale()` gives it.
 * @param {Function} [opts.homedirFn]   - Override for os.homedir (tests).
 */
function showGaiaDirNotWritable({ error, dialogModule, appModule, locale, homedirFn }) {
  const homedir = homedirFn || (() => os.homedir());
  const gaiaDir = path.join(homedir(), ".gaia");
  const reason = (error && error.message) || String(error);
  warn(`cannot write to ${gaiaDir}: ${reason}`);
  const text = gaiaDirNoticeText(locale);
  try {
    dialogModule.showMessageBoxSync({
      type: "error",
      title: text.title,
      message: text.message(gaiaDir),
      detail: text.detail(reason),
      buttons: [text.quit],
      defaultId: 0,
      cancelId: 0,
      noLink: true,
    });
  } catch (err) {
    warn(`could not show the folder dialog: ${(err && err.stack) || err}`);
  }
  appModule.exit(1);
}

// ── Log-tee helper ────────────────────────────────────────────────────────────

/**
 * Attach an 'error' listener to a write stream so that asynchronous stream
 * errors (e.g. ERR_STREAM_WRITE_AFTER_END) are absorbed before they can
 * become uncaughtException.  This is the direct root-cause fix for #934.
 *
 * @param {object} opts
 * @param {EventEmitter} opts.stream   - The writable stream to guard.
 * @param {string}       opts.logPath  - Path for fallback error logging.
 * @note The internal WeakSet guard is module-scoped, so idempotency is
 *       process-global. A second call on the same stream is a no-op regardless
 *       of which caller site invokes it.
 */
const _teedStreams = new WeakSet();
function installLogTee({ stream, logPath }) {
  if (_teedStreams.has(stream)) return;
  _teedStreams.add(stream);
  stream.on("error", (err) => {
    const detail = (err && err.message) || (err && err.stack) || String(err);
    appendLog(logPath, `[${new Date().toISOString()}] STREAM_ERROR ${detail}`);
  });
}

module.exports = {
  installSafetyNet,
  installLogTee,
  FATAL_EXIT_GRACE_MS,
  FATAL_MESSAGE,
  gaiaDirNoticeText,
  gaiaDirWriteError,
  readCount,
  showGaiaDirNotWritable,
  runSafeModePrompt,
  SAFE_MODE_THRESHOLD,
};
