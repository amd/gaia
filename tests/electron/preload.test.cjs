// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * preload.cjs run against a fake ipcRenderer: every method the renderer gets
 * reaches main on the channel main listens on, with its arguments intact, and
 * every subscription delivers the payload and can be undone.
 */

const fs = require("fs");
const os = require("os");
const path = require("path");
const vm = require("vm");
const { EventEmitter } = require("events");

const WEBUI = path.resolve(__dirname, "..", "..", "src", "gaia", "apps", "webui");
const { CHANNELS, createBrowserPaneService } = require(path.join(WEBUI, "services/browser-pane/ipc.cjs"));

/** Load preload.cjs and return what it exposed and the IPC it made. */
function loadPreload() {
  const exposed = {};
  const listeners = new EventEmitter();
  const calls = [];
  const ipcRenderer = {
    invoke: jest.fn((channel, ...args) => {
      calls.push({ kind: "invoke", channel, args });
      return Promise.resolve(`reply:${channel}`);
    }),
    send: jest.fn((channel, ...args) => {
      calls.push({ kind: "send", channel, args });
    }),
    on: jest.fn((channel, handler) => {
      calls.push({ kind: "on", channel, args: [] });
      listeners.on(channel, handler);
    }),
    removeListener: jest.fn((channel, handler) => listeners.removeListener(channel, handler)),
  };
  // A sandboxed preload has a limited process object and no Node modules.
  vm.runInNewContext(fs.readFileSync(path.join(WEBUI, "preload.cjs"), "utf8"), {
    process: { platform: process.platform },
    require(name) {
      expect(name).toBe("electron");
      return {
        contextBridge: {
          exposeInMainWorld: (name, api) => {
            expect(exposed[name]).toBeUndefined();
            exposed[name] = api;
          },
        },
        ipcRenderer,
      };
    },
  });
  return { exposed, ipcRenderer, listeners, calls };
}

/** Call one exposed method with distinct arguments and return the IPC it made. */
function callWithMarkers(fn, name) {
  const isSubscription = /^on[A-Z]/.test(name.split(".").pop());
  const args = isSubscription ? [jest.fn()] : Array.from({ length: fn.length }, (_, i) => ({ marker: `${name}#${i}` }));
  const { calls } = preload;
  const before = calls.length;
  const result = fn(...args);
  return { args, result, made: calls.slice(before), isSubscription };
}

/** Every function exposed on the window, as [global, dotted name, fn]. */
function exposedFunctions(exposed) {
  const out = [];
  const walk = (globalName, prefix, obj) => {
    for (const [key, value] of Object.entries(obj)) {
      const name = prefix ? `${prefix}.${key}` : key;
      if (typeof value === "function") out.push([globalName, name, value]);
      else if (value && typeof value === "object") walk(globalName, name, value);
    }
  };
  for (const [globalName, api] of Object.entries(exposed)) walk(globalName, "", api);
  return out;
}

let preload;
beforeEach(() => {
  preload = loadPreload();
});

test("exposes the renderer's globals and nothing else", () => {
  expect(Object.keys(preload.exposed).sort()).toEqual(
    ["gaiaAPI", "gaiaBrowserPane", "gaiaInstall", "gaiaTerminal", "gaiaUpdater", "gaiaWindow"].sort()
  );
});

test("every method makes exactly one IPC call and passes its arguments through in order", () => {
  // The terminal packs its arguments into one object; covered by its own test below.
  const packed = new Set(["gaiaTerminal:write", "gaiaTerminal:resize"]);
  const functions = exposedFunctions(preload.exposed);
  expect(functions.length).toBeGreaterThan(60);
  for (const [globalName, name, fn] of functions) {
    const { args, made, isSubscription } = callWithMarkers(fn, name);
    const where = `${globalName}.${name}`;
    expect({ where, count: made.length }).toEqual({ where, count: 1 });
    if (isSubscription) {
      expect({ where, kind: made[0].kind }).toEqual({ where, kind: "on" });
    } else if (!packed.has(`${globalName}:${name}`)) {
      expect({ where, args: made[0].args }).toEqual({ where, args });
    }
  }
});

