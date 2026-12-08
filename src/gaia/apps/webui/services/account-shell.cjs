// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Accounts in the desktop app (#10108): which account the window shows, the
 * other accounts' backends it may talk to, and the tray's account list.
 *
 * Each account has its own backend (src/gaia/accounts/backends.py). The app
 * spawns the first; the backends start each other when the window switches.
 * This module only moves the window between them and lets its requests carry
 * the app's token to each one. Nothing here reads an account's data.
 */

"use strict";

const ACCOUNT_ID_RE = /^[a-z0-9]{6,32}$/;
const COLOR_RE = /^#[0-9a-fA-F]{6}$/;
const MAX_ACCOUNTS = 64;

function isPort(value) {
  return Number.isInteger(value) && value > 0 && value <= 65535;
}

/** The accounts info the renderer sends, checked; throws on anything else. */
function checkAccountsInfo(info) {
  if (!info || typeof info !== "object") throw new Error("accounts info must be an object");
  const { current, accounts } = info;
  const checkOne = (a) => {
    if (!a || !ACCOUNT_ID_RE.test(String(a.id))) throw new Error(`bad account id ${JSON.stringify(a && a.id)}`);
    if (typeof a.name !== "string" || !a.name.trim() || a.name.length > 80) throw new Error("bad account name");
    if (!COLOR_RE.test(String(a.color))) throw new Error("bad account colour");
  };
  checkOne(current);
  if (!Array.isArray(accounts) || accounts.length > MAX_ACCOUNTS) throw new Error("accounts must be a short list");
  accounts.forEach(checkOne);
  return {
    current: { id: current.id, name: current.name, color: current.color, isAdmin: !!current.isAdmin },
    accounts: accounts.map((a) => ({
      id: a.id,
      name: a.name,
      color: a.color,
      busy: !!a.busy,
      badge: Number.isInteger(a.badge) && a.badge > 0 ? a.badge : 0,
      current: a.id === current.id,
    })),
  };
}

/**
 * @param {object} deps
 * @param {(port: number, accountId: string) => Promise<void>} deps.loadIndex  load the window for that backend
 * @param {() => number|null} deps.primaryPort  the backend this app spawned
 * @param {(info: object) => void} [deps.onAccounts]  the tray's list changed
 */
function createAccountShell({ loadIndex, primaryPort, onAccounts = () => {} }) {
  const ports = new Set();
  let windowPort = null;
  let info = null;

  return {
    /** Ports of other accounts' backends the window was moved to. */
    ports: () => [...ports],

    /** The port the window talks to now; the app's own backend until a switch. */
    windowPort: () => windowPort || primaryPort(),

    /** True while the window shows another account than the app's own backend. */
    onOtherBackend: () => windowPort !== null && windowPort !== primaryPort(),

    current: () => (info ? info.current : null),

    async switchTo(target) {
      if (!target || !isPort(target.port)) throw new Error(`bad backend port ${JSON.stringify(target && target.port)}`);
      if (!ACCOUNT_ID_RE.test(String(target.accountId))) throw new Error("bad account id");
      if (target.port !== primaryPort()) ports.add(target.port);
      windowPort = target.port;
      await loadIndex(target.port, target.accountId);
    },

    setCurrent(raw) {
      info = checkAccountsInfo(raw);
      onAccounts(info);
      return info;
    },

    /** Forget the window's account after the app's own backend restarted under it. */
    backToPrimary() {
      windowPort = null;
    },
  };
}

/** Register the renderer's IPC for *shell*. */
function registerAccountIpc(ipcMain, shell) {
  ipcMain.handle("accounts:switch", (_event, target) => shell.switchTo(target));
  ipcMain.handle("accounts:set-current", (_event, raw) => {
    shell.setCurrent(raw);
  });
}

module.exports = { createAccountShell, registerAccountIpc, checkAccountsInfo, ACCOUNT_ID_RE };
