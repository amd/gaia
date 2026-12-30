// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The browser pane's main-process half: tabs as WebContentsViews, placement
 * over the renderer's placeholder, hiding, the pages' navigation and
 * permission policy, the IPC surface, and dev QA mode.
 */

const fs = require("fs");
const path = require("path");
const { EventEmitter } = require("events");
const { BrowserWindow, WebContentsView, ipcMain } = require("electron");

const WEBUI = path.resolve(__dirname, "..", "..", "src", "gaia", "apps", "webui");
const { PaneHost, PANE_PARTITION, groupSignedInSites, toViewBounds } = require(path.join(WEBUI, "services/browser-pane/pane-host.cjs"));
const {
  attachTabPolicy,
  chromeUserAgent,
  classifyNavigation,
  installSessionPolicy,
  isOAuthPopupUrl,
} = require(path.join(WEBUI, "services/browser-pane/navigation-policy.cjs"));
const { CHANNELS, createBrowserPaneService, fileRecentStore } = require(path.join(WEBUI, "services/browser-pane/ipc.cjs"));
const { resolveDevQaMode } = require(path.join(WEBUI, "services/dev-qa-mode.cjs"));
const { chromiumSwitches } = require(path.join(WEBUI, "services/chromium-switches.cjs"));

const BACKEND_PORT = 4321;

function fakeSession() {
  const ses = new EventEmitter();
  ses.setPermissionRequestHandler = jest.fn((h) => { ses.requestHandler = h; });
  ses.setPermissionCheckHandler = jest.fn((h) => { ses.checkHandler = h; });
  ses.setDevicePermissionHandler = jest.fn((h) => { ses.deviceHandler = h; });
  ses.webRequest = { onBeforeRequest: jest.fn((h) => { ses.beforeRequest = h; }) };
  ses.clearStorageData = jest.fn(() => Promise.resolve());
  ses.clearCache = jest.fn(() => Promise.resolve());
  ses.clearAuthCache = jest.fn(() => Promise.resolve());
  return ses;
}

function memoryRecentStore(initial = new Map()) {
  const store = { pages: initial, load: () => new Map(store.pages), save: jest.fn((p) => { store.pages = new Map(p); }) };
  return store;
}

function makeHost(overrides = {}) {
  const window = new BrowserWindow();
  const published = [];
  const deps = {
    window,
    session: fakeSession(),
    publish: (s) => published.push(s),
    blockedPorts: () => [BACKEND_PORT],
    recentStore: memoryRecentStore(),
    goneChats: new Set(),
    onToggleRequest: jest.fn(),
    openExternal: jest.fn(),
    ...overrides,
  };
  const host = new PaneHost(deps);
  host.openTab(null);
  return { host, window, deps, published, last: () => published[published.length - 1] };
}

const viewOf = (host, id) => host.tabs.get(id).view;

beforeEach(() => {
  WebContentsView.instances.length = 0;
});

describe("tabs", () => {
  test("opening a tab loads the page in a sandboxed view on the pane partition with no preload", () => {
    const { host, window, last } = makeHost();
    const id = host.openTab("https://example.com/");
    const view = viewOf(host, id);
    expect(view.options.webPreferences).toEqual({
      partition: "persist:gaia-browser-pane",
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
    });
    expect(PANE_PARTITION).toBe("persist:gaia-browser-pane");
    expect(view.webContents.loadURL).toHaveBeenCalledWith("https://example.com/");
    expect(window.contentView.children).toContain(view);
    expect(last().activeTabId).toBe(id);
    expect(last().tabs.map((t) => t.url)).toEqual([null, "https://example.com/"]);
  });

  test("closing the middle tab activates the one to its right and destroys its page", () => {
    const { host, window, last } = makeHost();
    const first = host.state().activeTabId;
    host.navigate(first, "https://a.test/");
    const middle = host.openTab("https://b.test/");
    const right = host.openTab("https://c.test/");
    host.selectTab(middle);
    const middleView = viewOf(host, middle);

    host.closeTab(middle);

    expect(last().tabs.map((t) => t.id)).toEqual([first, right]);
    expect(last().activeTabId).toBe(right);
    expect(middleView.webContents.close).toHaveBeenCalled();
    expect(window.contentView.children).not.toContain(middleView);
  });

  test("closing the last tab on the right activates its left neighbour", () => {
    const { host, last } = makeHost();
    const first = host.state().activeTabId;
    const second = host.openTab("https://b.test/");
    host.closeTab(second);
    expect(last().activeTabId).toBe(first);
  });

  test("closing the only tab leaves a new tab page, never an empty pane", () => {
    const { host, last } = makeHost();
    const only = host.state().activeTabId;
    host.closeTab(only);
    expect(last().tabs).toHaveLength(1);
    expect(last().tabs[0]).toMatchObject({ url: null });
    expect(last().activeTabId).not.toBe(only);
  });

  test("an unknown tab id fails loudly", () => {
    const { host } = makeHost();
    expect(() => host.selectTab("tab-99")).toThrow(/No browser pane tab "tab-99"/);
  });

  test("page events reach the mirrored state", () => {
    const { host, last } = makeHost();
    const id = host.openTab("https://a.test/");
    const wc = viewOf(host, id).webContents;
    wc.emit("did-start-loading");
    expect(last().tabs[1].loading).toBe(true);
    wc.navigationHistory.canGoBack.mockReturnValue(true);
    wc.emit("did-navigate", {}, "https://a.test/next");
    wc.emit("page-title-updated", {}, "Next page");
    wc.emit("did-stop-loading");
    expect(last().tabs[1]).toMatchObject({
      url: "https://a.test/next",
      title: "Next page",
      loading: false,
      canGoBack: true,
      canGoForward: false,
    });
    expect(last().recent[0]).toEqual({ url: "https://a.test/next", title: "Next page" });
  });

  test("a failed load is shown on the tab; an aborted one is not", () => {
    const { host, last } = makeHost();
    const id = host.openTab("https://a.test/");
    const wc = viewOf(host, id).webContents;
    wc.emit("did-fail-load", {}, -3, "ERR_ABORTED", "https://a.test/", true);
    expect(last().tabs[1].notice).toBeNull();
    wc.emit("did-fail-load", {}, -105, "ERR_NAME_NOT_RESOLVED", "https://nope.test/", true);
    expect(last().tabs[1].notice).toEqual({
      kind: "load-failed",
      url: "https://nope.test/",
      message: "ERR_NAME_NOT_RESOLVED (-105)",
    });
    wc.emit("did-start-navigation", { isMainFrame: true, isSameDocument: false });
    expect(last().tabs[1].notice).toBeNull();
  });

  test("history buttons drive the active page", () => {
    const { host } = makeHost();
    const id = host.openTab("https://a.test/");
    const wc = viewOf(host, id).webContents;
    host.history(id, "back");
    expect(wc.navigationHistory.goBack).not.toHaveBeenCalled(); // there is no page before this one
    wc.navigationHistory.canGoBack.mockReturnValue(true);
    wc.navigationHistory.canGoForward.mockReturnValue(true);
    host.history(id, "back");
    host.history(id, "forward");
    host.history(id, "reload");
    host.history(id, "stop");
    wc.emit("did-stop-loading");
    expect(wc.navigationHistory.goBack).toHaveBeenCalledTimes(1);
    expect(wc.navigationHistory.goForward).toHaveBeenCalledTimes(1);
    expect(wc.reload).toHaveBeenCalledTimes(1);
    expect(wc.stop).toHaveBeenCalledTimes(1);
    expect(() => host.history(host.openTab(null), "back")).toThrow(/has no page/);
  });

  test("DevTools toggles docked in the tab's own view", () => {
    const { host, last } = makeHost();
    const id = host.openTab("https://a.test/");
    const wc = viewOf(host, id).webContents;
    host.toggleDevTools(id);
    expect(wc.openDevTools).toHaveBeenCalledWith({ mode: "bottom" });
    wc.emit("devtools-opened");
    expect(last().tabs[1].devToolsOpen).toBe(true);
    host.toggleDevTools(id);
    expect(wc.closeDevTools).toHaveBeenCalled();
  });

  test("a page's Bluetooth device request is cancelled, never answered with a device", () => {
    const { host } = makeHost();
    const wc = viewOf(host, host.openTab("https://a.test/")).webContents;
    const event = { preventDefault: jest.fn() };
    const callback = jest.fn();
    wc.emit("select-bluetooth-device", event, [{ deviceId: "AA:BB", deviceName: "Headset" }], callback);
    expect(event.preventDefault).toHaveBeenCalled();
    expect(callback).toHaveBeenCalledWith("");
  });

  test("Cmd or Ctrl+Shift+B inside a page asks the window to toggle the pane", () => {
    const { host, deps } = makeHost();
    const wc = viewOf(host, host.openTab("https://a.test/")).webContents;
    const event = { preventDefault: jest.fn() };
    wc.emit("before-input-event", event, { type: "keyDown", meta: true, shift: true, key: "B" });
    wc.emit("before-input-event", { preventDefault: jest.fn() }, { type: "keyDown", control: true, key: "b" });
    expect(deps.onToggleRequest).toHaveBeenCalledTimes(1);
    expect(event.preventDefault).toHaveBeenCalled();
  });

  test("clearing browsing data clears the pane session, histories and recent pages", async () => {
    const { host, deps, last } = makeHost({ recentStore: memoryRecentStore(new Map([[null, [{ url: "https://x.test/", title: "X" }]]])) });
    const wc = viewOf(host, host.openTab("https://a.test/")).webContents;
    await host.clearBrowsingData();
    expect(deps.session.clearStorageData).toHaveBeenCalled();
    expect(deps.session.clearCache).toHaveBeenCalled();
    expect(wc.navigationHistory.clear).toHaveBeenCalled();
    expect(last().recent).toEqual([]);
    expect(deps.recentStore.save).toHaveBeenLastCalledWith(new Map());
  });

  test("open in system browser hands over web pages only", () => {
    const { host, deps } = makeHost();
    const id = host.openTab("https://a.test/");
    host.openExternal(id);
    expect(deps.openExternal).toHaveBeenCalledWith("https://a.test/");
    expect(() => host.openExternal(host.openTab(null))).toThrow(/no web page/);
  });
});