test("the CommonJS bridge exposes the sandbox's methods and returns every reply or unsubscribe function", async () => {
  // The restricted VM above bypasses Jest's module loader. Exercise the real
  // module too, with the same fake renderer and an independent set of globals.
  const { ipcRenderer, listeners } = preload;
  const exposed = {};
  jest.isolateModules(() => {
    jest.doMock("electron", () => ({
      ipcRenderer,
      contextBridge: { exposeInMainWorld: (name, api) => { exposed[name] = api; } },
    }));
    require(path.join(WEBUI, "preload.cjs"));
  });
  const methods = exposedFunctions(exposed);
  const fullName = ([globalName, name]) => `${globalName}.${name}`;
  expect(methods.map(fullName).sort()).toEqual(exposedFunctions(preload.exposed).map(fullName).sort());
  const sent = [];
  for (const [globalName, name, fn] of methods) {
    const { args, result, made, isSubscription } = callWithMarkers(fn, name);
    expect(made).toHaveLength(1);
    const [{ channel, kind }] = made;
    if (isSubscription) {
      expect(kind).toBe("on");
      const other = jest.fn();
      const stopOther = fn(other);
      result();
      listeners.emit(channel, { sender: "main" }, { channel });
      expect(args[0]).not.toHaveBeenCalled();
      expect(other).toHaveBeenCalledWith({ channel });
      stopOther();
      expect(listeners.listenerCount(channel)).toBe(0);
    } else if (kind === "invoke") {
      await expect(result).resolves.toBe(`reply:${channel}`);
    } else {
      expect(kind).toBe("send");
      expect(result).toBeUndefined();
      sent.push(`${globalName}.${name}`);
    }
  }
  // Only these methods are fire-and-forget. A send in place of an invoke silently loses the reply.
  expect(sent.sort()).toEqual([
    "gaiaBrowserPane.claimDraft", "gaiaBrowserPane.forgetChat", "gaiaBrowserPane.setBounds",
    "gaiaBrowserPane.setView", "gaiaTerminal.resize", "gaiaTerminal.write", "gaiaWindow.draftsChanged",
  ]);
});

test("a subscription hands the callback the payload, not the IPC event, and its return undoes it", () => {
  const { exposed, listeners, ipcRenderer } = preload;
  const cases = [
    [exposed.gaiaAPI.backend.onState, "backend:state"],
    [exposed.gaiaAPI.tray.onCommand, "tray:command"],
    [exposed.gaiaInstall.onProgress, "install:progress"],
    [exposed.gaiaTerminal.onData, "terminal:data"],
    [exposed.gaiaBrowserPane.onSignedInSitesChanged, "pane:signed-in-sites-changed"],
    // gaiaUpdater keeps its own subscribe code rather than onEvent.
    [exposed.gaiaUpdater.onStatusChange, "gaia:update:status"],
  ];
  for (const [subscribe, channel] of cases) {
    const cb = jest.fn();
    const unsubscribe = subscribe(cb);
    listeners.emit(channel, { sender: "main" }, { channel, n: 1 });
    expect(cb).toHaveBeenCalledTimes(1);
    expect(cb).toHaveBeenCalledWith({ channel, n: 1 });

    unsubscribe();
    expect(ipcRenderer.removeListener).toHaveBeenLastCalledWith(channel, expect.any(Function));
    expect(listeners.listenerCount(channel)).toBe(0);
    listeners.emit(channel, {}, { channel, n: 2 });
    expect(cb).toHaveBeenCalledTimes(1);
  }
});

test("an unsubscribe removes only its own listener", () => {
  const { exposed, listeners } = preload;
  const first = jest.fn();
  const second = jest.fn();
  const stopFirst = exposed.gaiaBrowserPane.onState(first);
  exposed.gaiaBrowserPane.onState(second);
  stopFirst();
  listeners.emit("pane:state", {}, { tabs: [] });
  expect(first).not.toHaveBeenCalled();
  expect(second).toHaveBeenCalledWith({ tabs: [] });
});

test("invoke methods hand back main's reply", async () => {
  await expect(preload.exposed.gaiaBrowserPane.getImportStatus()).resolves.toBe("reply:pane:get-import-status");
  await expect(preload.exposed.gaiaAPI.dialog.pickFolder("/x")).resolves.toBe("reply:dialog:pick-folder");
});

test("the terminal sends keystrokes and resizes as one object, fire-and-forget", () => {
  const { exposed, ipcRenderer } = preload;
  expect(exposed.gaiaTerminal.write("t1", "ls\r")).toBeUndefined();
  expect(ipcRenderer.send).toHaveBeenLastCalledWith("terminal:write", { id: "t1", data: "ls\r" });
  exposed.gaiaTerminal.resize("t1", 120, 40);
  expect(ipcRenderer.send).toHaveBeenLastCalledWith("terminal:resize", { id: "t1", cols: 120, rows: 40 });
});

