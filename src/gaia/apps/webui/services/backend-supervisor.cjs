// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Restarts GAIA's backend when it exits or stops answering: after a growing wait,
 * at most `maxRestarts` times in `windowMs` (or in one outage, however long),
 * then it stops and waits for the user's Restart GAIA (restartNow), which also
 * restarts a backend still reported running but hung. No Electron imports, so
 * it unit-tests.
 *
 * State, as sent to the renderer:
 *   status        "running" | "restarting" | "stopped"
 *   port          the backend's port once running
 *   since         when this outage began (ms epoch), for the banner's timer
 *   attempt       which try this outage is on
 *   nextAttemptAt when the next try starts, or null while one is starting
 *   lastExit      { code, signal } of the last exit
 *   lastError     why the last start failed, if it did
 *   damagedFile   the damaged file that keeps it from starting (damaged-file.cjs), or null
 */

"use strict";

const DEFAULTS = Object.freeze({
  maxRestarts: 3,
  windowMs: 10 * 60_000,
  backoffMs: [1000, 5000, 15000],
});

/**
 * @param {object} deps
 * @param {() => Promise<{port: number}>} deps.start spawns the backend and resolves once it answers;
 *   it rejects with an error carrying `terminal: true` when no retry can succeed, and
 *   `damagedFile` when that is why
 * @param {(state: object) => void} deps.onState called with every new state
 * @param {(state: object) => void} [deps.onStopped] called once each time restarts run out
 */
function createBackendSupervisor({
  start,
  onState,
  onStopped = () => {},
  maxRestarts = DEFAULTS.maxRestarts,
  windowMs = DEFAULTS.windowMs,
  backoffMs = DEFAULTS.backoffMs,
  now = Date.now,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
}) {
  if (!Number.isInteger(maxRestarts) || maxRestarts < 1) {
    throw new Error(`backend supervisor: maxRestarts must be a positive integer, got ${maxRestarts}`);
  }
  if (!Array.isArray(backoffMs) || backoffMs.length === 0) {
    throw new Error("backend supervisor: backoffMs must list at least one delay");
  }

  // Automatic restarts in the window; a user's Restart GAIA isn't counted.
  let history = [];
  let timer = null;
  let starting = false;
  let stopped = false;
  let state = { status: "running", port: null, since: null, attempt: 0, nextAttemptAt: null, lastExit: null, lastError: null, damagedFile: null };

  function emit(next) {
    state = { ...state, ...next, maxRestarts };
    onState({ ...state });
  }

  function attemptStart() {
    timer = null;
    starting = true;
    emit({ nextAttemptAt: null });
    let started;
    try {
      started = Promise.resolve(start());
    } catch (err) {
      started = Promise.reject(err);
    }
    started.then(
        ({ port }) => {
          starting = false;
          if (stopped) return;
          emit({ status: "running", port, since: null, attempt: 0, lastExit: null, lastError: null });
        },
        (err) => {
          starting = false;
          if (stopped) return;
          const lastError = err && err.message ? err.message : String(err);
          // A retry can't fix it (the program is missing): stop now, with no crash dialog.
          if (err && err.terminal) {
            emit({ status: "stopped", nextAttemptAt: null, lastError, damagedFile: err.damagedFile || null });
            return;
          }
          schedule({ lastError });
        }
      );
  }

  function schedule(extra) {
    const t = now();
    // Tries age out only once the backend has answered again: slow failures
    // would otherwise outlast the window and retry forever.
    if (state.status === "running") history = history.filter((at) => t - at < windowMs);
    const outage = state.status === "running" ? { since: t, attempt: 0 } : {};
    if (history.length >= maxRestarts) {
      const wasStopped = state.status === "stopped";
      emit({ status: "stopped", nextAttemptAt: null, ...outage, ...extra });
      if (!wasStopped) onStopped({ ...state });
      return "stopped";
    }
    const delay = backoffMs[Math.min(history.length, backoffMs.length - 1)];
    history.push(t + delay);
    const attempt = (outage.attempt ?? state.attempt) + 1;
    emit({ ...outage, status: "restarting", attempt, nextAttemptAt: t + delay, ...extra });
    timer = setTimer(attemptStart, delay);
    return "restarting";
  }

  return {
    /** The backend is up on `port` (the first start, outside the supervisor). */
    running(port) {
      emit({ status: "running", port, since: null, attempt: 0, nextAttemptAt: null, lastExit: null, lastError: null });
    },

    /** No backend could be started at all (its program is missing): wait for Restart GAIA. */
    failedToStart(error) {
      if (stopped) return;
      emit({ status: "stopped", port: null, since: now(), attempt: 0, nextAttemptAt: null, lastError: error });
    },

    /** The first backend exited over a damaged file: no retry can succeed, so wait for the user. */
    damaged(damagedFile) {
      // One found during a restart is that start()'s own failure.
      if (stopped || starting) return;
      emit({ status: "stopped", port: null, since: now(), nextAttemptAt: null, lastError: damagedFile.reason, damagedFile });
    },

    /** The backend exited on its own. Returns what happens next. */
    crashed({ code = null, signal = null } = {}) {
      if (stopped) return "stopped";
      // An exit during a start is that start's failure, reported by start() itself;
      // keep its exit so the crash dialog names the latest one.
      if (starting) {
        state = { ...state, lastExit: { code, signal } };
        return state.status;
      }
      if (timer) return state.status;
      return schedule({ lastExit: { code, signal } });
    },

    /** A running backend stopped answering, though its child process may remain alive. */
    healthFailed(error) {
      if (stopped) return "stopped";
      if (starting || timer || state.status !== "running") return state.status;
      const lastError = error && error.message ? error.message : String(error);
      return schedule({ lastError });
    },

    /** The user's Restart GAIA: start now, with a fresh budget. Also restarts
     * a backend still reported "running": that is a hung backend the startup
     * screen offers Restart for, and start() stops the old process first. */
    restartNow() {
      if (stopped || starting) return;
      if (timer) {
        clearTimer(timer);
        timer = null;
      }
      history = [];
      // A restart from running starts a new outage: stamp it so the banner's
      // timer counts from here, as the crash path does. From stopped, the
      // outage began when the backend gave up, so keep that time.
      emit({ status: "restarting", attempt: 1, damagedFile: null, ...(state.status === "running" ? { since: now() } : {}) });
      attemptStart();
    },

    /** GAIA is quitting: no more restarts. */
    stop() {
      stopped = true;
      if (timer) clearTimer(timer);
      timer = null;
    },

    getState() {
      return { ...state, maxRestarts };
    },
  };
}

module.exports = { createBackendSupervisor, DEFAULTS };
