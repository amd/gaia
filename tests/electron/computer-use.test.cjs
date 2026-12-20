// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Turning computer use on from the desktop app (services/computer-use.cjs). */

"use strict";

const fs = require("fs");
const path = require("path");

const { BrowserWindow, dialog, ipcMain } = require("electron"); // mocked via moduleNameMapper

const WEBUI = path.resolve(__dirname, "..", "..", "src", "gaia", "apps", "webui");
const {
  CREDENTIAL_TARGET,
  CREDENTIAL_USER,
  LEVELS,
  RAISE_CHANNEL,
  cmdkeyPath,
  createComputerUse,
  registerIpcHandlers,
  writeLevel,
} = require(path.join(WEBUI, "services", "computer-use.cjs"));

const sender = { id: "app-page" };
const owner = { id: "main-window", webContents: sender };
const event = { sender };
const READY = { level: "off", in_chat: false, unavailable: null, busy: false };
const TURN_ON = { response: 1 };
const CANCEL = { response: 0 };

let write;
let fetchState;

function service(over = {}) {
  return createComputerUse({
    getPort: () => 4200,
    platform: "win32",
    env: {},
    fetchState,
    write,
    ...over,
  });
}

beforeEach(() => {
  BrowserWindow.fromWebContents = jest.fn(() => owner);
  dialog.showMessageBox.mockReset();
  dialog.showMessageBox.mockResolvedValue(CANCEL);
  write = jest.fn(() => Promise.resolve());
  fetchState = jest.fn(() => Promise.resolve(READY));
});

afterEach(() => {
  ipcMain.removeHandler(RAISE_CHANNEL);
  delete BrowserWindow.fromWebContents;
});

describe("asking the person", () => {
  test.each(["system", "apps"])("saves %s only after Turn On in a dialog owned by the app window", async (level) => {
    dialog.showMessageBox.mockResolvedValue(TURN_ON);

    await expect(service().raise(event, level)).resolves.toBe(true);

    const [parent, options] = dialog.showMessageBox.mock.calls[0];
    expect(parent).toBe(owner);
    expect(options.message).toBe(LEVELS[level].message);
    expect(options.detail).toContain(LEVELS[level].detail);
    expect(options.detail).toMatch(/until you turn it off in Settings/);
    expect(write).toHaveBeenCalledTimes(1);
    expect(write).toHaveBeenCalledWith(level);
  });

  test("Cancel is the default and the Esc button, and saves nothing", async () => {
    await expect(service().raise(event, "apps")).resolves.toBe(false);

    const options = dialog.showMessageBox.mock.calls[0][1];
    expect(options.buttons).toEqual(["Cancel", "Turn On"]);
    expect(options.defaultId).toBe(0);
    expect(options.cancelId).toBe(0);
    expect(write).not.toHaveBeenCalled();
  });

  test("a closed dialog saves nothing", async () => {
    dialog.showMessageBox.mockResolvedValue({ response: -1 });
    await expect(service().raise(event, "system")).resolves.toBe(false);
    expect(write).not.toHaveBeenCalled();
  });

  test("the level is saved after the answer, never before", async () => {
    let answer;
    dialog.showMessageBox.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    const pending = service().raise(event, "system");
    await new Promise((r) => setImmediate(r));
    expect(dialog.showMessageBox).toHaveBeenCalled();
    expect(write).not.toHaveBeenCalled();
    answer(TURN_ON);
    await pending;
    expect(write).toHaveBeenCalledWith("system");
  });

  test("a second request while the dialog is open is refused", async () => {
    let answer;
    dialog.showMessageBox.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    const one = service();
    const first = one.raise(event, "system");
    await expect(one.raise(event, "apps")).rejects.toMatchObject({ code: "already_asking" });
    answer(CANCEL);
    await first;
    expect(dialog.showMessageBox).toHaveBeenCalledTimes(1);
    expect(write).not.toHaveBeenCalled();
  });

  test("a failed save reaches the caller", async () => {
    dialog.showMessageBox.mockResolvedValue(TURN_ON);
    write.mockRejectedValue(Object.assign(new Error("Windows could not save"), { code: "save_failed" }));
    await expect(service().raise(event, "system")).rejects.toMatchObject({ code: "save_failed" });
  });
});

