// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Accounts in the desktop app (#10108): the window moves between accounts'
// backends, carries the app's token only to them, and the tray lists accounts.

const {
  createAccountShell,
  checkAccountsInfo,
} = require("../../src/gaia/apps/webui/services/account-shell.cjs");
const { isBackendUrl } = require("../../src/gaia/apps/webui/services/ui-token.cjs");
const { buildMenuTemplate } = require("../../src/gaia/apps/webui/services/tray-state.cjs");

const INFO = {
  current: { id: "admin00001", name: "Alex", color: "#1c7ed6", isAdmin: true },
  accounts: [
    { id: "admin00001", name: "Alex", color: "#1c7ed6", busy: false, badge: 0 },
    { id: "guest00001", name: "Sam", color: "#2b8a3e", busy: true, badge: 2 },
  ],
};

function shell(primary = 5000) {
  const loads = [];
  const lists = [];
  const s = createAccountShell({
    primaryPort: () => primary,
    loadIndex: async (port, accountId) => loads.push([port, accountId]),
    onAccounts: (info) => lists.push(info),
  });
  return { s, loads, lists };
}

describe("account shell", () => {
  test("starts on the app's own backend", () => {
    const { s } = shell();
    expect(s.windowPort()).toBe(5000);
    expect(s.onOtherBackend()).toBe(false);
    expect(s.ports()).toEqual([]);
  });

  test("moves the window to another account's backend and lets it carry the token there", async () => {
    const { s, loads } = shell();
    await s.switchTo({ port: 6000, accountId: "guest00001" });
    expect(loads).toEqual([[6000, "guest00001"]]);
    expect(s.windowPort()).toBe(6000);
    expect(s.onOtherBackend()).toBe(true);
    expect(isBackendUrl("http://127.0.0.1:6000/api/x", [5000, ...s.ports()])).toBe(true);
    expect(isBackendUrl("http://127.0.0.1:6001/api/x", [5000, ...s.ports()])).toBe(false);
  });

  test("back to the app's own backend is not another backend", async () => {
    const { s } = shell();
    await s.switchTo({ port: 6000, accountId: "guest00001" });
    await s.switchTo({ port: 5000, accountId: "admin00001" });
    expect(s.onOtherBackend()).toBe(false);
  });

  test.each([
    [{ port: 0, accountId: "guest00001" }],
    [{ port: 70000, accountId: "guest00001" }],
    [{ port: 6000, accountId: "../etc" }],
    [null],
  ])("refuses a bad target %j", async (target) => {
    const { s, loads } = shell();
    await expect(s.switchTo(target)).rejects.toThrow();
    expect(loads).toEqual([]);
  });

  test("keeps the accounts for the tray, marking the open one", () => {
    const { s, lists } = shell();
    s.setCurrent(INFO);
    expect(s.current()).toEqual(INFO.current);
    expect(lists[0].accounts.map((a) => a.current)).toEqual([true, false]);
  });

  test("refuses accounts info it can't trust", () => {
    expect(() => checkAccountsInfo({ current: { id: "x", name: "A", color: "#000000" }, accounts: [] })).toThrow();
    expect(() => checkAccountsInfo({ ...INFO, accounts: [{ ...INFO.accounts[0], color: "red" }] })).toThrow();
  });
});

describe("tray menu", () => {
  const actions = {
    openChat: jest.fn(),
    newChat: jest.fn(),
    showWindow: jest.fn(),
    freeMemory: jest.fn(),
    openSettings: jest.fn(),
    openAccount: jest.fn(),
    quit: jest.fn(),
  };
  const view = (accounts) => ({
    statusLine: "Ready",
    needsYou: [],
    recent: [],
    canFreeMemory: false,
    freeMemoryHint: "nothing loaded",
    accounts,
  });

  test("lists the accounts with a check on the open one", () => {
    const { accounts } = checkAccountsInfo(INFO);
    const items = buildMenuTemplate(view(accounts), actions);
    const alex = items.find((i) => i.label === "Alex");
    const sam = items.find((i) => typeof i.label === "string" && i.label.startsWith("Sam"));
    expect(alex.checked).toBe(true);
    expect(sam.checked).toBe(false);
    expect(sam.label).toBe("Sam — answering, needs you");
    sam.click();
    expect(actions.openAccount).toHaveBeenCalledWith("guest00001");
  });

  test("shows no account list with one account", () => {
    const items = buildMenuTemplate(view([{ ...INFO.accounts[0], current: true }]), actions);
    expect(items.some((i) => i.label === "Accounts")).toBe(false);
  });
});