describe("leaving a page that doesn't let go", () => {
  /** Opens a second address the old page holds up; `reply` is what the old page says when asked. */
  async function leave(reply, before = () => {}) {
    const { host } = makeHost();
    const id = host.openTab("https://a.test/");
    const wc = viewOf(host, id).webContents;
    await jest.advanceTimersByTimeAsync(0);
    wc.mainFrame.executeJavaScript.mockImplementation(() => reply);
    wc.forcefullyCrashRenderer = jest.fn(() => wc.emit("render-process-gone", {}, { reason: "killed" }));
    wc.loadURL.mockClear();
    wc.loadURL.mockImplementationOnce(() => new Promise(() => {}));
    host.navigate(id, "https://b.test/");
    before(host, wc);
    await jest.advanceTimersByTimeAsync(20_000);
    return { ended: wc.forcefullyCrashRenderer.mock.calls.length, loads: wc.loadURL.mock.calls.length };
  }
  const silent = new Promise(() => {});

  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  test("a frozen page is ended and the new address loads", async () => {
    expect(await leave(silent)).toEqual({ ended: 1, loads: 2 });
  });

  test("a page that still answers is left alone while a slow site loads", async () => {
    expect(await leave(Promise.resolve(0))).toEqual({ ended: 0, loads: 1 });
  });

  test("pressing Stop keeps the page", async () => {
    expect(await leave(silent, (host) => host.history(host.activeTabId, "stop"))).toEqual({ ended: 0, loads: 1 });
  });

  test("a page held up by its own box or by the debugger is left alone", async () => {
    expect(await leave(silent, (_host, wc) => wc.emit("will-prevent-unload", { preventDefault: jest.fn() }))).toEqual({ ended: 0, loads: 1 });
    expect(await leave(silent, (_host, wc) => { wc._devTools = true; })).toEqual({ ended: 0, loads: 1 });
  });

  /** A tab whose page answers scripts with `reply`; nothing it is told to load arrives by itself. */
  async function stuck(reply) {
    const { host } = makeHost();
    const id = host.openTab("https://a.test/");
    const wc = viewOf(host, id).webContents;
    await jest.advanceTimersByTimeAsync(0);
    wc.mainFrame.executeJavaScript.mockImplementation(() => reply);
    wc.forcefullyCrashRenderer = jest.fn(() => wc.emit("render-process-gone", {}, { reason: "killed" }));
    return { host, id, wc };
  }

  test.each([
    ["back", -1],
    ["forward", 1],
  ])("%s ends a frozen page and lands exactly one page away", async (action, step) => {
    const { host, id, wc } = await stuck(silent);
    // Chromium may already count the page it was still going to.
    wc.navigationHistory.getActiveIndex.mockReturnValueOnce(3).mockReturnValue(3 + step);
    wc.navigationHistory.canGoBack.mockReturnValue(true);
    wc.navigationHistory.canGoForward.mockReturnValue(true);
    host.history(id, action);
    await jest.advanceTimersByTimeAsync(9_000);
    expect(wc.forcefullyCrashRenderer).not.toHaveBeenCalled();
    await jest.advanceTimersByTimeAsync(2_000);
    expect(wc.forcefullyCrashRenderer).toHaveBeenCalledTimes(1);
    expect(wc.navigationHistory.goToIndex.mock.calls).toEqual([[3 + step]]);
    wc.emit("did-stop-loading");
  });

  test("Reload ends a frozen page and loads it again; one that answers just reloads", async () => {
    for (const [reply, ended] of [[silent, 1], [Promise.resolve(0), 0]]) {
      const { host, id, wc } = await stuck(reply);
      host.history(id, "reload");
      await jest.advanceTimersByTimeAsync(11_000);
      expect(wc.forcefullyCrashRenderer).toHaveBeenCalledTimes(ended);
      expect(wc.reload).toHaveBeenCalledTimes(1 + ended);
      wc.emit("did-stop-loading");
    }
  });

  test("Stop after Reload keeps the page", async () => {
    const { host, id, wc } = await stuck(silent);
    host.history(id, "reload");
    host.history(id, "stop");
    await jest.advanceTimersByTimeAsync(20_000);
    expect(wc.forcefullyCrashRenderer).not.toHaveBeenCalled();
    wc.emit("did-stop-loading");
  });
});