describe("refused before any dialog", () => {
  const refusedWith = async (promise, code) => {
    await expect(promise).rejects.toMatchObject({ code });
    expect(dialog.showMessageBox).not.toHaveBeenCalled();
    expect(write).not.toHaveBeenCalled();
  };

  test.each(["off", "everything", "", undefined, null, 2, "toString", "__proto__", ["apps"]])(
    "%p is not a level to turn on",
    (level) => refusedWith(service().raise(event, level), "invalid")
  );

  test("a page with no window", () => {
    BrowserWindow.fromWebContents = jest.fn(() => null);
    return refusedWith(service().raise(event, "system"), "not_the_app");
  });

  test("a page in the browser pane, which is not the app's own", () =>
    refusedWith(service().raise({ sender: { id: "pane-tab" } }, "system"), "not_the_app"));

  test.each(["darwin", "linux"])("%s, where GAIA has not proven computer use", (platform) =>
    refusedWith(service({ platform }).raise(event, "system"), "unsupported"));

  test.each(["off", "OFF", " 0 ", "false", "locked"])("locked off by GAIA_COMPUTER_USE=%s", (value) =>
    refusedWith(service({ env: { GAIA_COMPUTER_USE: value } }).raise(event, "system"), "locked"));

  test("the simulated PC, whose level is not saved", () =>
    refusedWith(service({ env: { GAIA_COMPUTER_BACKEND: "sim" } }).raise(event, "system"), "simulated"));

  test.each(["unsupported", "locked", "agent", "compact_model"])("the backend says %s", (unavailable) => {
    fetchState.mockResolvedValue({ ...READY, unavailable });
    return refusedWith(service().raise(event, "system"), unavailable);
  });

  test("a chat is answering", () => {
    fetchState.mockResolvedValue({ ...READY, busy: true });
    return refusedWith(service().raise(event, "system"), "busy");
  });

  test("the backend does not answer", async () => {
    fetchState.mockRejectedValue(new Error("the GAIA service did not answer"));
    await expect(service().raise(event, "system")).rejects.toThrow(/did not answer/);
    expect(dialog.showMessageBox).not.toHaveBeenCalled();
    expect(write).not.toHaveBeenCalled();
  });

  test("it asks the backend on the app's own port", async () => {
    await service({ getPort: () => 4321 }).raise(event, "system");
    expect(fetchState).toHaveBeenCalledWith(4321);
  });
});

describe("the credential", () => {
  test("is the one python-keyring reads, written by Windows' own cmdkey", async () => {
    const run = jest.fn((file, args, options, done) => done(null, "CMDKEY: Credential added successfully.", ""));
    await writeLevel("apps", { run, env: { SystemRoot: "D:\\Win" } });

    const [file, args] = run.mock.calls[0];
    expect(file).toBe(path.win32.join("D:\\Win", "System32", "cmdkey.exe"));
    expect(args).toEqual([`/generic:${CREDENTIAL_TARGET}`, `/user:${CREDENTIAL_USER}`, "/pass:apps"]);
    expect([CREDENTIAL_TARGET, CREDENTIAL_USER]).toEqual(["gaia-computer-use", "level"]);
  });

  test("cmdkey is never looked up on PATH", () => {
    expect(path.win32.isAbsolute(cmdkeyPath({}))).toBe(true);
    expect(cmdkeyPath({ windir: "E:\\W" })).toBe(path.win32.join("E:\\W", "System32", "cmdkey.exe"));
  });

  test("a refusal from Windows is an error that says so", async () => {
    const run = jest.fn((file, args, options, done) => done(new Error("exit 1"), "", "CMDKEY: Access is denied."));
    await expect(writeLevel("system", { run, env: {} })).rejects.toThrow(/Access is denied.*Nothing changed/);
  });

  // python's side of the same names: src/gaia/computer/store.py
  test("matches the names the backend reads", () => {
    const store = fs.readFileSync(
      path.resolve(WEBUI, "..", "..", "computer", "store.py"),
      "utf8"
    );
    expect(store).toContain(`KEYRING_SERVICE = "${CREDENTIAL_TARGET}"`);
    expect(store).toContain(`KEYRING_LEVEL_KEY = "${CREDENTIAL_USER}"`);
  });
});