describe("window frame", () => {
  const realPlatform = process.platform;
  afterEach(() => Object.defineProperty(process, "platform", { value: realPlatform }));

  test.each([
    ["darwin", "mac"],
    ["win32", "overlay"],
    ["linux", "native"],
  ])("on %s the title bar is %s", (platform, kind) => {
    Object.defineProperty(process, "platform", { value: platform });
    expect(loadPreload().exposed.gaiaWindow.titleBar).toBe(kind);
  });

  test("matches titleBarKind in services/window-frame.cjs", () => {
    const { titleBarKind } = require(path.join(WEBUI, "services/window-frame.cjs"));
    for (const platform of ["darwin", "win32", "linux"]) {
      Object.defineProperty(process, "platform", { value: platform });
      expect(loadPreload().exposed.gaiaWindow.titleBar).toBe(titleBarKind(platform));
    }
  });
});

describe("browser pane against the real service's channels", () => {
  function fakeSession() {
    const ses = new EventEmitter();
    ses.setPermissionRequestHandler = jest.fn();
    ses.setPermissionCheckHandler = jest.fn();
    ses.setDevicePermissionHandler = jest.fn();
    ses.webRequest = { onBeforeRequest: jest.fn() };
    return ses;
  }

  const tempDirs = [];
  afterEach(() => {
    for (const dir of tempDirs.splice(0)) fs.rmSync(dir, { recursive: true, force: true });
  });

  /** The channels the service answers (handle) and listens on (on). */
  function registeredChannels() {
    const handled = new Set();
    const listened = new Set();
    const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), "preload-pane-"));
    tempDirs.push(userDataDir);
    createBrowserPaneService({
      ipcMain: { handle: (channel) => handled.add(channel), on: (channel) => listened.add(channel) },
      session: fakeSession(),
      shell: { openExternal: jest.fn(() => Promise.resolve()) },
      userDataDir,
      savePathFor: (name) => path.join("/dl", name),
      blockedPorts: () => [],
      devServers: { list: () => [], stop: jest.fn(), forgetChat: jest.fn(() => Promise.resolve()) },
    });
    return { handled, listened };
  }

  test("each method invokes a handled channel or sends to a listened one, never the other way round", () => {
    // An invoke on an `on` channel never resolves; a send to a `handle` channel is dropped.
    const { handled, listened } = registeredChannels();
    const pane = preload.exposed.gaiaBrowserPane;
    const used = new Set();
    for (const [name, fn] of Object.entries(pane)) {
      const { made, isSubscription } = callWithMarkers(fn, name);
      if (isSubscription) continue;
      const [{ kind, channel }] = made;
      used.add(channel);
      if (kind === "invoke") expect({ name, channel, handled: handled.has(channel) }).toEqual({ name, channel, handled: true });
      else expect({ name, channel, listened: listened.has(channel) }).toEqual({ name, channel, listened: true });
    }
    // And every channel the service registers has a caller in the preload.
    expect([...used].sort()).toEqual([...handled, ...listened].sort());
  });

  test("the renderer subscribes to exactly the channels the service pushes on", () => {
    const { handled, listened } = registeredChannels();
    const pushed = Object.values(CHANNELS).filter((c) => !handled.has(c) && !listened.has(c));
    const pane = preload.exposed.gaiaBrowserPane;
    const subscribed = Object.entries(pane)
      .filter(([name]) => /^on[A-Z]/.test(name))
      .map(([name, fn]) => callWithMarkers(fn, name).made[0].channel);
    expect(subscribed.sort()).toEqual(pushed.sort());
  });

  test("login import passes the chosen sites, profile and options to main unchanged", () => {
    const { exposed, ipcRenderer } = preload;
    const sites = ["github.com", "mail.google.com"];
    const options = { history: true };
    exposed.gaiaBrowserPane.importChromeLogins(sites, "/Profiles/Default", options);
    expect(ipcRenderer.invoke).toHaveBeenLastCalledWith(CHANNELS.importChromeLogins, sites, "/Profiles/Default", options);
    exposed.gaiaBrowserPane.searchHistory("git", 8);
    expect(ipcRenderer.invoke).toHaveBeenLastCalledWith(CHANNELS.searchHistory, "git", 8);
    exposed.gaiaBrowserPane.signOutSite("github.com");
    expect(ipcRenderer.invoke).toHaveBeenLastCalledWith(CHANNELS.signOutSite, "github.com");
  });
});