describe("placement", () => {
  test.each([
    ["inside the window", { x: 700, y: 90, width: 500, height: 600 }, 1, { x: 700, y: 90, width: 500, height: 600 }],
    ["zoomed 125%", { x: 400, y: 80, width: 320, height: 400 }, 1.25, { x: 500, y: 100, width: 400, height: 500 }],
    ["past the right and bottom edges", { x: 900, y: 700, width: 500, height: 300 }, 1, { x: 900, y: 700, width: 300, height: 100 }],
    ["past the top-left corner", { x: -20, y: -10, width: 100, height: 100 }, 1, { x: 0, y: 0, width: 80, height: 90 }],
    ["fully outside", { x: 1300, y: 0, width: 200, height: 200 }, 1, null],
    ["collapsed to nothing", { x: 100, y: 100, width: 0, height: 300 }, 1, null],
  ])("CSS rect %s becomes clamped window bounds", (_name, rect, zoom, expected) => {
    expect(toViewBounds(rect, zoom, { width: 1200, height: 800 })).toEqual(expected);
  });

  test("bounds follow the window's zoom factor", () => {
    const { host, window } = makeHost();
    window.webContents.getZoomFactor.mockReturnValue(1.5);
    const view = viewOf(host, host.openTab("https://a.test/"));
    host.setBounds({ x: 100, y: 40, width: 200, height: 300 });
    expect(view.bounds).toEqual({ x: 150, y: 60, width: 300, height: 450 });
  });

  test("only the active tab shows, and only while the pane is visible with bounds", () => {
    const { host } = makeHost();
    const a = host.openTab("https://a.test/");
    const b = host.openTab("https://b.test/");
    expect(viewOf(host, b).visible).toBe(false);
    host.setView(null, true);
    expect(viewOf(host, b).visible).toBe(false);
    host.setBounds({ x: 700, y: 90, width: 500, height: 600 });
    expect(viewOf(host, b).visible).toBe(true);
    expect(viewOf(host, a).visible).toBe(false);
    host.selectTab(a);
    expect(viewOf(host, a).visible).toBe(true);
    expect(viewOf(host, b).visible).toBe(false);
  });

  test("hiding the pane uses setVisible(false), never zero or offscreen bounds", () => {
    const { host } = makeHost();
    const view = viewOf(host, host.openTab("https://a.test/"));
    host.setView(null, true);
    host.setBounds({ x: 700, y: 90, width: 500, height: 600 });
    host.setView(null, false);
    host.setBounds({ x: 700, y: 90, width: 0, height: 0 });
    host.setBounds({ x: 5000, y: 5000, width: 500, height: 600 });
    expect(view.visible).toBe(false);
    for (const [b] of view.setBounds.mock.calls) {
      expect(b.width).toBeGreaterThan(0);
      expect(b.height).toBeGreaterThan(0);
      expect(b.x).toBeGreaterThanOrEqual(0);
      expect(b.x + b.width).toBeLessThanOrEqual(1200);
    }
  });

  test("an app overlay hides the live page and returns a still frame of it", async () => {
    const { host, last } = makeHost();
    const view = viewOf(host, host.openTab("https://a.test/"));
    host.setView(null, true);
    host.setBounds({ x: 700, y: 90, width: 500, height: 600 });

    const frame = await host.setOccluded(true);
    expect(frame).toBe("data:image/png;base64,frame");
    expect(view.visible).toBe(false);
    expect(last().occluded).toBe(true);

    expect(await host.setOccluded(false)).toBeNull();
    expect(view.visible).toBe(true);
  });

  test("an overlay over a new tab page has no frame to freeze", async () => {
    const { host } = makeHost();
    host.setView(null, true);
    host.setBounds({ x: 700, y: 90, width: 500, height: 600 });
    expect(await host.setOccluded(true)).toBeNull();
  });
});

