// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Ask before quitting while an answer is being written or a document is
 * being indexed: quitting stops both, and the answer is lost.
 *
 * The backend is asked at quit time (`GET /api/system/work-in-progress`),
 * so nothing polls while GAIA is idle.
 */

const { authHeaders, defaultReader } = require("./ui-token.cjs");

const CHECK_TIMEOUT_MS = 3000;
// After the quit question fails, how long a second quit goes through without it.
const QUIT_ANYWAY_MS = 60_000;

/** Read JSON from the GAIA service; throws an error that says what failed. */
async function backendJson(
  port,
  route,
  { method = "GET", body, timeoutMs = CHECK_TIMEOUT_MS, fetchImpl = fetch, tokenReader = defaultReader } = {}
) {
  const url = `http://127.0.0.1:${port}${route}`;
  // The service refuses a request without its token, and a state-changing one without X-Gaia-UI (ui/security.py).
  const headers = { "X-Gaia-UI": "1", ...authHeaders(tokenReader) };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let resp;
  try {
    resp = await fetchImpl(url, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch (err) {
    throw new Error(`the GAIA service at ${url} did not answer (${err.message})`, { cause: err });
  }
  let reply = null;
  try {
    reply = await resp.json();
  } catch (err) {
    throw new Error(`the GAIA service sent an unreadable reply from ${route} (HTTP ${resp.status}): ${err.message}`);
  }
  if (!resp.ok) {
    // A rotated token file is re-read on the next call.
    if (resp.status === 401) tokenReader.clear();
    const detail = reply && typeof reply.detail === "string" ? reply.detail : `HTTP ${resp.status}`;
    const error = new Error(detail);
    error.status = resp.status;
    throw error;
  }
  return reply;
}

function fetchWorkInProgress(port, opts) {
  return backendJson(port, "/api/system/work-in-progress", opts);
}

function quoteList(names) {
  const quoted = names.map((n) => `'${n}'`);
  if (quoted.length <= 2) return quoted.join(" and ");
  return `${quoted.slice(0, 2).join(", ")} and ${quoted.length - 2} more`;
}

/** What is about to happen, in the dialog's words. */
const QUIT = Object.freeze({ title: "Quit GAIA?", verb: "Quitting", confirm: "Quit anyway" });
const RESTART_FOR_UPDATE = Object.freeze({
  title: "Restart to update?",
  verb: "Restarting",
  confirm: "Restart anyway",
});

/**
 * The warning for this work, or null when nothing would be lost.
 *
 * @param {{answers: Array<{title: string|null}>, indexing: Array<{filename: string|null}>, setup?: boolean, terminals?: number}} work
 * @param {string} [verb] "Quitting" or "Restarting".
 */
function describeWork(work, verb = QUIT.verb) {
  const answers = work.answers.map((a) => a.title || "a chat");
  const files = work.indexing.map((d) => d.filename || "a document");
  // Terminal tabs with a command still running (services/terminal-manager.cjs).
  const terminals = work.terminals || 0;
  if (answers.length === 0 && files.length === 0 && !work.setup && terminals === 0) return null;

  const lines = [];
  if (work.setup) {
    lines.push(`${verb} pauses setup. What has downloaded is kept, and setup offers to resume next time.`);
  }
  if (answers.length === 1) {
    lines.push(`${verb} stops the answer in ${quoteList(answers)}, and that answer will be lost.`);
  } else if (answers.length > 1) {
    lines.push(`${verb} stops the answers in ${quoteList(answers)}, and those answers will be lost.`);
  }
  if (files.length > 0) {
    lines.push(`Indexing ${quoteList(files)} stops too; add ${files.length === 1 ? "it" : "them"} again later.`);
  }
  if (terminals > 0) {
    lines.push(
      terminals === 1
        ? `${verb} stops the command running in the terminal.`
        : `${verb} stops the commands running in ${terminals} terminal tabs.`
    );
  }
  let message;
  if (terminals > 0 && answers.length === 0 && files.length === 0 && !work.setup) {
    message = "A command is still running in the terminal.";
  } else if (terminals > 0) {
    message = "GAIA is still working.";
  } else if (work.setup && answers.length === 0 && files.length === 0) {
    message = "GAIA is still setting up.";
  } else if (work.setup) {
    message = "GAIA is still working.";
  } else if (files.length === 0) {
    message = answers.length === 1 ? "GAIA is still writing an answer." : `GAIA is still writing ${answers.length} answers.`;
  } else if (answers.length === 0) {
    message = "GAIA is still indexing documents.";
  } else {
    message = "GAIA is still working.";
  }
  return { message, detail: lines.join("\n\n") };
}

/**
 * Whether the quit (or update restart) should go ahead. Asks only when work
 * would be lost, or when the check itself failed and the answer is unknown.
 *
 * @param {{getWork: () => Promise<object>, showMessageBox: (opts: object) => Promise<{response: number}>,
 *   action?: typeof QUIT}} deps `action` is QUIT (the default) or RESTART_FOR_UPDATE.
 * @returns {Promise<boolean>}
 */
async function confirmQuit({ getWork, showMessageBox, action = QUIT }) {
  let warning;
  try {
    warning = describeWork(await getWork(), action.verb);
  } catch (err) {
    warning = {
      message: "GAIA couldn't check whether it is still working.",
      detail: `${err.message}\n\nIf an answer is being written, ${action.verb.toLowerCase()} stops it and the answer will be lost.`,
    };
  }
  if (!warning) return true;
  const { response } = await showMessageBox({
    type: "warning",
    title: action.title,
    message: warning.message,
    detail: warning.detail,
    buttons: ["Keep running", action.confirm],
    defaultId: 0,
    cancelId: 0,
    noLink: true,
  });
  return response === 1;
}

/**
 * Hold every quit until `confirm` agrees, then quit for real.
 *
 * Electron's before-quit does not wait for async handlers, so the first quit
 * is cancelled while the check runs and re-issued once it passes. Quits that
 * must not ask (an update restart, an OS sign-out or shutdown) call `allow()`.
 *
 * @param {{app: Electron.App, updater: NodeJS.EventEmitter,
 *   shouldAsk: () => boolean, confirm: () => Promise<boolean>,
 *   settle: () => Promise<void>, onQuitting: () => void, onError: (err: Error) => void, now?: () => number}} deps
 *   `settle` runs once the quit is agreed, while the window and the backend are still up.
 *   `onError` should tell the user that quitting again within QUIT_ANYWAY_MS
 *   quits without asking.
 * @returns {{readonly confirmed: boolean, allow(): void}}
 */
function installQuitGuard({ app, updater, shouldAsk, confirm, settle, onQuitting, onError, now = Date.now }) {
  let confirmed = false;
  let inFlight = false;
  // If the question itself can't be shown, a quit soon after goes through, so
  // a broken dialog can never trap the user in GAIA; a later quit asks again.
  let quitAnywayUntil = 0;
  // The restart was already confirmed in the update dialog.
  updater.on("before-quit-for-update", () => {
    confirmed = true;
  });
  app.on("before-quit", (event) => {
    if (!confirmed && now() >= quitAnywayUntil && shouldAsk()) {
      event.preventDefault();
      if (inFlight) return;
      inFlight = true;
      confirm()
        .then(async (go) => {
          if (!go) {
            inFlight = false;
            console.log("[quit-guard] Quit cancelled: work still running");
            return;
          }
          await settle();
          inFlight = false;
          confirmed = true;
          app.quit();
        })
        .catch((err) => {
          inFlight = false;
          quitAnywayUntil = now() + QUIT_ANYWAY_MS;
          onError(err);
        });
      return;
    }
    confirmed = true;
    onQuitting();
  });
  return {
    get confirmed() {
      return confirmed;
    },
    allow() {
      confirmed = true;
    },
  };
}

/**
 * What closing the window does: hide it to the tray, or minimize it where
 * there is no tray (telling the user once either way), or, when closing quits,
 * run the quit guard first and keep the window open until it agrees. A close
 * while GAIA sits minimized is a dock Quit, so it quits. An OS sign-out
 * (Windows' session-end) never waits on the guard.
 *
 * @param {Electron.BrowserWindow} win
 * @param {{app: Electron.App, guard: ReturnType<typeof installQuitGuard>,
 *   getTray: () => (object|null), isQuitting: () => boolean, platform: string,
 *   reportNoticeError: (err: Error) => void}} deps
 */
function attachWindowGuards(win, { app, guard, getTray, isQuitting, platform, reportNoticeError }) {
  let minimizedByClose = false;
  // On Wayland a restore from the dock may arrive only as focus, so that counts too.
  for (const back of ["restore", "focus", "show"]) {
    win.on(back, () => {
      minimizedByClose = false;
    });
  }
  win.on("close", (event) => {
    if (isQuitting()) return;
    const tray = getTray();
    const action = tray ? tray.closeAction : "quit";
    // Focus wins over isMinimized(), which Wayland can leave stale after a dock restore.
    const dockQuit =
      action === "minimize" && !win.isFocused() && (minimizedByClose || win.isMinimized());
    if (action === "hide" || (action === "minimize" && !dockQuit)) {
      event.preventDefault();
      if (action === "hide") {
        win.hide();
        console.log("[main] Window hidden to tray");
      } else {
        win.minimize();
        minimizedByClose = true;
        console.log("[main] Window minimized; no tray to hide it in");
      }
      if (tray.closeNoticeDue) {
        Promise.resolve()
          .then(() => tray.showCloseNotice())
          .then((quit) => {
            if (quit) app.quit();
          })
          .catch(reportNoticeError);
      }
      return;
    }
    // macOS keeps the app running without a window, so only there does close just close.
    if (platform !== "darwin" && !guard.confirmed) {
      event.preventDefault();
      app.quit();
    }
  });
  // Windows asks (query-session-end) before it ends the session (session-end).
  win.on("query-session-end", () => guard.allow());
  win.on("session-end", () => guard.allow());
}

/**
 * SIGTERM (logout, shutdown, `kill`) quits without the question: nobody is
 * there to answer it, so the dialog would hold the app until it is SIGKILLed.
 * Electron's own SIGTERM handling quits through the guard, which asks.
 *
 * @param {{proc: NodeJS.Process, app: Electron.App,
 *   guard: ReturnType<typeof installQuitGuard>, logger?: {log: Function}}} deps
 * @returns {Promise<void>} Settles once the handler is back on top of Electron's.
 */
function quitOnTermSignal({ proc, app, guard, logger = console }) {
  proc.on("SIGTERM", () => {
    logger.log("[main] SIGTERM: quitting without asking about running work");
    guard.allow();
    app.quit();
  });
  // Electron installs its own SIGTERM handler after the main script runs, and
  // it replaces Node's, so the listener above never fires. Re-adding every
  // listener once ready makes Node install its handler again, over Electron's.
  return app.whenReady().then(() => {
    const listeners = proc.listeners("SIGTERM");
    proc.removeAllListeners("SIGTERM");
    for (const listener of listeners) proc.on("SIGTERM", listener);
  });
}

module.exports = {
  QUIT_ANYWAY_MS,
  attachWindowGuards,
  quitOnTermSignal,
  backendJson,
  fetchWorkInProgress,
  describeWork,
  confirmQuit,
  installQuitGuard,
  QUIT,
  RESTART_FOR_UPDATE,
  CHECK_TIMEOUT_MS,
};