describe("wiring", () => {
  test("the handler answers the renderer with a code it can translate", async () => {
    registerIpcHandlers({ getPort: () => 4200, platform: "linux", env: {}, fetchState, write });
    const handler = ipcMain._handlers.get(RAISE_CHANNEL);
    await expect(handler(event, "system")).resolves.toMatchObject({ saved: false, refused: "unsupported" });
  });

  test("the handler says saved only when the person turned it on", async () => {
    registerIpcHandlers({ getPort: () => 4200, platform: "win32", env: {}, fetchState, write });
    const handler = ipcMain._handlers.get(RAISE_CHANNEL);
    await expect(handler(event, "system")).resolves.toEqual({ saved: false });
    dialog.showMessageBox.mockResolvedValue(TURN_ON);
    await expect(handler(event, "system")).resolves.toEqual({ saved: true });
  });

  test("an unexpected failure is not turned into an answer", async () => {
    fetchState.mockRejectedValue(new Error("the GAIA service did not answer"));
    registerIpcHandlers({ getPort: () => 4200, platform: "win32", env: {}, fetchState, write });
    await expect(ipcMain._handlers.get(RAISE_CHANNEL)(event, "system")).rejects.toThrow(/did not answer/);
  });

  test("preload.cjs exposes only dock and raise, passing the requested arguments", async () => {
    const exposed = {};
    const invoke = jest.fn();
    jest.isolateModules(() => {
      jest.doMock("electron", () => ({
        contextBridge: { exposeInMainWorld: (name, api) => { exposed[name] = api; } },
        ipcRenderer: { invoke, on: jest.fn(), removeListener: jest.fn(), send: jest.fn() },
      }));
      require(path.join(WEBUI, "preload.cjs"));
    });
    expect(Object.keys(exposed.gaiaAPI.computerUse)).toEqual(["dock", "raise"]);
    await exposed.gaiaAPI.computerUse.dock(true, true);
    expect(invoke).toHaveBeenCalledWith("computer-use:dock", true, true);
    exposed.gaiaAPI.computerUse.raise("apps");
    expect(invoke).toHaveBeenCalledWith(RAISE_CHANNEL, "apps");
  });

  test("main.cjs registers the handler with the other services", () => {
    const main = fs.readFileSync(path.join(WEBUI, "main.cjs"), "utf8").replace(/\r\n/g, "\n");
    expect(main).toMatch(/require\("\.\/services\/computer-use\.cjs"\)/);
    const start = main.indexOf("function initializeServices(");
    const init = main.slice(start, main.indexOf("\n}\n", start));
    expect(init).toMatch(/computerUse\.registerIpcHandlers\(\{ getPort: \(\) => backendPort \}\);/);
  });

  test("nothing else in the app writes the credential", () => {
    const names = [...fs.readdirSync(path.join(WEBUI, "services")).map((n) => path.join("services", n)), "main.cjs", "preload.cjs"];
    const writers = names
      .filter((n) => n.endsWith(".cjs"))
      .filter((n) => /gaia-computer-use|cmdkey/.test(fs.readFileSync(path.join(WEBUI, n), "utf8")));
    expect(writers).toEqual([path.join("services", "computer-use.cjs")]);
  });
});