describe("navigation policy", () => {
  const ctx = { blockedPorts: [BACKEND_PORT] };
  test.each([
    ["https://example.com/", true],
    ["http://example.com/path?q=1", true],
    ["http://localhost:5173/", true],
    ["http://127.0.0.1:8080/", true],
    ["about:blank", true],
    ["file:///etc/hosts", false],
    ["chrome://settings", false],
    ["devtools://devtools/bundled/inspector.html", false],
    ["javascript:alert(1)", false],
    ["data:text/html,<p>hi</p>", false],
    ["ftp://example.com/", false],
    ["gaia://hub/install/x", false],
    [`http://127.0.0.1:${BACKEND_PORT}/api/health`, false],
    [`http://localhost:${BACKEND_PORT}/`, false],
    [`http://app.localhost:${BACKEND_PORT}/`, false],
    [`http://[::1]:${BACKEND_PORT}/`, false],
    [`http://0.0.0.0:${BACKEND_PORT}/`, false],
    // Other spellings of this computer's addresses reach the same service.
    [`http://127.1:${BACKEND_PORT}/`, false],
    [`http://2130706433:${BACKEND_PORT}/`, false],
    [`http://LOCALHOST.:${BACKEND_PORT}/`, false],
    [`http://[::ffff:127.0.0.1]:${BACKEND_PORT}/`, false],
    [`http://[::ffff:127.0.0.2]:${BACKEND_PORT}/`, false],
    [`http://[::ffff:0.0.0.0]:${BACKEND_PORT}/`, false],
    [`http://[::127.0.0.1]:${BACKEND_PORT}/`, false],
    [`http://[0:0:0:0:0:0:0:1]:${BACKEND_PORT}/`, false],
    [`http://[::ffff:8.8.8.8]:${BACKEND_PORT}/`, true],
    [`http://[2001:db8::1]:${BACKEND_PORT}/`, true],
    [`http://128.0.0.1:${BACKEND_PORT}/`, true],
    [`http://example.com:${BACKEND_PORT}/`, true],
    ["not a url", false],
  ])("%s allowed: %s", (url, allowed) => {
    const verdict = classifyNavigation(url, ctx);
    expect(verdict.allowed).toBe(allowed);
    if (!allowed) expect(verdict.message).toMatch(/\S/);
  });

  test.each([
    ["media", false],
    ["geolocation", false],
    ["notifications", false],
    ["midi", false],
    ["clipboard-read", false],
    ["fullscreen", false],
    // Electron asks this before handing a gaia:// or other app link to the OS.
    ["openExternal", false],
    ["display-capture", false],
    ["clipboard-sanitized-write", true],
  ])("a page asking for %s gets %s", (permission, granted) => {
    const ses = fakeSession();
    const denied = jest.fn();
    installSessionPolicy(ses, { blockedPorts: () => [BACKEND_PORT], onPermissionDenied: denied, savePathFor: (name) => path.join("/dl", name) });
    const callback = jest.fn();
    const wc = { getURL: () => "https://site.test/page" };
    ses.requestHandler(wc, permission, callback, { requestingUrl: "https://site.test/page" });
    expect(callback).toHaveBeenCalledWith(granted);
    expect(ses.checkHandler(wc, permission)).toBe(granted);
    if (granted) expect(denied).not.toHaveBeenCalled();
    else expect(denied).toHaveBeenCalledWith(wc, permission, "https://site.test");
  });

  test("device pickers are refused and downloads always ask where to save", () => {
    const ses = fakeSession();
    installSessionPolicy(ses, { blockedPorts: () => [BACKEND_PORT], onPermissionDenied: jest.fn(), savePathFor: (name) => path.join("/dl", name) });
    expect(ses.deviceHandler({ deviceType: "usb" })).toBe(false);
    const item = { setSaveDialogOptions: jest.fn(), setSavePath: jest.fn(), getFilename: () => "report.pdf" };
    ses.emit("will-download", {}, item);
    expect(item.setSavePath).not.toHaveBeenCalled();
    expect(item.setSaveDialogOptions).toHaveBeenCalledWith(
      expect.objectContaining({ defaultPath: path.join("/dl", "report.pdf") })
    );
  });

  test.each([
    [`http://127.0.0.1:${BACKEND_PORT}/api/sessions`, true],
    [`ws://localhost:${BACKEND_PORT}/socket`, true],
    ["ws://localhost:5173/hmr", false],
    ["https://cdn.test/app.js", false],
    ["data:image/png;base64,AAAA", false],
    ["blob:https://site.test/1234", false],
  ])("any request to %s is cancelled: %s", (url, cancel) => {
    const ses = fakeSession();
    installSessionPolicy(ses, { blockedPorts: () => [BACKEND_PORT], onPermissionDenied: jest.fn(), savePathFor: (name) => path.join("/dl", name) });
    const callback = jest.fn();
    ses.beforeRequest({ url }, callback);
    expect(callback).toHaveBeenCalledWith({ cancel });
  });

  test("popups open as pane tabs and blocked links say why", () => {
    const { host, last } = makeHost();
    const id = host.openTab("https://a.test/");
    const wc = viewOf(host, id).webContents;

    wc.emit("input-event", {}, { type: "mouseDown" });
    expect(wc.windowOpenHandler({ url: "https://a.test/popup" })).toEqual({ action: "deny" });
    expect(last().tabs.map((t) => t.url)).toContain("https://a.test/popup");
    expect(last().activeTabId).not.toBe(id);

    host.selectTab(id);
    const event = { url: "file:///etc/hosts", preventDefault: jest.fn() };
    wc.emit("will-navigate", event);
    expect(event.preventDefault).toHaveBeenCalled();
    const tab = last().tabs.find((t) => t.id === id);
    expect(tab.notice).toMatchObject({ kind: "blocked", url: "file:///etc/hosts" });

    const redirect = { url: `http://localhost:${BACKEND_PORT}/`, preventDefault: jest.fn() };
    wc.emit("will-redirect", redirect);
    expect(redirect.preventDefault).toHaveBeenCalled();
  });

  test("a file: link Chromium refuses inside a page is still reported", () => {
    const { host, last } = makeHost();
    const id = host.openTab("https://a.test/");
    viewOf(host, id).webContents.emit("console-message", {
      message: "Not allowed to load local resource: file:///etc/hosts",
    });
    expect(last().tabs.find((t) => t.id === id).notice).toMatchObject({
      kind: "blocked",
      url: "file:///etc/hosts",
      message: expect.stringMatching(/only http and https/),
    });
  });

  test("a typed address the policy refuses is reported and never loaded", () => {
    const { host, last } = makeHost();
    const id = host.state().activeTabId;
    host.navigate(id, "file:///etc/passwd");
    expect(WebContentsView.instances).toHaveLength(0);
    expect(last().tabs[0].notice).toMatchObject({ kind: "blocked", url: "file:///etc/passwd" });
  });

  test("a refused permission is shown on the tab that asked", () => {
    const { host, last } = makeHost();
    const id = host.openTab("https://site.test/");
    host.notePermissionDenied(viewOf(host, id).webContents, "media", "https://site.test");
    expect(last().tabs.find((t) => t.id === id).notice).toEqual({
      kind: "permission-denied",
      permission: "media",
      origin: "https://site.test",
    });
  });

  test("a popup with no click or keypress before it is refused, and says why", () => {
    const { host, last } = makeHost();
    const id = host.openTab("https://a.test/");
    const wc = viewOf(host, id).webContents;
    const before = last().tabs.map((t) => t.id);
    wc.emit("input-event", {}, { type: "mouseMove" });
    expect(wc.windowOpenHandler({ url: "https://a.test/popup" })).toEqual({ action: "deny" });
    expect(last().tabs.map((t) => t.id)).toEqual(before);
    expect(last().activeTabId).toBe(id);
    expect(last().tabs.find((t) => t.id === id).notice).toMatchObject({ kind: "blocked", url: "https://a.test/popup", message: expect.stringMatching(/without a click/) });
  });

  test("one click opens one popup, not a flood of them", () => {
    const { host, last } = makeHost();
    const id = host.openTab("https://a.test/");
    const wc = viewOf(host, id).webContents;
    const before = last().tabs.map((t) => t.url);
    wc.emit("input-event", {}, { type: "mouseDown" });
    for (let i = 0; i < 20; i++) wc.windowOpenHandler({ url: `https://a.test/popup-${i}` });
    expect(last().tabs.map((t) => t.url)).toEqual([...before, "https://a.test/popup-0"]);
  });

  test("a click long ago does not let a page open a popup now", () => {
    const now = jest.spyOn(Date, "now");
    try {
      const { host, last } = makeHost();
      const id = host.openTab("https://a.test/");
      const wc = viewOf(host, id).webContents;
      const before = last().tabs.map((t) => t.url);
      now.mockReturnValue(1_000_000);
      wc.emit("input-event", {}, { type: "keyDown" });
      now.mockReturnValue(1_000_000 + 5_001);
      wc.windowOpenHandler({ url: "https://a.test/later" });
      expect(last().tabs.map((t) => t.url)).toEqual(before);
    } finally {
      now.mockRestore();
    }
  });

  test("the tab policy refuses popups when it is not told how to allow one", () => {
    const wc = new EventEmitter();
    wc.setWindowOpenHandler = jest.fn();
    const openTab = jest.fn();
    const onBlocked = jest.fn();
    attachTabPolicy(wc, { blockedPorts: () => [], openTab, onBlocked });
    wc.setWindowOpenHandler.mock.calls[0][0]({ url: "https://a.test/" });
    expect(openTab).not.toHaveBeenCalled();
    expect(onBlocked).toHaveBeenCalledWith("https://a.test/", expect.stringMatching(/without a click/));
  });

  test("the tab policy works on a bare webContents", () => {
    const wc = new EventEmitter();
    wc.setWindowOpenHandler = jest.fn();
    const openTab = jest.fn();
    const onBlocked = jest.fn();
    attachTabPolicy(wc, { blockedPorts: () => [], openTab, onBlocked });
    const handler = wc.setWindowOpenHandler.mock.calls[0][0];
    handler({ url: "chrome://gpu" });
    expect(openTab).not.toHaveBeenCalled();
    expect(onBlocked).toHaveBeenCalledWith("chrome://gpu", expect.stringMatching(/http and https/));
  });

  test("chromeUserAgent strips Electron and GAIA product tokens and installSessionPolicy applies it", () => {
    const raw =
      "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) gaia-agent-ui/0.20.0 Chrome/130.0.0.0 Electron/33.2.0 Safari/537.36";
    expect(chromeUserAgent(raw)).toBe(
      "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    );
    expect(chromeUserAgent("GAIA/1.0 electron/31.0 Chrome/128.0")).toBe("Chrome/128.0");

    const ses = fakeSession();
    ses.getUserAgent = jest.fn(() => raw);
    ses.setUserAgent = jest.fn();
    installSessionPolicy(ses, {
      blockedPorts: () => [BACKEND_PORT],
      onPermissionDenied: jest.fn(),
      savePathFor: (name) => path.join("/dl", name),
    });
    expect(ses.setUserAgent).toHaveBeenCalledWith(chromeUserAgent(raw));
  });

  test.each([
    ["https://accounts.google.com/o/oauth2/v2/auth", true],
    ["https://appleid.apple.com/auth/authorize", true],
    ["https://login.microsoftonline.com/common/oauth2/v2.0/authorize", true],
    ["https://login.live.com/oauth20_authorize.srf", true],
    ["https://github.com/login/oauth/authorize?client_id=1", true],
    ["https://gitlab.com/oauth/authorize?client_id=1", true],
    ["https://acme.auth0.com/u/login", true],
    ["https://acme.okta.com/login/login.htm", true],
    ["https://bright-fox.clerk.accounts.dev/sign-in", true],
    ["https://accounts.shopify.com/lookup", true],
    ["https://app.example.com/auth/google", true],
    ["https://app.example.com/sso/saml", true],
    ["http://accounts.google.com/o/oauth2/v2/auth", false],
    ["https://github.com/amd/gaia", false],
    ["https://example.com/pricing", false],
    ["not a url", false],
  ])("isOAuthPopupUrl(%s) -> %s", (url, expected) => {
    expect(isOAuthPopupUrl(url)).toBe(expected);
  });

  test("OAuth popups open as real sandboxed child windows on user click, and did-create-window guards them", () => {
    const { host, last } = makeHost();
    const id = host.openTab("https://app.example.com/");
    const wc = viewOf(host, id).webContents;
    const beforeTabs = last().tabs.length;

    wc.emit("input-event", {}, { type: "mouseDown" });
    const result = wc.windowOpenHandler({ url: "https://accounts.google.com/o/oauth2/v2/auth" });
    expect(result).toEqual({
      action: "allow",
      overrideBrowserWindowOptions: {
        width: 520,
        height: 680,
        autoHideMenuBar: true,
        webPreferences: {
          partition: PANE_PARTITION,
          sandbox: true,
          contextIsolation: true,
          nodeIntegration: false,
        },
      },
    });
    expect(last().tabs).toHaveLength(beforeTabs);

    const childWc = new EventEmitter();
    childWc.setWindowOpenHandler = jest.fn();
    wc.emit("did-create-window", { webContents: childWc });
    expect(childWc.setWindowOpenHandler).toHaveBeenCalledTimes(1);
    expect(childWc.setWindowOpenHandler.mock.calls[0][0]({ url: "https://other.example/" })).toEqual({ action: "deny" });

    const blockedNav = { url: `http://localhost:${BACKEND_PORT}/api`, preventDefault: jest.fn() };
    childWc.emit("will-navigate", blockedNav, blockedNav.url);
    expect(blockedNav.preventDefault).toHaveBeenCalled();

    const blockedRedirect = { url: "file:///etc/passwd", preventDefault: jest.fn() };
    childWc.emit("will-redirect", blockedRedirect, blockedRedirect.url);
    expect(blockedRedirect.preventDefault).toHaveBeenCalled();

    const allowedNav = { url: "https://app.example.com/callback", preventDefault: jest.fn() };
    childWc.emit("will-navigate", allowedNav, allowedNav.url);
    expect(allowedNav.preventDefault).not.toHaveBeenCalled();
  });

  test("OAuth popup falls back to a pane tab during an agent op or without a real user gesture", () => {
    const { host, last } = makeHost();
    const id = host.openTab("https://app.example.com/");
    const tab = host.tabs.get(id);
    const wc = tab.view.webContents;

    // Agent gesture (dispatching) does not set userGestureAt.
    tab.dispatching = true;
    wc.emit("input-event", {}, { type: "mouseDown" });
    tab.dispatching = false;
    expect(wc.windowOpenHandler({ url: "https://accounts.google.com/o/oauth2/v2/auth" })).toEqual({ action: "deny" });
    expect(last().tabs.map((t) => t.url)).toContain("https://accounts.google.com/o/oauth2/v2/auth");
  });
});

describe("signed-in sites", () => {
  test("groupSignedInSites normalizes domains, drops loopback and expired cookies, and chooses best URLs", () => {
    const future = Math.floor(Date.now() / 1000) + 3600;
    const past = Math.floor(Date.now() / 1000) - 60;
    const cookies = [
      { domain: ".posthog.com", name: "a", expirationDate: future },
      { domain: "us.posthog.com", name: "b", expirationDate: future },
      { domain: "us.posthog.com", name: "c" },
      { domain: "app.example.co.uk", name: "d", expirationDate: future },
      { domain: ".github.com", name: "session", expirationDate: future },
      { domain: "expired.com", name: "old", expirationDate: past },
      { domain: "localhost", name: "dev" },
      { domain: "127.0.0.1", name: "dev2" },
      { domain: "::1", name: "dev3" },
      { domain: "", name: "empty" },
    ];
    const recent = [
      { url: "https://github.com/amd/gaia", title: "GAIA" },
      { url: "http://example.co.uk/insecure", title: "HTTP" },
    ];
    expect(groupSignedInSites(cookies, recent)).toEqual([
      { site: "github.com", url: "https://github.com/amd/gaia", cookieCount: 1 },
      { site: "posthog.com", url: "https://us.posthog.com", cookieCount: 3 },
      { site: "example.co.uk", url: "https://app.example.co.uk", cookieCount: 1 },
    ]);
  });

  test("listSignedInSites and signOutSite remove matching cookies and site storage via PaneHost and IPC", async () => {
    let store = [
      { domain: ".posthog.com", name: "session_id", path: "/", secure: true },
      { domain: "us.posthog.com", name: "us_session", path: "/app", secure: false },
      { domain: ".github.com", name: "gh_sess", path: "/", secure: true },
    ];
    const ses = fakeSession();
    ses.cookies = {
      get: jest.fn(async () => store.slice()),
      remove: jest.fn(async (url, name) => {
        const host = new URL(url).hostname;
        store = store.filter((c) => !(c.name === name && c.domain.replace(/^\./, "") === host));
      }),
    };

    const window = new BrowserWindow();
    const userDataDir = fs.mkdtempSync(path.join(require("os").tmpdir(), "pane-sites-"));
    const service = createBrowserPaneService({
      ipcMain,
      session: ses,
      shell: { openExternal: jest.fn(() => Promise.resolve()) },
      userDataDir,
      savePathFor: (name) => path.join("/dl", name),
      blockedPorts: () => [BACKEND_PORT],
      devServers: { list: () => [], stop: jest.fn() },
    });
    service.attach(window);
    const invoke = (channel, sender, ...args) => ipcMain._handlers.get(channel)({ sender }, ...args);

    const before = await invoke(CHANNELS.listSignedInSites, window.webContents);
    expect(before).toEqual([
      { site: "posthog.com", url: "https://us.posthog.com", cookieCount: 2 },
      { site: "github.com", url: "https://github.com", cookieCount: 1 },
    ]);

    const after = await invoke(CHANNELS.signOutSite, window.webContents, "posthog.com");
    expect(ses.cookies.remove).toHaveBeenCalledWith("https://posthog.com/", "session_id");
    expect(ses.cookies.remove).toHaveBeenCalledWith("http://us.posthog.com/app", "us_session");
    expect(ses.clearStorageData).toHaveBeenCalledWith({ origin: "https://posthog.com" });
    expect(ses.clearStorageData).toHaveBeenCalledWith({ origin: "https://us.posthog.com" });
    expect(after).toEqual([{ site: "github.com", url: "https://github.com", cookieCount: 1 }]);

    expect(() => invoke(CHANNELS.signOutSite, window.webContents, "")).toThrow(/site must be/);
  });

  test("groupSignedInSites filters pre-auth/tracking/bot-mitigation cookies, strips auth paths, and separates multi-tenant hosts", () => {
    const cookies = [
      // Pre-auth, consent, tracking, CSRF, bot-mitigation cookies must be ignored.
      { domain: ".google.com", name: "NID" },
      { domain: ".google.com", name: "AEC" },
      { domain: ".google.com", name: "SOCS" },
      { domain: "accounts.google.com", name: "__Host-GAPS" },
      { domain: ".example.com", name: "_ga" },
      { domain: ".example.com", name: "_ga_ABC123" },
      { domain: ".example.com", name: "_gid" },
      { domain: ".example.com", name: "__cf_bm" },
      { domain: ".example.com", name: "cf_clearance" },
      { domain: ".example.com", name: "csrftoken" },
      { domain: ".anonymous-gh.example", name: "logged_in", value: "no" },
      // Genuine authenticated cookies remain.
      { domain: ".github.com", name: "user_session" },
      { domain: "alice.github.io", name: "app_session" },
      { domain: "bob.github.io", name: "app_session" },
      { domain: "one.vercel.app", name: "session_id" },
      { domain: "two.netlify.app", name: "auth_token" },
      { domain: "three.pages.dev", name: "sid" },
      { domain: "four.appspot.com", name: "sid" },
      { domain: ".acme.com", name: "sid" },
    ];
    const recent = [
      { url: "https://github.com/login?return_to=%2Fsettings", title: "Sign in" },
      { url: "https://app.acme.com/oauth2/callback?code=1", title: "OAuth" },
      { url: "https://accounts.google.com/v3/signin/rejected", title: "Rejected" },
    ];
    expect(groupSignedInSites(cookies, recent)).toEqual([
      { site: "github.com", url: "https://github.com", cookieCount: 1 },
      { site: "acme.com", url: "https://app.acme.com", cookieCount: 1 },
      { site: "alice.github.io", url: "https://alice.github.io", cookieCount: 1 },
      { site: "bob.github.io", url: "https://bob.github.io", cookieCount: 1 },
      { site: "four.appspot.com", url: "https://four.appspot.com", cookieCount: 1 },
      { site: "one.vercel.app", url: "https://one.vercel.app", cookieCount: 1 },
      { site: "three.pages.dev", url: "https://three.pages.dev", cookieCount: 1 },
      { site: "two.netlify.app", url: "https://two.netlify.app", cookieCount: 1 },
    ]);

    // A rejected Google host with even an unfamiliar non-session cookie on accounts.google.com is still excluded.
    expect(
      groupSignedInSites(
        [{ domain: "accounts.google.com", name: "PREAUTH_UNKNOWN" }],
        [{ url: "https://accounts.google.com/v3/signin/rejected", title: "Rejected" }]
      )
    ).toEqual([]);
  });

  test("groupSignedInSites excludes unauthenticated GitHub /login and PostHog analytics/CSRF cookies", () => {
    // Visiting https://github.com/login without logging in sets _octo, _device_id, _gh_sess, logged_in=no.
    expect(
      groupSignedInSites(
        [
          { domain: ".github.com", name: "_octo", value: "GH1.1.123" },
          { domain: "github.com", name: "_device_id", value: "abc" },
          { domain: "github.com", name: "_gh_sess", value: "preauth-sess" },
          { domain: ".github.com", name: "logged_in", value: "no" },
          // Visiting https://us.posthog.com/login sets ph_* and posthog_csrftoken.
          { domain: ".posthog.com", name: "ph_sTMFPsFhdP1Ssg_posthog", value: "anon" },
          { domain: "us.posthog.com", name: "posthog_csrftoken", value: "csrf" },
          { domain: "app.example.com", name: "x-csrf-token", value: "csrf2" },
          { domain: "app.example.com", name: "app_csrf_token", value: "csrf3" },
          // Explicit logged_in=false or logged_in=0 also blocks pre-auth session cookies.
          { domain: "other.example.com", name: "pre_sess", value: "1" },
          { domain: ".other.example.com", name: "logged_in", value: "false" },
          { domain: "third.example.com", name: "pre_sess", value: "1" },
          { domain: "third.example.com", name: "logged_in", value: "0" },
        ],
        [
          { url: "https://github.com/login", title: "Sign in to GitHub" },
          { url: "https://us.posthog.com/login", title: "Login" },
        ]
      )
    ).toEqual([]);

    // When an authenticated GitHub session cookie is present, github.com is kept (non-auth cookies still excluded).
    expect(
      groupSignedInSites([
        { domain: ".github.com", name: "_octo", value: "GH1.1.123" },
        { domain: "github.com", name: "_device_id", value: "abc" },
        { domain: "github.com", name: "_gh_sess", value: "sess" },
        { domain: ".github.com", name: "logged_in", value: "no" },
        { domain: ".github.com", name: "user_session", value: "auth-token" },
        { domain: ".github.com", name: "dotcom_user", value: "octocat" },
      ])
    ).toEqual([{ site: "github.com", url: "https://github.com", cookieCount: 3 }]);
  });

  test("groupSignedInSites excludes NextAuth/Auth.js and XSRF pre-auth cookies and strips underscore/extensioned auth paths", () => {
    expect(
      groupSignedInSites([
        { domain: "app.example.com", name: "__Host-next-auth.csrf-token", value: "csrf" },
        { domain: "app.example.com", name: "__Secure-next-auth.callback-url", value: "https://app.example.com" },
        { domain: "authjs.example.com", name: "__Host-authjs.csrf-token", value: "csrf" },
        { domain: "authjs.example.com", name: "__Secure-authjs.callback-url", value: "https://authjs.example.com" },
        { domain: "xsrf-lower.example.com", name: "xsrf_token", value: "abc" },
        { domain: "xsrf-upper.example.com", name: "XSRF_TOKEN", value: "def" },
      ])
    ).toEqual([]);

    expect(
      groupSignedInSites(
        [
          { domain: "rails.example.com", name: "_app_session", value: "1" },
          { domain: "php.example.org", name: "PHPSESSID", value: "2" },
          { domain: "next.example.net", name: "__Host-next-auth.csrf-token", value: "csrf" },
          { domain: "next.example.net", name: "__Secure-next-auth.session-token", value: "sess" },
        ],
        [
          { url: "https://rails.example.com/users/sign_in", title: "Sign in" },
          { url: "https://php.example.org/login.php?next=%2F", title: "Login" },
        ]
      )
    ).toEqual([
      { site: "example.com", url: "https://rails.example.com", cookieCount: 1 },
      { site: "example.org", url: "https://php.example.org", cookieCount: 1 },
      { site: "example.net", url: "https://next.example.net", cookieCount: 1 },
    ]);
  });

  test("signOutSite reloads matching open tabs and cookie/data changes push live refresh events over IPC", async () => {
    jest.useFakeTimers();
    try {
      let store = [
        { domain: ".github.com", name: "user_session", path: "/", secure: true },
        { domain: ".example.com", name: "sid", path: "/", secure: true },
      ];
      const cookiesEmitter = new EventEmitter();
      cookiesEmitter.get = jest.fn(async () => store.slice());
      cookiesEmitter.remove = jest.fn(async (url, name) => {
        const host = new URL(url).hostname;
        store = store.filter((c) => !(c.name === name && c.domain.replace(/^\./, "") === host));
      });
      const ses = fakeSession();
      ses.cookies = cookiesEmitter;

      const window = new BrowserWindow();
      const userDataDir = fs.mkdtempSync(path.join(require("os").tmpdir(), "pane-live-sites-"));
      const service = createBrowserPaneService({
        ipcMain,
        session: ses,
        shell: { openExternal: jest.fn(() => Promise.resolve()) },
        userDataDir,
        savePathFor: (name) => path.join("/dl", name),
        blockedPorts: () => [BACKEND_PORT],
        devServers: { list: () => [], stop: jest.fn() },
      });
      const host = service.attach(window);
      const ghTab = host.openTab("https://github.com/amd/gaia");
      const otherTab = host.openTab("https://example.com/");
      const ghWc = host.tabs.get(ghTab).view.webContents;
      const otherWc = host.tabs.get(otherTab).view.webContents;

      window.webContents.send.mockClear();
      await host.signOutSite("github.com");
      expect(ghWc.reload).toHaveBeenCalledTimes(1);
      expect(otherWc.reload).not.toHaveBeenCalled();
      expect(window.webContents.send).toHaveBeenCalledWith(CHANNELS.signedInSitesChanged, undefined);

      // Debounced cookie change pushes signedInSitesChanged once.
      window.webContents.send.mockClear();
      cookiesEmitter.emit("changed");
      cookiesEmitter.emit("changed");
      expect(window.webContents.send).not.toHaveBeenCalledWith(CHANNELS.signedInSitesChanged, undefined);
      jest.advanceTimersByTime(300);
      expect(window.webContents.send).toHaveBeenCalledWith(CHANNELS.signedInSitesChanged, undefined);
      expect(window.webContents.send.mock.calls.filter(([ch]) => ch === CHANNELS.signedInSitesChanged)).toHaveLength(1);

      // clearBrowsingData also pushes signedInSitesChanged immediately.
      window.webContents.send.mockClear();
      await host.clearBrowsingData();
      expect(window.webContents.send).toHaveBeenCalledWith(CHANNELS.signedInSitesChanged, undefined);

      // dispose() unregisters the cookie listener.
      host.dispose();
      window.webContents.send.mockClear();
      cookiesEmitter.emit("changed");
      jest.advanceTimersByTime(300);
      expect(window.webContents.send).not.toHaveBeenCalledWith(CHANNELS.signedInSitesChanged, undefined);
    } finally {
      jest.useRealTimers();
    }
  });
});

describe("IPC", () => {
  function startService() {
    const window = new BrowserWindow();
    const userDataDir = fs.mkdtempSync(path.join(require("os").tmpdir(), "pane-ipc-"));
    const service = createBrowserPaneService({
      ipcMain,
      session: fakeSession(),
      shell: { openExternal: jest.fn(() => Promise.resolve()) },
      userDataDir,
      savePathFor: (name) => path.join("/dl", name),
      blockedPorts: () => [BACKEND_PORT],
      devServers,
    });
    const host = service.attach(window);
    const invoke = (channel, sender, ...args) => ipcMain._handlers.get(channel)({ sender }, ...args);
    return { window, host, invoke, service };
  }
  const running = { key: "0123456789abcdef", name: "web", port: 41730, status: "ready" };
  const devServers = { list: jest.fn(() => [running]), stop: jest.fn(() => Promise.resolve(running)) };

  test("the state carries the app's dev servers, and Stop in the menu reaches the supervisor", async () => {
    const { window, invoke, service } = startService();
    expect((await invoke(CHANNELS.getState, window.webContents)).devServers).toEqual([running]);
    window.webContents.send.mockClear();
    service.publish();
    expect(window.webContents.send).toHaveBeenLastCalledWith(CHANNELS.state, expect.objectContaining({ devServers: [running] }));
    await invoke(CHANNELS.stopDevServer, window.webContents, running.key);
    expect(devServers.stop).toHaveBeenCalledWith(running.key);
    expect(() => invoke(CHANNELS.stopDevServer, { send: jest.fn() }, running.key)).toThrow(/Only the GAIA window/);
  });

  test("the app window drives the pane and gets every change pushed", async () => {
    const { window, invoke } = startService();
    const id = await invoke(CHANNELS.openTab, window.webContents, "https://a.test/");
    expect(id).toMatch(/^tab-/);
    expect(window.webContents.send).toHaveBeenLastCalledWith(
      CHANNELS.state,
      expect.objectContaining({ activeTabId: id })
    );
    const state = await invoke(CHANNELS.getState, window.webContents);
    expect(state.tabs.map((t) => t.url)).toEqual(["https://a.test/"]);
  });

  test("any other sender is refused", () => {
    const { invoke } = startService();
    const stranger = { send: jest.fn() };
    expect(() => invoke(CHANNELS.openTab, stranger, "https://a.test/")).toThrow(/Only the GAIA window/);
  });

  test("malformed arguments fail at the boundary", () => {
    const { window, invoke } = startService();
    expect(() => invoke(CHANNELS.navigate, window.webContents, "tab-1", 42)).toThrow(/url must be/);
    expect(() => invoke(CHANNELS.history, window.webContents, "tab-1", "sideways")).toThrow(/unknown history action/);
  });

  test("preload exposes exactly the service's channels", () => {
    const preload = fs.readFileSync(path.join(WEBUI, "preload.cjs"), "utf8");
    const block = preload.slice(preload.indexOf('exposeInMainWorld("gaiaBrowserPane"'));
    const used = new Set([...block.slice(0, block.indexOf("});")).matchAll(/"(pane:[a-z-]+)"/g)].map((m) => m[1]));
    expect([...used].sort()).toEqual(Object.values(CHANNELS).sort());
  });

  test("each chat's recent pages survive a restart, and a corrupt or old shared file is ignored with an error", () => {
    const dir = fs.mkdtempSync(path.join(require("os").tmpdir(), "pane-recent-"));
    const file = path.join(dir, "recent.json");
    const store = fileRecentStore(file);
    expect(store.load()).toEqual(new Map());
    const pages = new Map([
      [null, [{ url: "https://draft.test/", title: "Draft" }]],
      ["chat-a", [{ url: "https://a.test/", title: "A" }]],
    ]);
    store.save(pages);
    expect(fileRecentStore(file).load()).toEqual(pages);
    const error = jest.spyOn(console, "error").mockImplementation(() => {});
    for (const bad of ["{not json", JSON.stringify([{ url: "https://old.test/", title: "Old" }])]) {
      fs.writeFileSync(file, bad);
      error.mockClear();
      expect(store.load()).toEqual(new Map());
      expect(error).toHaveBeenCalledWith(expect.stringContaining(file));
    }
    error.mockRestore();
  });
});

describe("dev QA mode", () => {
  const exists = (p) => p === "/venv/bin/gaia";

  test("an unpackaged build with GAIA_BIN uses that backend", () => {
    expect(resolveDevQaMode({ isPackaged: false, env: { GAIA_BIN: "/venv/bin/gaia" }, exists })).toEqual({
      gaiaBin: "/venv/bin/gaia",
    });
  });

  test("a packaged build never enters it", () => {
    expect(resolveDevQaMode({ isPackaged: true, env: { GAIA_BIN: "/venv/bin/gaia" }, exists })).toBeNull();
  });

  test("without GAIA_BIN the normal install flow runs", () => {
    expect(resolveDevQaMode({ isPackaged: false, env: {}, exists })).toBeNull();
  });

  test("a GAIA_BIN that does not exist fails loudly", () => {
    expect(() => resolveDevQaMode({ isPackaged: false, env: { GAIA_BIN: "/missing/gaia" }, exists })).toThrow(
      /GAIA_BIN is set to "\/missing\/gaia", which does not exist/
    );
  });

  test("main.cjs skips the installer, pidfile and orphan cleanup in it", () => {
    const main = fs.readFileSync(path.join(WEBUI, "main.cjs"), "utf8");
    expect(main).toContain("const devQa = resolveDevQaMode({ isPackaged: app.isPackaged, env: process.env });");
    expect(main).toContain("if (!devQa) showingInstallScreen = !backendInstaller.isBackendCurrent();");
    expect(main).toContain("const gaiaCmd = devQa ? devQa.gaiaBin : backendInstaller.findGaiaBin();");
    expect(main).toContain("if (!devQa) await cleanupOrphanedBackend();");
    expect(main).toMatch(/if \(!devQa\) \{\r?\n\s+try \{\r?\n\s+const file = recordBackend\(/);
    // Seeding and the startup orphan cleanup share one dev-QA guard, before the install runs.
    const ready = main.slice(main.indexOf("app.whenReady().then("));
    const guard = ready.indexOf("if (!devQa) {");
    expect(guard).toBeGreaterThan(-1);
    const guarded = ready.slice(guard, ready.indexOf("engineInstall.run()"));
    expect(guarded).toContain("seedBundledAgents()");
    expect(guarded).toContain("await cleanupOrphanedBackend();");
  });
});

describe("no remote debugging port", () => {
  test.each(["darwin", "win32", "linux"])("no Chromium switch on %s opens one", (platform) => {
    for (const env of [{}, { GAIA_DISABLE_GPU: "1" }]) {
      const names = chromiumSwitches({ platform, env }).map(([name]) => name);
      expect(names.some((n) => /remote-debugging/.test(n))).toBe(false);
    }
  });

  test("no main-process source appends one", () => {
    const files = ["main.cjs", "preload.cjs"];
    const walk = (dir) => {
      for (const entry of fs.readdirSync(path.join(WEBUI, dir), { withFileTypes: true })) {
        const rel = path.join(dir, entry.name);
        if (entry.isDirectory()) walk(rel);
        else if (/\.c?js$/.test(entry.name)) files.push(rel);
      }
    };
    walk("services");
    const offenders = files.filter((f) => /remote-debugging/.test(fs.readFileSync(path.join(WEBUI, f), "utf8")));
    expect(offenders).toEqual([]);
  });
});
