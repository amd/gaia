// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

"use strict";

/**
 * Polls the backend's health endpoint and reports when it needs a restart.
 *
 * A refused, reset or failing check means nothing healthy is there, so
 * `failureThreshold` of them in a row is enough. A check that timed out
 * (`error.timedOut`) came from a process that is alive but slow, and a restart
 * would lose its work: that takes `hungThreshold` in a row, or
 * `hungThresholdBusy` when an answer was running at any point in the streak.
 * Checks are counted, not clock time, so a PC waking from sleep isn't a hang.
 */

const DEFAULTS = Object.freeze({
  intervalMs: 5000,
  failureThreshold: 3,
  // With main.cjs's 30 s checks: 5 minutes, and 15 while an answer runs.
  hungThreshold: 10,
  hungThresholdBusy: 30,
});

function createBackendHealthMonitor({
  check,
  onUnhealthy,
  onSlow = () => {},
  isBusy = () => false,
  intervalMs = DEFAULTS.intervalMs,
  failureThreshold = DEFAULTS.failureThreshold,
  hungThreshold = DEFAULTS.hungThreshold,
  hungThresholdBusy = DEFAULTS.hungThresholdBusy,
  setIntervalFn = setInterval,
  clearIntervalFn = clearInterval,
}) {
  if (typeof check !== "function") {
    throw new Error("backend health monitor: check must be a function");
  }
  if (typeof onUnhealthy !== "function") {
    throw new Error("backend health monitor: onUnhealthy must be a function");
  }
  if (!Number.isInteger(intervalMs) || intervalMs < 1) {
    throw new Error(`backend health monitor: intervalMs must be a positive integer, got ${intervalMs}`);
  }
  for (const [name, value] of Object.entries({ failureThreshold, hungThreshold, hungThresholdBusy })) {
    if (!Number.isInteger(value) || value < 1) {
      throw new Error(`backend health monitor: ${name} must be a positive integer, got ${value}`);
    }
  }

  let timer = null;
  let generation = 0;
  let failures = 0;
  let timeouts = 0;
  let wasBusy = false;
  let checking = false;
  let activeController = null;

  function resetCounts() {
    failures = 0;
    timeouts = 0;
    wasBusy = false;
  }

  /** Count one missed check; true once the backend needs a restart. */
  function missed(error) {
    if (!error || !error.timedOut) {
      failures += 1;
      return failures >= failureThreshold;
    }
    timeouts += 1;
    wasBusy = wasBusy || isBusy();
    if (timeouts === 1) onSlow(error);
    return timeouts >= (wasBusy ? hungThresholdBusy : hungThreshold);
  }

  async function poll(run) {
    if (checking || timer === null || run !== generation) return;
    checking = true;
    const controller = new AbortController();
    activeController = controller;
    try {
      await check(controller.signal);
      if (run === generation) resetCounts();
    } catch (error) {
      if (run !== generation) return;
      if (missed(error)) {
        const consecutiveFailures = failures + timeouts;
        stop();
        onUnhealthy(error, consecutiveFailures);
      }
    } finally {
      if (activeController === controller) activeController = null;
      checking = false;
    }
  }

  function start() {
    if (timer !== null) return;
    const run = ++generation;
    resetCounts();
    timer = setIntervalFn(() => {
      void poll(run);
    }, intervalMs);
    if (timer && typeof timer.unref === "function") timer.unref();
  }

  function stop() {
    generation += 1;
    if (activeController) {
      activeController.abort();
      activeController = null;
    }
    if (timer !== null) {
      clearIntervalFn(timer);
      timer = null;
    }
    resetCounts();
  }

  return { start, stop };
}

module.exports = { createBackendHealthMonitor, DEFAULTS };
