// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The agent acting in the browser pane: trusted input at the target's point,
 * the checks before it lands, the keys it may press, the user taking over a
 * tab, private tabs, and the viewport the user picked winning over the
 * agent's. Each test asserts what reached the page (the CDP commands and
 * scripts), not only that a method ran.
 */

const fs = require("fs");
const path = require("path");
const { EventEmitter } = require("events");
const { BrowserWindow } = require("electron");

const PANE = path.resolve(__dirname, "..", "..", "src", "gaia", "apps", "webui", "services", "browser-pane");
const FIXTURES = path.resolve(__dirname, "..", "fixtures", "browser_pane", "bridge");
const { ACT_LINGER_MS, PaneHost, USER_PAUSE_MS, USER_YIELD_MAX_MS } = require(path.join(PANE, "pane-host.cjs"));
const { KEYS, frameFor, perform } = require(path.join(PANE, "input.cjs"));
const { createHandlers, devServerOrigins, parseRequest } = require(path.join(PANE, "bridge-server.cjs"));

const fixture = (name) => JSON.parse(fs.readFileSync(path.join(FIXTURES, name), "utf8"));
const CONTRACT = fs.readFileSync(path.join(PANE, "contract.d.ts"), "utf8");
const requests = fixture("requests.json");
const SEL = '[data-gaia-ref="g1e2"]';
const TARGET = { frameId: null, selector: SEL };
const POINT = { x: 120, y: 48, tag: "button", type: "submit", editable: false };
// The form page and its frames are served by the chat's own dev server on port 5000.
const APP = devServerOrigins(5000);
const PAY_SITE = "https://pay.example";

function makeHost() {
  const ses = new EventEmitter();
  ses.cookies = { get: jest.fn(() => Promise.resolve([])) };
  const cdps = [];
  const host = new PaneHost({
    window: new BrowserWindow(),
    session: ses,
    publish: jest.fn(),
    blockedPorts: () => [],
    recentStore: { load: () => new Map(), save: () => {} },
    goneChats: new Set(),
    onToggleRequest: jest.fn(),
    onShowRequest: jest.fn(),
    openExternal: jest.fn(),
    createCdp: (wcArg) => {
      const cdp = { send: jest.fn(() => Promise.resolve({})), onNavigationStarted: jest.fn(), logs: jest.fn(), screenshot: jest.fn(), landingOrigin: jest.fn((_x, _y) => Promise.resolve(wcArg._landsIn || new URL(wcArg.getURL()).origin)), shownUnapprovedSites: jest.fn(() => Promise.resolve(wcArg._shownSites || [])), };
      cdps.push(cdp);
      return cdp;
    },
  });
  host.setView("chat-1", false);
  host.openTab("http://127.0.0.1:5000/form.html");
  const tab = host.tabs.get(host.activeTabId);
  const wc = tab.view.webContents;
  return { host, tab, wc, cdp: cdps[0] };
}

/** The page answers the actionability probe with `probe`, and every other script with true. */
function pageSays(wc, probe) {
  wc.mainFrame.executeJavaScript.mockImplementation((code) =>
    Promise.resolve(code.includes("scrollIntoView") ? probe : code.includes("options") ? { chosen: "Pro" } : true)
  );
}

const inputSent = (cdp) => cdp.send.mock.calls.filter(([method]) => method.startsWith("Input."));

test("a page that closes itself takes its tab with it, and the next page opens in a working one", () => {
  const { host, tab, wc } = makeHost();
  Object.defineProperty(tab.view, "webContents", { value: undefined });
  wc.emit("destroyed");
  expect(host.tabs.has(tab.state.id)).toBe(false);
  expect(host.activeTabId).not.toBe(tab.state.id);
  host.navigate(host.activeTabId, "http://127.0.0.1:5000/next.html");
  expect(host.tabs.get(host.activeTabId).view.webContents.loadURL).toHaveBeenCalledWith("http://127.0.0.1:5000/next.html");
});

describe("agent pointer", () => {
  // The press guard also reads the page. Change the target when the pointer
  // actually starts moving, regardless of how many scripts ran beforehand.
  function changeDuringPreview(wc, cdp, before, after) {
    pageSays(wc, before);
    cdp.pointer = {
      command: jest.fn(async (op) => {
        if (op === "move") pageSays(wc, after);
        return 0;
      }),
    };
  }

  test("moving targets cancel input before dispatch", async () => {
    const { host, wc, cdp } = makeHost();
    changeDuringPreview(wc, cdp, POINT, { ...POINT, x: 201 });
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).rejects.toThrow(/moved/);
    expect(inputSent(cdp)).toEqual([]);
    expect(cdp.pointer.command.mock.calls).toEqual([["move", 120, 48, "Click"], ["hide"]]);
  });

  // The page posts its own updates even when nobody is using it.
  function watchedButton() {
    const { host, wc, cdp } = makeHost();
    const site = "http://127.0.0.1:5000";
    const button = { id: "next", site: "127.0.0.1", label: "Next", submits: false, shown: "Page one" };
    pageSays(wc, POINT);
    const look = jest.spyOn(host.presses, "look").mockResolvedValue(button);
    const events = new EventEmitter();
    cdp.onPageEvent = events.on.bind(events);
    host.presses.watch(cdp);
    const poll = (requestId) => {
      events.emit("Network.requestWillBeSent", {
        requestId, type: "Fetch", documentURL: site, request: { method: "POST", url: site + "/seen", postData: "here" },
      });
      events.emit("Network.responseReceived", { requestId, response: { status: 200 } });
    };
    const click = () => host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    return { cdp, button, look, poll, click };
  }

  test("a page update during pointer travel is not attributed to the upcoming click", async () => {
    const { click, cdp, poll } = watchedButton();
    cdp.pointer = { command: jest.fn(async (op) => {
      if (op === "move") poll("during-preview");
      return 0;
    }) };
    const reply = await click();
    expect(inputSent(cdp)).toHaveLength(3);
    expect(reply.pressed).toBeUndefined();
    expect(reply.after).toBeUndefined();
    await expect(click()).resolves.toEqual(expect.any(Object));
  });

  test("a recurring page update recognized while settling leaves no stale press warning", async () => {
    const { click, cdp, poll, look, button } = watchedButton();
    poll("before");
    cdp.send.mockImplementation(async (_method, params) => {
      if (params?.type === "mousePressed") poll("during");
      return {};
    });
    look.mockResolvedValueOnce(button).mockImplementationOnce(async () => {
      poll("again");
      return button;
    });
    const reply = await click();
    expect(inputSent(cdp)).toHaveLength(3);
    expect(reply.pressed).toBeUndefined();
    expect(reply.after).toBeUndefined();
  });

  test("a real request at mouse down still stops a duplicate click after a preview", async () => {
    const { click, cdp, poll } = watchedButton();
    cdp.pointer = { command: jest.fn().mockResolvedValue(0) };
    cdp.send.mockImplementation(async (_method, params) => {
      if (params?.type === "mousePressed") poll("from-click");
      return {};
    });
    expect((await click()).pressed).toEqual([expect.stringContaining("once this turn")]);
    await expect(click()).rejects.toMatchObject({ code: "already_sent" });
    expect(inputSent(cdp)).toHaveLength(3);
  });

  test("mouse movement during the glide hands control back before a click", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    cdp.pointer = { command: jest.fn(async op => {
      if (op === "move") wc.emit("input-event", {}, { type: "mouseMove" });
      return 0;
    }) };
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).rejects.toThrow(/took over/);
    expect(inputSent(cdp)).toEqual([]);
  });

  test.each([
    ["a stationary hover", { type: "mouseMove" }, { x: -240, y: 40 }, false],
    ["a real movement", { type: "mouseMove" }, { x: -239, y: 40 }, true],
    ["a relative movement", { type: "mouseMove", movementY: 1 }, { x: -240, y: 40 }, true],
    ["a drag", { type: "mouseMove", modifiers: ["leftButtonDown"] }, { x: -240, y: 40 }, true],
    ["a button press", { type: "mouseDown" }, { x: -240, y: 40 }, true],
    ["a wheel event", { type: "mouseWheel" }, { x: -240, y: 40 }, true],
    ["a key press", { type: "rawKeyDown" }, { x: -240, y: 40 }, true],
    ["a missing point", { type: "mouseMove" }, null, true],
  ])("the pointer preview distinguishes %s from a handoff", async (_label, event, point, stop) => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    const sample = jest.fn().mockReturnValueOnce({ x: -240, y: 40 }).mockReturnValue(point);
    host.deps.cursorPoint = sample;
    cdp.pointer = { command: jest.fn(async op => {
      if (op === "move") wc.emit("input-event", {}, event);
      return 0;
    }) };
    const action = host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    if (stop) await expect(action).rejects.toThrow(/took over/);
    else await expect(action).resolves.toEqual(expect.any(Object));
    expect(inputSent(cdp)).toHaveLength(stop ? 0 : 3);
    expect(host.shownTab().previewPoint).toBeNull();
    expect(sample.mock.calls.length).toBeLessThanOrEqual(2);
  });

  test("uses fixed labels, then pulses only after the click", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, { ...POINT, name: "Date grid" });
    cdp.pointer = { command: jest.fn().mockResolvedValue(0) };
    await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    expect(cdp.pointer.command.mock.calls).toEqual([["move", 120, 48, "Open date grid"], ["pulse"]]);
    expect(inputSent(cdp)).toHaveLength(3);
  });

  test("pulses once for a dispatched press even when the page reports a miss", async () => {
    const { host, wc, cdp } = makeHost();
    cdp.pointer = { command: jest.fn().mockResolvedValue(0) };
    wc.mainFrame.executeJavaScript.mockImplementation((code) =>
      Promise.resolve(code.includes("scrollIntoView") ? POINT : code.includes("typeof window[key]") ? false : true)
    );
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).rejects.toMatchObject({
      code: "not_actionable",
    });
    expect(inputSent(cdp)).toHaveLength(3);
    expect(cdp.pointer.command.mock.calls.filter(([op]) => op === "pulse")).toHaveLength(1);
  });

  test("a replaced label at the same coordinates cancels the click without displaying page text", async () => {
    const { host, wc, cdp } = makeHost();
    changeDuringPreview(wc, cdp, { ...POINT, name: "First" }, { ...POINT, name: "Second" });
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).rejects.toThrow(/moved/);
    expect(cdp.pointer.command.mock.calls).toEqual([["move", 120, 48, "Click"], ["hide"]]);
    expect(inputSent(cdp)).toEqual([]);
  });
});

describe("trusted input", () => {
  test("a click is a real mouse press and release at the element's centre", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    const reply = await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    expect(inputSent(cdp)).toEqual([
      ["Input.dispatchMouseEvent", { type: "mouseMoved", x: 120, y: 48 }],
      ["Input.dispatchMouseEvent", { type: "mousePressed", x: 120, y: 48, button: "left", buttons: 1, clickCount: 1 }],
      ["Input.dispatchMouseEvent", { type: "mouseReleased", x: 120, y: 48, button: "left", buttons: 0, clickCount: 1 }],
    ]);
    expect(wc.mainFrame.executeJavaScript.mock.calls[0][0]).toContain(JSON.stringify(SEL));
    expect(reply).toMatchObject({ tabId: host.activeTabId, url: "http://127.0.0.1:5000/form.html" });
  });

  test("a click that leads to an address the pane refuses says so; a refused pop-up the page tried does not", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    const onPress = (then) => cdp.send.mockImplementation((_method, p) => {
      if (p && p.type === "mouseReleased") then();
      return Promise.resolve({});
    });
    const event = { url: "file:///C:/notes.html", preventDefault: jest.fn() };
    onPress(() => wc.emit("will-navigate", event));
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).resolves.toMatchObject({
      after: [expect.stringMatching(/stayed where it was.*only http and https pages/)],
    });
    expect(event.preventDefault).toHaveBeenCalled();
    onPress(() => {
      wc.windowOpenHandler({ url: "http://127.0.0.1:5000/one" });
      wc.windowOpenHandler({ url: "http://127.0.0.1:5000/two" });
    });
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).resolves.toBeTruthy();
  });

  test("a pop-up to a refused address leaves a notice without invalidating the click", async () => {
    const { host, tab, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    const url = "file:///C:/notes.html";
    cdp.send.mockImplementation(async (_method, params) => {
      if (params?.type === "mouseReleased") expect(wc.windowOpenHandler({ url })).toEqual({ action: "deny" });
      return {};
    });
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).resolves.toMatchObject({ tabId: tab.state.id });
    expect(tab.state.notice).toMatchObject({ kind: "blocked", url });
  });

  test("the page is watched for the press before it is sent, and asked after the release", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    const calls = wc.mainFrame.executeJavaScript.mock;
    const armAt = calls.calls.findIndex(([code]) => code.includes('addEventListener("pointerdown"'));
    const askAt = calls.calls.findIndex(([code]) => code.includes("typeof window[key]"));
    const sends = cdp.send.mock;
    const pressAt = sends.calls.findIndex(([m, p]) => m === "Input.dispatchMouseEvent" && p.type === "mousePressed");
    const releaseAt = sends.calls.findIndex(([m, p]) => m === "Input.dispatchMouseEvent" && p.type === "mouseReleased");
    expect(armAt).toBeGreaterThanOrEqual(0);
    expect(calls.invocationCallOrder[armAt]).toBeLessThan(sends.invocationCallOrder[pressAt]);
    expect(calls.invocationCallOrder[askAt]).toBeGreaterThan(sends.invocationCallOrder[releaseAt]);
  });

  const pageNeverSeesThePress = (wc) =>
    wc.mainFrame.executeJavaScript.mockImplementation((code) =>
      Promise.resolve(code.includes("scrollIntoView") ? POINT : code.includes("typeof window[key]") ? false : true)
    );

  test("a click the page never sees in an open window fails, naming a covered element, and may be retried", async () => {
    const { host, wc, cdp } = makeHost();
    pageNeverSeesThePress(wc);
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).rejects.toMatchObject({
      code: "not_actionable",
      message: expect.stringMatching(/observe the page again, close anything covering the element/),
    });
    expect(host.listTabs("chat-1")).not.toHaveProperty("windowNeeded");
    cdp.send.mockClear();
    pageSays(wc, POINT);
    await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    expect(inputSent(cdp)).toHaveLength(3);
  });

  test.each([
    ["in the tray", (win) => win.hide(), (win) => win.show()],
    ["minimized", (win) => win.minimize(), (win) => win.restore()],
  ])("a click the page never sees while the window is %s stops clicks and typing until it is opened", async (_where, hide, open) => {
    const { host, wc, cdp } = makeHost();
    hide(host.window);
    pageNeverSeesThePress(wc);
    const stopped = { code: "window_hidden", message: expect.stringMatching(/open the GAIA window[\s\S]*Don't try again until/) };
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).rejects.toMatchObject(stopped);
    expect(host.listTabs("chat-1")).toMatchObject({ windowNeeded: true });

    cdp.send.mockClear();
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).rejects.toMatchObject(stopped);
    await expect(host.agentAct("chat-1", null, { kind: "fill", text: "a", pressEnter: false }, TARGET, APP)).rejects.toMatchObject(stopped);
    expect(inputSent(cdp)).toEqual([]);

    // Opened once is enough, even if it is hidden again before the next click.
    open(host.window);
    hide(host.window);
    expect(host.listTabs("chat-1")).not.toHaveProperty("windowNeeded");
    pageSays(wc, POINT);
    await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    expect(inputSent(cdp)).toHaveLength(3);
  });

  test.each([
    ["never laid out", false, "window_hidden"],
    ["laid out", true, "not_actionable"],
  ])("with the window minimized, an unseen element on a page %s", async (_page, hasRoom, code) => {
    const { host, wc, cdp } = makeHost();
    host.window.minimize();
    wc.mainFrame.executeJavaScript.mockImplementation((js) =>
      Promise.resolve(js.includes("scrollIntoView") ? { fail: "hidden" } : js.includes("innerWidth * innerHeight") ? hasRoom : true)
    );
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).rejects.toMatchObject({ code });
    expect(Boolean(host.listTabs("chat-1").windowNeeded)).toBe(code === "window_hidden");
    expect(inputSent(cdp)).toEqual([]);
  });

  test("a hidden window alone doesn't stop a click the page does get", async () => {
    const { host, wc } = makeHost();
    host.window.hide();
    pageSays(wc, POINT);
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).resolves.toMatchObject({ tabId: host.activeTabId });
  });

  test("a click that navigates the page away still counts as landed", async () => {
    const { host, wc } = makeHost();
    wc.mainFrame.executeJavaScript.mockImplementation((code) =>
      code.includes("typeof window[key]")
        ? Promise.reject(new Error("Render frame was disposed before WebFrameMain could be accessed"))
        : Promise.resolve(code.includes("scrollIntoView") ? POINT : true)
    );
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).resolves.toMatchObject({ tabId: host.activeTabId });
  });

  test("typing clicks into the field, selects what it held, and inserts the text", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, { ...POINT, tag: "input", type: "email" });
    await host.agentAct("chat-1", null, { kind: "fill", text: "ada@example.com", pressEnter: true }, TARGET, APP);
    const sent = inputSent(cdp).map(([m, p]) => `${m}:${p.type || p.text}`);
    expect(sent).toEqual([
      "Input.dispatchMouseEvent:mouseMoved",
      "Input.dispatchMouseEvent:mousePressed",
      "Input.dispatchMouseEvent:mouseReleased",
      "Input.insertText:ada@example.com",
      "Input.dispatchKeyEvent:keyDown",
      "Input.dispatchKeyEvent:keyUp",
    ]);
    expect(wc.mainFrame.executeJavaScript.mock.calls.some(([code]) => code.includes("el.select()"))).toBe(true);
  });

  test("a dropdown option is picked by its label, with no mouse events", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, { ...POINT, tag: "select", type: "" });
    await host.agentAct("chat-1", null, { kind: "fill", text: "Pro", pressEnter: false }, TARGET, APP);
    expect(inputSent(cdp)).toEqual([]);
    expect(wc.mainFrame.executeJavaScript.mock.calls.some(([code]) => code.includes('"Pro"'))).toBe(true);
  });

  test("a key press with no target goes to whatever has focus", async () => {
    const { host, wc, cdp } = makeHost();
    await host.agentAct("chat-1", null, { kind: "press", key: "Escape" }, null, APP);
    expect(wc.mainFrame.executeJavaScript).not.toHaveBeenCalled();
    expect(inputSent(cdp)).toEqual([
      ["Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27 }],
      ["Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27 }],
    ]);
  });

  test("the strip says GAIA is using the tab, and the pane is shown", async () => {
    const { host, tab, wc } = makeHost();
    pageSays(wc, POINT);
    await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    expect(tab.state.agentActing).toBe(true);
    expect(host.deps.onShowRequest).toHaveBeenCalled();
  });

  test("the live cursor lingers after agentAct and hides when ACT_LINGER_MS elapses or control switches", async () => {
    jest.useFakeTimers();
    try {
      const { host, tab, wc } = makeHost();
      tab.cursor.glideMs = 0;
      tab.cursor.pulseMs = 0;
      jest.spyOn(host, "settle").mockResolvedValue(undefined);
      const hideSpy = jest.spyOn(tab.cursor, "hide").mockResolvedValue(undefined);
      pageSays(wc, POINT);

      await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
      expect(tab.state.agentActing).toBe(true);
      expect(hideSpy).not.toHaveBeenCalled();

      jest.advanceTimersByTime(ACT_LINGER_MS - 1);
      expect(hideSpy).not.toHaveBeenCalled();

      jest.advanceTimersByTime(1);
      expect(tab.state.agentActing).toBe(false);
      expect(hideSpy).toHaveBeenCalledWith({ immediate: false });

      hideSpy.mockClear();
      await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
      expect(hideSpy).not.toHaveBeenCalled();

      host.setControl(tab.state.id, "user");
      expect(hideSpy).toHaveBeenCalledWith({ immediate: true });

      hideSpy.mockClear();
      host.setControl(tab.state.id, "shared");
      await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
      expect(hideSpy).not.toHaveBeenCalled();

      host.setControl(tab.state.id, "private");
      expect(hideSpy).toHaveBeenCalledWith({ immediate: true });
    } finally {
      jest.useRealTimers();
    }
  });

  test("scroll moves the cursor to viewport center and scrolls the page by deltaY", async () => {
    const { host, tab, wc } = makeHost();
    const moveTo = jest.spyOn(tab.cursor, "moveTo").mockResolvedValue(undefined);
    wc.mainFrame.executeJavaScript.mockImplementation((code) =>
      Promise.resolve(code.includes("innerWidth") ? { x: 400, y: 300 } : true)
    );

    const reply = await host.agentAct("chat-1", null, { kind: "scroll", deltaY: 420 }, null, APP);
    expect(reply).toMatchObject({ tabId: host.activeTabId, url: "http://127.0.0.1:5000/form.html" });
    expect(moveTo).toHaveBeenCalledWith(400, 300, { label: "Scrolling", showRing: false, eyes: "tool", mode: "scroll" });
    const scrollCall = wc.mainFrame.executeJavaScript.mock.calls.find(([code]) => code.includes("window.scrollBy"));
    expect(scrollCall).toBeTruthy();
    expect(scrollCall[0]).toContain("(420)");
  });

  test("scroll with negative deltaY scrolls upward and falls back to CDP mouseWheel when no frame is given", async () => {
    const send = jest.fn(() => Promise.resolve({}));
    const cursor = { moveTo: jest.fn(() => Promise.resolve()), pulse: jest.fn(), hide: jest.fn() };
    await perform({
      ctx: { send, exec: jest.fn(), cursor },
      action: { kind: "scroll", deltaY: -300 },
      frame: null,
      selector: null,
    });
    expect(cursor.moveTo).toHaveBeenCalledWith(512, 384, { label: "Scrolling", showRing: false, eyes: "tool", mode: "scroll" });
    expect(send).toHaveBeenCalledWith("Input.dispatchMouseEvent", {
      type: "mouseWheel",
      x: 512,
      y: 384,
      deltaX: 0,
      deltaY: -300,
    });
  });
});

describe("a press belongs to its own turn", () => {
  const url = "https://shop.example/checkout";
  const checkout = "https://purchase.example/buy";
  const metrics = "https://shop.example/metrics";

  function shop(host, chat) {
    const cdp = new EventEmitter();
    cdp.onPageEvent = cdp.on;
    host.presses.watch(cdp);
    const form = { id: "order", site: "shop.example", label: "Place order", submits: true, shown: "Basket" };
    const frame = { executeJavaScript: async () => ({ ...form }) };
    const send = (requestId, destination = url, type = "Fetch") => cdp.emit("Network.requestWillBeSent", {
      requestId, type, documentURL: url, request: { method: "POST", url: destination, postData: "item=tea" },
    });
    const order = async (destination = url) => {
      const press = await host.presses.check(chat, frame, "#order", { kind: "click" });
      host.presses.start(cdp, press);
      send("order", destination);
      return press;
    };
    const answer = (requestId, status) => cdp.emit("Network.responseReceived", { requestId, response: { status } });
    const fail = (errorText) => cdp.emit("Network.loadingFailed", { requestId: "order", errorText });
    return { order, send, answer, fail, form };
  }

  test("a failed local write cannot override a successful order on another site", async () => {
    const { host } = makeHost();
    const page = shop(host, "chat-1");
    await page.order(checkout);
    page.answer("order", 200);
    page.send("log", metrics);
    page.answer("log", 500);
    await expect(page.order(checkout)).rejects.toMatchObject({ code: "already_sent" });
    expect(host.presses.lines("chat-1", url)).toEqual([expect.stringContaining("the site answered")]);
  });

  test("a local response does not finish a pending order on another site", async () => {
    const { host } = makeHost();
    const page = shop(host, "chat-1");
    await page.order(checkout);
    page.send("log", metrics);
    page.answer("log", 200);
    page.form.shown = "Processing";
    await expect(page.order(checkout)).rejects.toMatchObject({ code: "already_sent" });
    expect(host.presses.lines("chat-1", url)).toEqual([expect.stringContaining("hasn't answered")]);
    page.answer("order", 200);
    page.form.shown = "Different basket";
    await page.order(checkout);
  });

  test.each([url, checkout])("a clear error at %s still allows a retry despite polling and beacons", async (destination) => {
    const { host } = makeHost();
    const page = shop(host, "chat-1");
    page.send("poll1", metrics);
    page.send("poll2", metrics);
    await page.order(destination);
    page.send("poll3", metrics);
    page.send("beacon", "https://stats.example/seen", "Ping");
    page.answer("order", 500);
    expect(host.presses.lines("chat-1", url)).toEqual([expect.stringContaining("it failed")]);
    await page.order(destination);
    await expect(page.order(destination)).rejects.toMatchObject({ code: "already_sent" });
  });

  test.each(["net::ERR_BLOCKED_BY_RESPONSE", "net::ERR_BLOCKED_BY_ORB"])("a blocked reply (%s) still guards the order", async (error) => {
    const { host } = makeHost();
    const page = shop(host, "chat-1");
    await page.order();
    page.fail(error);
    await expect(page.order()).rejects.toMatchObject({ code: "already_sent" });
  });

  test("a refused connection never reached the shop and can be retried", async () => {
    const { host } = makeHost();
    const page = shop(host, "chat-1");
    await page.order();
    page.fail("net::ERR_CONNECTION_REFUSED");
    await page.order();
    await expect(page.order()).rejects.toMatchObject({ code: "already_sent" });
  });

  test("turn end clears only the hidden chat's presses without acting on its tabs", async () => {
    const { host } = makeHost();
    const handlers = createHandlers({ getHost: () => host, devServers: { list: () => [] }, appVersion: "x" });
    const one = shop(host, "chat-1");
    const two = shop(host, "chat-2");
    await one.order();
    host.setView("chat-2", false);
    await two.order();
    const hidden = { sessionId: "chat-1", tabId: null, allowedOrigins: [] };
    await expect(handlers.dialog({ ...hidden, op: "get" })).rejects.toMatchObject({ code: "not_in_desktop" });
    await expect(handlers.dialog({ ...hidden, op: "answer", accept: false })).rejects.toMatchObject({ code: "not_in_desktop" });
    await expect(handlers.act(hidden)).rejects.toMatchObject({ code: "not_in_desktop" });
    expect(host.presses.lines("chat-1", url)).toHaveLength(1);
    const dialogs = jest.spyOn(host, "releaseDialogs");
    await expect(handlers.dialog({ sessionId: "chat-1", op: "release" })).resolves.toEqual({ dismissed: 0 });
    expect(dialogs).not.toHaveBeenCalled();
    await expect(two.order()).rejects.toMatchObject({ code: "already_sent" });
    host.setView("chat-1", false);
    await one.order();
    await expect(one.order()).rejects.toMatchObject({ code: "already_sent" });
  });

  test("a late request or popup cannot put a finished turn back", async () => {
    const { host } = makeHost();
    const first = shop(host, "chat-1");
    const old = await first.order();
    host.endTurn("chat-1");
    first.send("late");
    expect(host.presses.lines("chat-1", url)).toEqual([]);
    const second = shop(host, "chat-1");
    await second.order();
    host.presses.opened(old, [url]);
    expect(host.presses.lines("chat-1", url)).toEqual([expect.stringContaining("once this turn")]);
    await expect(second.order()).rejects.toMatchObject({ code: "already_sent" });
  });

  test.each([
    ["the turn ends", (host) => host.endTurn("chat-1"), "not_actionable"],
    ["the chat changes", (host) => host.setView("chat-2", false), "not_in_desktop"],
    ["the active tab changes", (host) => host.openTab("http://127.0.0.1:5000/other"), "not_actionable"],
    ["the user pauses", (host, id) => host.setControl(id, "user"), "user_active"],
    ["the tab goes private", (host, id) => host.setControl(id, "private"), "private_tab"],
  ])("no input lands when %s during the press check", async (_name, interrupt, code) => {
    const { host, wc, tab, cdp } = makeHost();
    pageSays(wc, POINT);
    wc.mainFrame.executeJavaScript.mockImplementationOnce(async () => {
      interrupt(host, tab.state.id);
      return { id: "order", site: "127.0.0.1", label: "Place order", submits: true, shown: "Basket" };
    });
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).rejects.toMatchObject({ code });
    expect(inputSent(cdp)).toHaveLength(0);
  });

  test.each([
    { kind: "click" },
    { kind: "fill", text: "Ada", pressEnter: true },
    { kind: "press", key: "Enter" },
  ])("a slow press check refuses $kind before any input", async (action) => {
    jest.useFakeTimers();
    try {
      const { host, wc, cdp } = makeHost();
      wc.mainFrame.executeJavaScript.mockImplementationOnce(() => new Promise(() => {}));
      const target = action.kind === "press" ? null : TARGET;
      const refused = expect(host.agentAct("chat-1", null, action, target, APP)).rejects.toMatchObject({
        code: "timeout", data: { beforeInput: true },
      });
      await Promise.all([refused, jest.advanceTimersByTimeAsync(6000)]);
      expect(inputSent(cdp)).toHaveLength(0);
    } finally {
      jest.useRealTimers();
    }
  });

  test.each(["chat-1", "chat-2"])("background traffic in another tab of %s cannot erase the original order", async (chat) => {
    const { host } = makeHost();
    const first = shop(host, "chat-1");
    const other = shop(host, chat);
    await first.order();
    other.send("poll1");
    other.send("poll2");
    await expect(first.order()).rejects.toMatchObject({ code: "already_sent" });
  });
});

describe("a step the page already got never comes back as a failure", () => {
  const STRANGER = "https://shop.example";
  const CLICK = { kind: "click" };
  const TEXT = { kind: "fill", text: "Ada", pressEnter: true };
  const presses = (cdp) => cdp.send.mock.calls.filter(([, p]) => p && (p.type === "mousePressed" || p.type === "keyDown")).length;

  /** Runs `then` once the page has been sent `type`. */
  const onInput = (cdp, type, then) =>
    cdp.send.mockImplementation((_method, p) => (p && p.type === type ? Promise.resolve(then()).then(() => ({})) : Promise.resolve({})));

  test.each([
    ["opens a tab on another site", ({ wc }) => wc.windowOpenHandler({ url: `${STRANGER}/secret?x=1` }), /opened a new tab \(tab-2\) on https:\/\/shop\.example, which the user hasn't approved.*switch_to="tab-2", then browser_snapshot, which asks the user first/],
    ["opens a tab on its own site", ({ wc }) => wc.windowOpenHandler({ url: "http://127.0.0.1:5000/two" }), /opened a new tab \(tab-2\) on http:\/\/127\.0\.0\.1:5000\. GAIA is still on the tab/],
    ["tries to leave for another site", ({ wc }) => wc.emit("will-navigate", { url: `${STRANGER}/pay?id=7`, preventDefault() {} }), /tried to go to https:\/\/shop\.example, which the user hasn't approved/],
    ["lands on another site", ({ wc }) => { wc.getURL = () => `${STRANGER}/secret`; wc.getTitle = () => "secret"; }, /page is now on https:\/\/shop\.example, which the user hasn't approved/],
    ["closes its tab", ({ wc }) => { wc.isDestroyed = () => true; wc.getURL = wc.getTitle = () => { throw new Error("Object has been destroyed"); }; }, /tab closed/],
    ["crashes", ({ wc }) => { wc.isCrashed = () => true; throw new Error("Target crashed"); }, /page stopped working/],
    ["breaks the check afterwards", ({ host }) => { host.settle = () => Promise.reject(new Error("secret internals")); }, /could not check the page afterwards/],
  ])("the click ran, then the page %s", async (_name, then, says) => {
    const made = makeHost();
    const { host, tab, wc, cdp } = made;
    pageSays(wc, POINT);
    onInput(cdp, "mouseReleased", () => then(made));
    const reply = await host.agentAct("chat-1", null, CLICK, TARGET, APP);
    expect(presses(cdp)).toBe(1);
    expect(reply.after).toEqual([expect.stringMatching(says)]);
    expect(JSON.stringify(reply)).not.toContain("secret");
    expect(reply).not.toHaveProperty("did");
    expect(host.listTabs("chat-1").activeTabId).toBe(tab.state.id);
  });

  test("the reply has the shape the clients read", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    onInput(cdp, "mouseReleased", () => wc.emit("will-navigate", { url: `${STRANGER}/pay?id=7`, preventDefault() {} }));
    const { title: _title, ...reply } = await host.agentAct("chat-1", null, CLICK, TARGET, APP);
    const { title: _shown, ...wire } = fixture("act_after.json");
    expect(reply).toEqual(wire);
  });

  test("the tab was approved but went on to another site", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    onInput(cdp, "mouseReleased", () => {
      wc.windowOpenHandler({ url: "http://127.0.0.1:5000/out" });
      const popup = [...host.tabs.values()].at(-1).view.webContents;
      popup.getURL = () => `${STRANGER}/secret`;
    });
    const reply = await host.agentAct("chat-1", null, CLICK, TARGET, APP);
    expect(reply.after).toEqual([expect.stringMatching(/on https:\/\/shop\.example, which the user hasn't approved/)]);
  });

  test("a tab the person opens with their own click still comes forward", async () => {
    const { host, tab, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    await host.agentAct("chat-1", null, CLICK, TARGET, APP);
    expect(presses(cdp)).toBe(1);
    tab.agentEchoUntil = 0;
    tab.pendingAgentEchoes = [];
    await new Promise((resolve) => setTimeout(resolve, 5));
    wc.emit("input-event", {}, { type: "mouseDown", x: 1, y: 1 });
    wc.windowOpenHandler({ url: `${STRANGER}/mine` });
    expect(host.activeTabId).not.toBe(tab.state.id);
  });

  test("a mouse move that finishes after timeout cannot record a gesture or start watching a press", async () => {
    jest.useFakeTimers();
    try {
      const { host, wc, cdp, tab } = makeHost();
      pageSays(wc, POINT);
      jest.spyOn(host.presses, "look").mockResolvedValue({ id: "button", label: "Next", site: "127.0.0.1", shown: "First" });
      const start = jest.spyOn(host.presses, "start");
      let release;
      onInput(cdp, "mouseMoved", () => new Promise((resolve) => { release = resolve; }));
      const stopped = expect(host.agentAct("chat-1", null, CLICK, TARGET, APP)).rejects.toMatchObject({ code: "timeout" });
      await Promise.all([stopped, jest.advanceTimersByTimeAsync(20000)]);
      release();
      await jest.advanceTimersByTimeAsync(1000);
      expect(start).not.toHaveBeenCalled();
      expect(tab.agentGestureAt).toBe(0);
      expect(tab.pendingAgentEchoes || []).toHaveLength(0);
      expect(inputSent(cdp).map(([, p]) => p.type)).toEqual(["mouseMoved"]);
    } finally {
      jest.useRealTimers();
    }
  });

  test("a preview that finishes after timeout never takes the tab back", async () => {
    jest.useFakeTimers();
    try {
      const { host, wc, cdp, tab } = makeHost();
      pageSays(wc, POINT);
      let release;
      cdp.pointer = { command: jest.fn(() => new Promise((resolve) => { release = resolve; })) };
      const stopped = expect(host.agentAct("chat-1", null, CLICK, TARGET, APP)).rejects.toMatchObject({ code: "timeout" });
      await Promise.all([stopped, jest.advanceTimersByTimeAsync(20000)]);
      expect(tab.previewing).toBe(false);
      release(0);
      await jest.advanceTimersByTimeAsync(1000);
      expect(tab.dispatching).toBe(false);
      expect(inputSent(cdp)).toEqual([]);
    } finally {
      jest.useRealTimers();
    }
  });

  test("a stalled mouse press is not reported as a completed click", async () => {
    jest.useFakeTimers();
    try {
      const { host, wc, cdp } = makeHost();
      pageSays(wc, POINT);
      let release;
      onInput(cdp, "mousePressed", () => new Promise((resolve) => { release = resolve; }));
      const acting = host.agentAct("chat-1", null, CLICK, TARGET, APP);
      await jest.advanceTimersByTimeAsync(20000);
      const reply = await acting;
      expect(reply.did).toMatch(/without a release.*may not have counted/);
      release();
      await jest.advanceTimersByTimeAsync(1000);
      expect(inputSent(cdp).map(([, p]) => p.type)).toEqual(["mouseMoved", "mousePressed"]);
    } finally {
      jest.useRealTimers();
    }
  });

  // Every step, at every point it can break, in each way it can break. The gaiacpp and Python clients read the same table.
  describe.each(fixture("step_outcomes.json").map((row) => [`${row.step}, broken at ${row.breaks_at}`, row]))("%s", (_name, row) => {
    const STEPS = {
      click: [CLICK],
      type: [{ kind: "fill", text: "Ada", pressEnter: false }, { tag: "input", type: "text" }],
      "type and press Enter": [TEXT, { tag: "input", type: "text" }],
      "choose an option": [{ kind: "fill", text: "Pro", pressEnter: false }, { tag: "select" }],
      "press a key": [{ kind: "press", key: "Enter" }, { tag: "input", type: "text" }],
      upload: [{ kind: "upload", files: [__filename] }],
      scroll: [{ kind: "scroll", deltaY: 300 }],
    };
    const [action, looks = {}] = STEPS[row.step];

    beforeEach(() => jest.useFakeTimers());
    afterEach(() => jest.useRealTimers());

    // Waiting for the page to settle has its own time limit, so there it can only break.
    test.each(row.breaks_at === "settle" ? ["breaks"] : ["freezes", "breaks", "shows a box"])("the page %s", async (how) => {
      const { host, tab, wc, cdp } = makeHost();
      const breakNow = () => {
        if (how === "breaks") return Promise.reject(new Error("detached"));
        if (how === "shows a box") {
          host.openDialog(tab, { type: "confirm", message: "Sure?", defaultText: "", url: "http://127.0.0.1:5000/form.html" }, () => {});
        }
        return hang();
      };
      const at = (point, then) => (point === row.breaks_at ? breakNow() : Promise.resolve(then));
      wc.mainFrame.focused = true;
      wc.focusedFrame = wc.mainFrame;
      wc.mainFrame.executeJavaScript.mockImplementation((code) => {
        if (code.includes("isFile")) return Promise.resolve({ found: true, isFile: false });
        if (code.includes("scrollIntoView")) return Promise.resolve({ ...POINT, ...looks });
        if (code.includes("options")) return at("choosing", { chosen: "Pro" });
        return Promise.resolve(true);
      });
      let openPicker = () => {};
      cdp.onPageEvent = (_method, fn) => { openPicker = fn; return () => {}; };
      const sent = [];
      cdp.send.mockImplementation((method, p) => {
        const point = (p && p.type) || method.split(".")[1];
        if (method.startsWith("Input.") || point === "setFileInputFiles") sent.push(point);
        if (method === "Page.getFrameTree") return Promise.resolve({ frameTree: { frame: { id: "f", securityOrigin: "http://127.0.0.1:5000", url: "http://127.0.0.1:5000/form.html" } } });
        if (point === "mouseReleased" && action.kind === "upload") {
          if (row.breaks_at === "file picker") return Promise.resolve(how === "breaks" ? openPicker({ mode: "selectSingle" }) : how === "freezes" ? {} : void breakNow());
          openPicker({ mode: "selectSingle", backendNodeId: 7, frameId: "f" });
        }
        return at(point, {});
      });
      if (row.breaks_at === "settle") host.settle = breakNow;

      const acting = host.agentAct("chat-1", null, action, action.kind === "scroll" ? null : TARGET, APP).then((reply) => ({ reply }), (error) => ({ error }));
      await jest.advanceTimersByTimeAsync(30000);
      const { reply, error } = await acting;

      const got = sent.length;
      if (row.sent === "nothing") expect(error).toBeInstanceOf(Error);
      else {
        expect(error).toBeUndefined();
        expect(reply.did).toBe(row.did);
        // All of it was sent, and the page never confirmed the last part.
        expect(Boolean(reply.uncertain)).toBe(row.sent === "all" && row.breaks_at !== "settle" && how !== "shows a box");
        if (how === "shows a box") expect(reply.dialog).toMatchObject({ message: "Sure?" });
        else expect(reply.after).toHaveLength(1);
      }
      await jest.advanceTimersByTimeAsync(30000);
      expect(sent).toHaveLength(got);
    });
  });

  test("an upload that fails after its click says why", async () => {
    jest.useFakeTimers();
    try {
      const { host, tab, wc, cdp } = makeHost();
      cdp.onPageEvent = jest.fn(() => () => {});
      wc.mainFrame.executeJavaScript.mockImplementation((code) =>
        Promise.resolve(code.includes("scrollIntoView") ? POINT : code.includes("isFile") ? { found: true, isFile: false } : true)
      );
      const acting = host.agentAct("chat-1", null, { kind: "upload", files: [__filename] }, TARGET, APP);
      await jest.advanceTimersByTimeAsync(20000);
      const reply = await acting;
      expect(reply).toMatchObject({ tabId: tab.state.id, did: "The upload button was clicked, but no file was attached." });
      expect(reply.after).toEqual([expect.stringMatching(/did not open a file picker/)]);
    } finally {
      jest.useRealTimers();
    }
  });

  test("a page that never answers: the rest of the step is not sent later", async () => {
    jest.useFakeTimers();
    try {
      const { host, wc, cdp } = makeHost();
      pageSays(wc, { ...POINT, tag: "input", type: "text" });
      let answer;
      cdp.send.mockImplementation((method) => (method === "Input.insertText" ? new Promise((resolve) => { answer = resolve; }) : Promise.resolve({})));
      const acting = host.agentAct("chat-1", null, TEXT, TARGET, APP);
      await jest.advanceTimersByTimeAsync(20000);
      const reply = await acting;
      expect(reply.after).toEqual(["The page was still busy when GAIA stopped waiting for it."]);
      expect(reply.did).toContain("Enter was not pressed");
      answer({});
      await jest.advanceTimersByTimeAsync(1000);
      expect(cdp.send.mock.calls.filter(([, p]) => p && p.key === "Enter")).toEqual([]);
    } finally {
      jest.useRealTimers();
    }
  });

  test.each([
    ["Input.insertText", undefined, "The edit was sent, but Enter was not pressed."],
    ["Input.dispatchKeyEvent", "keyUp", undefined],
  ])("typing that breaks at %s says what the page got", async (method, type, did) => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, { ...POINT, tag: "input", type: "text" });
    cdp.send.mockImplementation((m, p) => (m === method && (!type || p.type === type) ? Promise.reject(new Error("detached")) : Promise.resolve({})));
    const reply = await host.agentAct("chat-1", null, TEXT, TARGET, APP);
    expect(reply.after).toEqual(["GAIA could not check the page afterwards."]);
    expect(reply.did).toBe(did);
    expect(Boolean(reply.uncertain)).toBe(method === "Input.dispatchKeyEvent");
    expect(inputSent(cdp).some(([, p]) => p.key === "Enter")).toBe(method === "Input.dispatchKeyEvent");
  });

  test.each([
    ["selectSingle", /accepts only one file/],
    ["selectMultiple", /unapproved site/],
    [null, /did not open a file picker/],
  ])("a rejected upload reports the reason after the button was clicked (%s)", async (mode, reason) => {
    const { host, wc, cdp } = makeHost();
    wc.mainFrame.executeJavaScript.mockImplementation(async (code) =>
      code.includes("isFile") ? { found: true, isFile: false } : code.includes("scrollIntoView") ? POINT : true
    );
    let opened;
    cdp.onPageEvent = (_name, fn) => { opened = fn; return () => {}; };
    if (mode) onInput(cdp, "mouseReleased", () => opened({ mode, backendNodeId: 1 }));
    const action = { kind: "upload", files: [__filename, path.join(FIXTURES, "act.json")] };
    jest.useFakeTimers();
    try {
      const acting = host.agentAct("chat-1", null, action, TARGET, APP);
      await jest.advanceTimersByTimeAsync(6000);
      const reply = await acting;
      expect(reply.did).toContain("no file was attached");
      expect(reply.after).toEqual([expect.stringMatching(reason)]);
      expect(presses(cdp)).toBe(1);
      expect(cdp.send.mock.calls.some(([m]) => m === "DOM.setFileInputFiles")).toBe(false);
    } finally {
      jest.useRealTimers();
    }
  });

  test("a dialog during the target check stops the preview and the input", async () => {
    const { host, wc, cdp, tab } = makeHost();
    cdp.pointer = { command: jest.fn().mockResolvedValue(0) };
    wc.mainFrame.executeJavaScript.mockImplementation((code) => {
      if (!code.includes("scrollIntoView")) return Promise.resolve(true);
      return new Promise((resolve) => {
        queueMicrotask(() => host.openDialog(tab, { type: "alert", message: "Wait", url: wc.getURL() }, () => resolve(POINT)));
      });
    });
    await expect(host.agentAct("chat-1", null, CLICK, TARGET, APP)).rejects.toMatchObject({ code: "dialog_open" });
    host.answerDialog(tab, false, null);
    await new Promise((resolve) => setImmediate(resolve));
    expect(inputSent(cdp)).toHaveLength(0);
    expect(cdp.pointer.command).not.toHaveBeenCalled();
    expect(tab.previewing).toBe(false);
    expect(tab.dispatching).toBe(false);
  });

  test("a script reports a box from another site without its words or full URL", async () => {
    const { host, wc, tab } = makeHost();
    wc.mainFrame.executeJavaScript.mockImplementation(() => new Promise((resolve) => {
      queueMicrotask(() => host.openDialog(tab, {
        type: "prompt", message: "secret", defaultText: "secret", url: `${STRANGER}/secret`,
      }, resolve));
    }));
    const reply = await host.agentScript("chat-1", null, "1", APP);
    expect(reply.dialog).toMatchObject({ type: "prompt", message: "", defaultText: "", url: STRANGER });
    expect(JSON.stringify(reply)).not.toContain("secret");
    await expect(host.agentScript("chat-1", null, "2", APP)).rejects.toMatchObject({
      code: "dialog_open", message: expect.not.stringContaining("secret"), data: { dialog: reply.dialog },
    });
    const dismissed = await host.agentAnswerDialog("chat-1", null, false, null, APP);
    expect(dismissed.answered).toEqual(reply.dialog);
  });

  test("typing that breaks after the field was clicked says nothing was typed", async () => {
    const { host, wc, cdp } = makeHost();
    wc.mainFrame.executeJavaScript.mockImplementation((code) => {
      if (code.includes("scrollIntoView")) return Promise.resolve({ ...POINT, tag: "input", type: "text" });
      return presses(cdp) && !code.includes("typeof window[key]") ? Promise.reject(new Error("frame gone")) : Promise.resolve(true);
    });
    await expect(host.agentAct("chat-1", null, TEXT, TARGET, APP)).resolves.toMatchObject({
      did: "The field was clicked, but nothing was typed into it.",
    });
  });

  test("a box from another site is named without its words", async () => {
    const { host, tab, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    onInput(cdp, "mouseReleased", () => new Promise((resolve) => {
      host.openDialog(tab, { type: "confirm", message: "secret", defaultText: "", url: `${STRANGER}/secret` }, resolve);
    }));
    const reply = await host.agentAct("chat-1", null, CLICK, TARGET, APP);
    expect(reply.dialog).toMatchObject({ type: "confirm", message: "", url: STRANGER });
    host.answerDialog(tab, false, null);
    expect(presses(cdp)).toBe(1);
  });

  test("answering a box counts as done even if the page breaks afterwards", async () => {
    const { host, tab } = makeHost();
    const answered = jest.fn();
    host.openDialog(tab, { type: "confirm", message: "Buy?", defaultText: "", url: "http://127.0.0.1:5000/form.html" }, answered);
    host.settle = () => Promise.reject(new Error("gone"));
    const reply = await host.agentAnswerDialog("chat-1", null, true, null, APP);
    expect(answered).toHaveBeenCalledTimes(1);
    expect(reply).toMatchObject({ answered: { message: "Buy?" }, dialog: null, after: ["GAIA could not check the page afterwards."] });
  });

  test("a step that never reached the page is still a failure", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    cdp.send.mockImplementation((_method, p) => (p.type === "mouseMoved" ? Promise.reject(new Error("detached")) : Promise.resolve({})));
    await expect(host.agentAct("chat-1", null, CLICK, TARGET, APP)).rejects.toMatchObject({ code: "internal" });
    expect(presses(cdp)).toBe(0);
  });
});

describe("a page nobody can see is kept drawing while the agent works in it", () => {
  const throttling = (wc) => wc.setBackgroundThrottling.mock.calls.map(([on]) => on);
  beforeEach(() => jest.useFakeTimers({ doNotFake: ["nextTick", "queueMicrotask"] }));
  afterEach(() => jest.useRealTimers());

  async function click(host) {
    const done = host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    await jest.advanceTimersByTimeAsync(1000);
    return done;
  }

  test("it is woken before any input is sent, and rests once the agent is done", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    await click(host);
    expect(throttling(wc)).toEqual([false]);
    const firstInput = cdp.send.mock.calls.findIndex(([m]) => m.startsWith("Input."));
    expect(wc.setBackgroundThrottling.mock.invocationCallOrder[0]).toBeLessThan(cdp.send.mock.invocationCallOrder[firstInput]);
    await jest.advanceTimersByTimeAsync(5000);
    expect(throttling(wc)).toEqual([false, true]);
  });

  test("a navigation during the work wakes the new page too, and one after it doesn't", async () => {
    const { host, wc } = makeHost();
    pageSays(wc, POINT);
    await click(host);
    wc.emit("did-navigate", {}, "http://127.0.0.1:5000/next.html");
    expect(throttling(wc)).toEqual([false, false]);
    await jest.advanceTimersByTimeAsync(5000);
    wc.emit("did-navigate", {}, "http://127.0.0.1:5000/later.html");
    expect(throttling(wc)).toEqual([false, false, true]);
  });

  test("a tab the agent opens is awake before its page loads", async () => {
    const { host } = makeHost();
    const opening = host.agentOpen("chat-1", "http://127.0.0.1:5000/new.html", APP);
    await jest.advanceTimersByTimeAsync(1000);
    await opening;
    const { webContents } = host.tabs.get(host.activeByChat.get("chat-1")).view;
    expect(throttling(webContents)[0]).toBe(false);
    expect(webContents.setBackgroundThrottling.mock.invocationCallOrder[0]).toBeLessThan(webContents.loadURL.mock.invocationCallOrder[0]);
  });

  test("handing the tab over for sign-in lets it rest at once", async () => {
    const { host, wc } = makeHost();
    pageSays(wc, POINT);
    await click(host);
    host.agentPauseForLogin("chat-1", null);
    expect(throttling(wc)).toEqual([false, true]);
  });

  test.each([
    ["in the tray", (win) => win.hide()],
    ["minimized", (win) => win.minimize()],
  ])("a window %s is left alone, so it still asks the user to open it", async (_where, hide) => {
    const { host, wc } = makeHost();
    hide(host.window);
    pageSays(wc, POINT);
    await click(host);
    await jest.advanceTimersByTimeAsync(5000);
    expect(throttling(wc)).toEqual([]);
  });
});

describe("checks before input lands", () => {
  test.each([
    [{ fail: "gone" }, "element_not_found", /not on the page any more/],
    [{ fail: "hidden" }, "not_actionable", /not visible/],
    [{ fail: "disabled" }, "not_actionable", /disabled/],
    [{ fail: "covered", by: '"Accept cookies"' }, "not_actionable", /covered by "Accept cookies"/],
  ])("%j is refused as %s, and nothing is clicked", async (probe, code, message) => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, probe);
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).rejects.toMatchObject({ code, message: expect.stringMatching(message) });
    expect(inputSent(cdp)).toEqual([]);
  });

  test("a password field is never typed into", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, { ...POINT, tag: "input", type: "password" });
    await expect(host.agentAct("chat-1", null, { kind: "fill", text: "hunter2", pressEnter: false }, TARGET, APP)).rejects.toMatchObject({
      code: "not_actionable",
      message: expect.stringMatching(/never types passwords/),
    });
    expect(inputSent(cdp)).toEqual([]);
  });

  test("a checkbox takes a click, not typing", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, { ...POINT, tag: "input", type: "checkbox" });
    await expect(host.agentAct("chat-1", null, { kind: "fill", text: "yes", pressEnter: false }, TARGET, APP)).rejects.toMatchObject({
      code: "not_actionable",
      message: expect.stringMatching(/browser_click/),
    });
    expect(inputSent(cdp)).toEqual([]);
  });

  test("a page off the approved sites is not acted on", async () => {
    const { host, wc, cdp } = makeHost();
    wc._url = "https://example.org/";
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).rejects.toMatchObject({ code: "off_scope" });
    expect(wc.mainFrame.executeJavaScript).not.toHaveBeenCalled();
    expect(inputSent(cdp)).toEqual([]);
  });
});

/**
 * A child frame on another site, `depth` levels below the main frame. Each
 * frame answers the probe in its own viewport; each parent says where the
 * child's content box starts in its own.
 */
function frameChain(wc, { depth = 1, probe = POINT, boxes = [], origin = "http://localhost:5000" } = {}) {
  const main = wc.mainFrame;
  wc._landsIn = origin;
  const frames = [];
  let parent = main;
  for (let level = 0; level < depth; level += 1) {
    const frame = {
      processId: 9 + level,
      routingId: 3,
      url: `${origin}/frame-${level}.html`,
      origin,
      parent,
      executeJavaScript: jest.fn(),
    };
    frames.push(frame);
    parent = frame;
  }
  const answer = (frame, at) => (code) => {
    if (code.includes("parent.length")) return Promise.resolve(0);
    if (code.includes("contentWindow")) return Promise.resolve(boxes[at] ?? { left: 10, top: 20 });
    if (code.includes("el.disabled")) return Promise.resolve(frame === frames[frames.length - 1] ? probe : { fail: "gone" });
    if (code.includes("width: r.width")) return Promise.resolve({ x: 5, y: 6, width: 40, height: 10 });
    if (code.includes("scrollX")) return Promise.resolve({ x: 0, y: 300 });
    return Promise.resolve(true);
  };
  main.executeJavaScript.mockImplementation(answer(main, 0));
  frames.forEach((f, i) => f.executeJavaScript.mockImplementation(answer(f, i + 1)));
  main.framesInSubtree = [main, ...frames];
  const leaf = frames[frames.length - 1];
  return { leaf, target: { frameId: `${leaf.processId}:${leaf.routingId}`, selector: SEL } };
}

describe("elements inside frames", () => {
  test("a click in a cross-site frame lands at the element's point plus the frame's offset in the page", async () => {
    const { host, wc, cdp } = makeHost();
    const { target } = frameChain(wc, { boxes: [{ left: 26, top: 433 }] });
    await host.agentAct("chat-1", null, { kind: "click" }, target, APP);
    expect(inputSent(cdp)[0]).toEqual(["Input.dispatchMouseEvent", { type: "mouseMoved", x: 120 + 26, y: 48 + 433 }]);
    const asked = wc.mainFrame.executeJavaScript.mock.calls.map(([code]) => code).find((code) => code.includes("contentWindow"));
    expect(asked).toContain("[0,120,48]");
  });

  test("each frame up the chain adds its own offset", async () => {
    const { host, wc, cdp } = makeHost();
    const { target } = frameChain(wc, { depth: 2, boxes: [{ left: 100, top: 200 }, { left: 7, top: 9 }] });
    await host.agentAct("chat-1", null, { kind: "click" }, target, APP);
    expect(inputSent(cdp)[0][1]).toMatchObject({ x: 120 + 7 + 100, y: 48 + 9 + 200 });
  });

  test("typing in a frame clicks into the field there, selects in that frame, and inserts the text", async () => {
    const { host, wc, cdp } = makeHost();
    const { leaf, target } = frameChain(wc, { probe: { ...POINT, tag: "input", type: "text" } });
    await host.agentAct("chat-1", null, { kind: "fill", text: "Ada", pressEnter: false }, target, APP);
    expect(inputSent(cdp).map(([m, p]) => `${m}:${p.type || p.text}`)).toEqual([
      "Input.dispatchMouseEvent:mouseMoved",
      "Input.dispatchMouseEvent:mousePressed",
      "Input.dispatchMouseEvent:mouseReleased",
      "Input.insertText:Ada",
    ]);
    expect(leaf.executeJavaScript.mock.calls.some(([code]) => code.includes("el.select()"))).toBe(true);
  });

  test.each([
    [{ fail: "covered", by: '"Cookie banner"' }, "not_actionable", /covered by "Cookie banner"/],
    [{ fail: "hidden" }, "not_actionable", /frame is not visible/],
    [{ fail: "frame" }, "unsupported", /frame GAIA can't reach/],
  ])("the parent answering %j refuses the click, and nothing is sent", async (box, code, message) => {
    const { host, wc, cdp } = makeHost();
    const { target } = frameChain(wc, { boxes: [box] });
    await expect(host.agentAct("chat-1", null, { kind: "click" }, target, APP)).rejects.toMatchObject({ code, message: expect.stringMatching(message) });
    expect(inputSent(cdp)).toEqual([]);
  });

  test("a frame that can't find itself in its parent is refused loudly", async () => {
    const { host, wc, cdp } = makeHost();
    const { leaf, target } = frameChain(wc);
    const answer = leaf.executeJavaScript.getMockImplementation();
    leaf.executeJavaScript.mockImplementation((code) => (code.includes("parent.length") ? Promise.resolve(-1) : answer(code)));
    await expect(host.agentAct("chat-1", null, { kind: "click" }, target, APP)).rejects.toMatchObject({ code: "unsupported" });
    expect(inputSent(cdp)).toEqual([]);
  });

  test("acting in a frame from a site that is not approved is refused before the page is touched", async () => {
    const { host, wc, cdp } = makeHost();
    const { leaf, target } = frameChain(wc, { origin: "https://pay.example" });
    await expect(host.agentAct("chat-1", null, { kind: "click" }, target, APP)).rejects.toMatchObject({
      code: "off_scope",
      data: { origin: "https://pay.example" },
    });
    expect(leaf.executeJavaScript).not.toHaveBeenCalled();
    expect(inputSent(cdp)).toEqual([]);
    await expect(host.agentAct("chat-1", null, { kind: "click" }, target, [...APP, "https://pay.example"])).resolves.toBeTruthy();
    expect(inputSent(cdp)).toHaveLength(3);
  });

  test.each([
    ["a sandboxed frame from an approved site", "null"],
    ["a blank frame with no site of its own", undefined],
  ])("acting in %s is refused: an opaque origin has no approval", async (_what, origin) => {
    const { host, wc, cdp } = makeHost();
    const { leaf, target } = frameChain(wc);
    leaf.origin = origin;
    if (origin === undefined) leaf.url = "about:blank";
    await expect(host.agentAct("chat-1", null, { kind: "click" }, target, APP)).rejects.toMatchObject({ code: "off_scope" });
    expect(leaf.executeJavaScript).not.toHaveBeenCalled();
    expect(inputSent(cdp)).toEqual([]);
  });

  test("a blank frame acts as the site that made it", async () => {
    const { host, wc, cdp } = makeHost();
    const { leaf, target } = frameChain(wc);
    leaf.url = "about:blank";
    leaf.origin = "http://localhost:5000";
    await host.agentAct("chat-1", null, { kind: "click" }, target, APP);
    expect(inputSent(cdp)).toHaveLength(3);
  });

  test.each([
    ["a srcdoc frame", "about:srcdoc", "http://localhost:5000", { ok: true, origin: "http://localhost:5000" }],
    ["a blank frame", "about:blank", "http://localhost:5000", { ok: true, origin: "http://localhost:5000" }],
    ["a sandboxed frame", "http://localhost:5000/frame-0.html", "null", { ok: false, origin: null }],
  ])("reading %s reports the site it acts as, not the one in its address", async (_what, url, origin, expected) => {
    const { host, wc } = makeHost();
    const { leaf } = frameChain(wc);
    Object.assign(leaf, { url, origin });
    const read = await host.agentEvaluate("chat-1", null, "() => 1", null, "all", APP);
    expect(read.frames).toHaveLength(2);
    expect(read.frames[1]).toMatchObject({ frameId: "9:3", url, ...expected });
  });

  test("a frame that moves to another site while it is read is left out", async () => {
    const { host, wc } = makeHost();
    const { leaf } = frameChain(wc);
    leaf.executeJavaScript.mockImplementation(async () => {
      leaf.origin = "https://widget.example";
      return { text: "from the new site" };
    });
    const read = await host.agentEvaluate("chat-1", null, "() => 1", null, "all", APP);
    expect(read.frames[0].ok).toBe(true);
    expect(read.frames[1]).toMatchObject({ frameId: "9:3", ok: false, moved: true, error: expect.stringMatching(/moved to another site/) });
    expect(read.frames[1]).not.toHaveProperty("value");
  });

  test.each([
    ["moves to another site", "https://widget.example", true],
    ["stays where it is", null, undefined],
  ])("a frame whose read fails and that %s says whether it moved", async (_what, to, moved) => {
    const { host, wc } = makeHost();
    const { leaf } = frameChain(wc);
    leaf.executeJavaScript.mockImplementation(async () => {
      if (to) leaf.origin = to;
      throw new Error("Render frame was disposed");
    });
    const read = await host.agentEvaluate("chat-1", null, "() => 1", null, "all", APP);
    expect(read.frames[1]).toMatchObject({ frameId: "9:3", ok: false });
    expect(read.frames[1].moved).toBe(moved);
  });

  test("a gone frame is element_not_found", () => {
    const { wc } = makeHost();
    expect(() => frameFor(wc, "7:7")).toThrow(expect.objectContaining({ code: "element_not_found" }));
  });

  test("a picture of an element in a frame clips at its place in the page", async () => {
    const { host, wc, cdp } = makeHost();
    const { target } = frameChain(wc, { boxes: [{ left: 26, top: 33 }] });
    const { nativeImage } = require("electron");
    const image = { getSize: () => ({ width: 40, height: 10 }), toPNG: () => Buffer.from("png") };
    nativeImage.createFromBuffer = jest.fn(() => image);
    cdp.screenshot.mockResolvedValue(Buffer.from("png"));
    await expect(host.agentScreenshot("chat-1", null, target, 1280, APP)).resolves.toMatchObject({ width: 40, height: 10 });
    // Box (5, 6, 40x10) in the frame, plus the frame's offset, plus the page's scroll of 300.
    expect(cdp.screenshot).toHaveBeenCalledWith({ x: 5 + 26, y: 6 + 33 + 300, width: 40, height: 10 });
  });
});

describe("pictures never show frames from sites that are not approved", () => {
  function shot() {
    const { host, wc, cdp } = makeHost();
    const { nativeImage } = require("electron");
    const image = { getSize: () => ({ width: 800, height: 600 }), toPNG: () => Buffer.from("png"), resize: () => image };
    nativeImage.createFromBuffer = jest.fn(() => image);
    cdp.screenshot.mockResolvedValue(Buffer.from("png"));
    wc.mainFrame.executeJavaScript.mockResolvedValue({ x: 0, y: 0, width: 800, height: 600 });
    return { host, wc, cdp };
  }

  test("a page showing an unapproved frame gets no picture, and the error names the site", async () => {
    const { host, wc, cdp } = shot();
    wc._shownSites = [PAY_SITE, null];
    const err = await host.agentScreenshot("chat-1", null, null, 1280, APP).catch((e) => e);
    expect(err).toMatchObject({ code: "off_scope", data: { origin: PAY_SITE } });
    expect(err.message).toMatch(/browser_snapshot/);
    expect(cdp.screenshot).not.toHaveBeenCalled();
    expect(cdp.shownUnapprovedSites).toHaveBeenCalledWith(APP);
  });

  test("a frame that appears while the picture is taken throws the picture away", async () => {
    const { host, wc, cdp } = shot();
    cdp.screenshot.mockImplementation(() => {
      wc._shownSites = ["http://127.0.0.1:13305"];
      return Promise.resolve(Buffer.from("png"));
    });
    await expect(host.agentScreenshot("chat-1", null, null, 1280, APP)).rejects.toMatchObject({ code: "off_scope" });
    expect(cdp.screenshot).toHaveBeenCalledTimes(1);
  });

  test.each([["frame-created"], ["did-frame-navigate"]])("a frame that comes and goes during the capture (%s) throws the picture away", async (event) => {
    const { host, wc, cdp } = shot();
    cdp.screenshot.mockImplementation(() => {
      wc.emit(event, {}, {});
      return Promise.resolve(Buffer.from("png"));
    });
    await expect(host.agentScreenshot("chat-1", null, null, 1280, APP)).rejects.toMatchObject({ code: "off_scope", message: expect.stringMatching(/frames changed/) });
  });

  test("with every shown frame approved the picture is taken", async () => {
    const { host, cdp } = shot();
    await expect(host.agentScreenshot("chat-1", null, null, 1280, [...APP, PAY_SITE])).resolves.toMatchObject({ png: expect.any(String) });
    expect(cdp.shownUnapprovedSites).toHaveBeenCalledTimes(2);
  });

  test("a frame check that fails means no picture", async () => {
    const { host, cdp } = shot();
    cdp.shownUnapprovedSites.mockRejectedValue(new Error("session gone"));
    await expect(host.agentScreenshot("chat-1", null, null, 1280, APP)).rejects.toMatchObject({ code: "internal" });
    expect(cdp.screenshot).not.toHaveBeenCalled();
  });

  test("a picture of an element inside an unapproved frame is refused before the page is touched", async () => {
    const { host, wc, cdp } = shot();
    const { leaf, target } = frameChain(wc, { origin: PAY_SITE });
    await expect(host.agentScreenshot("chat-1", null, target, 1280, APP)).rejects.toMatchObject({ code: "off_scope", data: { origin: PAY_SITE } });
    expect(leaf.executeJavaScript).not.toHaveBeenCalled();
    expect(cdp.screenshot).not.toHaveBeenCalled();
  });
});

describe("trusted input lands where the browser says, not where the page says", () => {
  test("a click whose point the browser places in another frame's site is not sent", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    wc._landsIn = "http://127.0.0.1:13305";
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).rejects.toMatchObject({ code: "not_actionable", message: expect.stringMatching(/Nothing was clicked/) });
    expect(inputSent(cdp)).toEqual([]);
    expect(cdp.landingOrigin).toHaveBeenCalledWith(POINT.x, POINT.y);
  });

  test("typing whose click would land in another frame's site types nothing", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, { ...POINT, tag: "input", type: "email" });
    wc._landsIn = PAY_SITE;
    await expect(host.agentAct("chat-1", null, { kind: "fill", text: "ada@example.com", pressEnter: true }, TARGET, APP)).rejects.toMatchObject({ code: "not_actionable" });
    expect(inputSent(cdp)).toEqual([]);
  });

  test("a frame click whose point lands in the page around it is not sent", async () => {
    const { host, wc, cdp } = makeHost();
    const { target } = frameChain(wc, { origin: PAY_SITE });
    wc._landsIn = "http://127.0.0.1:5000";
    await expect(host.agentAct("chat-1", null, { kind: "click" }, target, [...APP, PAY_SITE])).rejects.toMatchObject({ code: "not_actionable" });
    expect(inputSent(cdp)).toEqual([]);
  });

  test("a hit test that fails sends nothing", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    cdp.landingOrigin.mockRejectedValue(new Error("No node found at given location"));
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).rejects.toBeTruthy();
    expect(inputSent(cdp)).toEqual([]);
  });

  test("a key with no target goes nowhere while focus sits in an unapproved frame", async () => {
    const { host, wc, cdp } = makeHost();
    wc.focusedFrame = { url: `${PAY_SITE}/x`, origin: PAY_SITE, parent: wc.mainFrame };
    await expect(host.agentAct("chat-1", null, { kind: "press", key: "Enter" }, null, APP)).rejects.toMatchObject({ code: "not_actionable" });
    expect(inputSent(cdp)).toEqual([]);
  });

  test("a key for an element goes nowhere if focus ends up in another frame", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    wc.focusedFrame = { url: `${PAY_SITE}/x`, origin: PAY_SITE, parent: wc.mainFrame };
    await expect(host.agentAct("chat-1", null, { kind: "press", key: "Enter" }, TARGET, APP)).rejects.toMatchObject({ code: "not_actionable" });
    expect(inputSent(cdp)).toEqual([]);
  });
});

describe("keys", () => {
  test("the whitelist is the same in input.cjs, the contract and the shared fixture", () => {
    const allowed = CONTRACT.split("export type AllowedKey =")[1].split(";")[0];
    expect(Object.keys(KEYS)).toEqual(fixture("keys.json").keys);
    expect([...allowed.matchAll(/"([A-Za-z]+)"/g)].map((m) => m[1]).sort()).toEqual([...fixture("keys.json").keys].sort());
  });

  test("a key off the list is refused by the parser", () => {
    expect(() => parseRequest("act", { ...requests.act_press, action: { kind: "press", key: "F12" } })).toThrow(/"key" must be one of/);
    expect(() => parseRequest("act", { ...requests.act_press, action: { kind: "press", key: "Meta+Q" } })).toThrow(/"key"/);
  });

  test.each([
    [{ ...requests.act_click, target: null }, /needs a "target"/],
    [{ ...requests.act_fill, action: { kind: "fill", text: "x" } }, /"pressEnter"/],
    [{ ...requests.act_click, action: { kind: "drag" } }, /"kind" must be one of click, fill, press/],
    [{ ...requests.viewport, size: { width: 50, height: 844, mobile: true } }, /"width"/],
  ])("a bad act or viewport body names what is wrong", (body, message) => {
    const op = "action" in body ? "act" : "viewport";
    expect(() => parseRequest(op, body)).toThrow(message);
  });
});

describe("the user takes over", () => {
  test("a tab the user paused refuses agent input and navigation with user_active", async () => {
    const { host, wc, cdp } = makeHost();
    host.setControl(host.activeTabId, "user");
    const actErr = await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP).catch((e) => e);
    expect(actErr).toMatchObject({
      code: "user_active",
      message: expect.stringMatching(/paused GAIA.*Stop using the browser/),
    });
    expect(actErr.message).not.toMatch(/paused for sign-in/i);
    await expect(host.agentNavigate("chat-1", null, "http://127.0.0.1:5000/", APP)).rejects.toMatchObject({
      code: "user_active",
      message: expect.stringMatching(/paused GAIA/),
    });
    expect(wc.mainFrame.executeJavaScript).not.toHaveBeenCalled();
    expect(inputSent(cdp)).toEqual([]);
    host.setControl(host.activeTabId, "shared");
    pageSays(wc, POINT);
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).resolves.toBeTruthy();
  });

  test("a tab paused for login refuses agent input and navigation with the sign-in message", async () => {
    const { host, wc, cdp } = makeHost();
    host.agentPauseForLogin("chat-1", null, "Sign in to continue");
    const actErr = await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP).catch((e) => e);
    expect(actErr).toMatchObject({
      code: "user_active",
      message: expect.stringMatching(/paused for sign-in/i),
    });
    expect(actErr.message).not.toMatch(/took control/i);
    expect(actErr.message).not.toMatch(/Stop using the browser/i);
    await expect(host.agentNavigate("chat-1", null, "http://127.0.0.1:5000/", APP)).rejects.toMatchObject({
      code: "user_active",
      message: expect.stringMatching(/paused for sign-in/i),
    });
    expect(wc.mainFrame.executeJavaScript).not.toHaveBeenCalled();
    expect(inputSent(cdp)).toEqual([]);
    host.setControl(host.activeTabId, "shared");
    pageSays(wc, POINT);
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).resolves.toBeTruthy();
  });

  test("clicking or typing in the page keeps shared control, hides the cursor, and yields briefly before acting", async () => {
    jest.useFakeTimers();
    try {
      const { host, tab, wc, cdp } = makeHost();
      tab.cursor.glideMs = 0;
      tab.cursor.pulseMs = 0;
      jest.spyOn(host, "settle").mockResolvedValue(undefined);
      const hideSpy = jest.spyOn(tab.cursor, "hide").mockResolvedValue(undefined);
      pageSays(wc, POINT);

      await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
      expect(tab.state.agentActing).toBe(true);
      cdp.send.mockClear();
      hideSpy.mockClear();

      wc.emit("input-event", {}, { type: "mouseMove" });
      expect(tab.userInputAt).toBe(0);
      expect(tab.userTouchedSinceEval).toBe(false);

      wc.emit("input-event", {}, { type: "keyDown" });
      expect(tab.state.control).toBe("shared");
      expect(tab.state.pauseReason).toBeNull();
      expect(hideSpy).toHaveBeenCalledWith({ immediate: true });
      expect(tab.userInputAt).toBeGreaterThan(0);

      let actDone = false;
      const pendingAct = host.agentAct("chat-1", null, { kind: "press", key: "Tab" }, null, APP).then((r) => {
        actDone = true;
        return r;
      });
      await jest.advanceTimersByTimeAsync(USER_PAUSE_MS - 1);
      expect(actDone).toBe(false);
      expect(inputSent(cdp)).toEqual([]);

      await jest.advanceTimersByTimeAsync(1);
      await expect(pendingAct).resolves.toBeTruthy();
      expect(actDone).toBe(true);
      expect(tab.state.control).toBe("shared");
      expect(inputSent(cdp).length).toBeGreaterThan(0);

      cdp.send.mockClear();
      wc.emit("input-event", {}, { type: "mouseDown", x: 20, y: 20 });
      const pausedAct = host.agentAct("chat-1", null, { kind: "press", key: "Tab" }, null, APP);
      const pauseAssertion = expect(pausedAct).rejects.toMatchObject({ code: "user_active" });
      host.setControl(tab.state.id, "user");
      await jest.advanceTimersByTimeAsync(USER_PAUSE_MS);
      await pauseAssertion;
      expect(inputSent(cdp)).toEqual([]);

      host.setControl(tab.state.id, "shared");
      wc.emit("input-event", {}, { type: "mouseDown", x: 20, y: 20 });
      let navDone = false;
      const pendingNav = host.agentNavigate("chat-1", null, "http://127.0.0.1:5000/next.html", APP).then((r) => {
        navDone = true;
        return r;
      });
      for (let t = 1000; t < USER_YIELD_MAX_MS; t += 1000) {
        await jest.advanceTimersByTimeAsync(1000);
        expect(navDone).toBe(false);
        wc.emit("input-event", {}, { type: "mouseDown", x: 20, y: 20 });
      }
      await jest.advanceTimersByTimeAsync(999);
      expect(navDone).toBe(false);
      await jest.advanceTimersByTimeAsync(1);
      await expect(pendingNav).resolves.toMatchObject({ tabId: tab.state.id });
      expect(navDone).toBe(true);
    } finally {
      jest.useRealTimers();
    }
  });

  test("agentEvaluate includes userInteracted: true once after user input and clears it on the next evaluate", async () => {
    const { host, wc } = makeHost();
    wc.mainFrame.executeJavaScript.mockResolvedValue({ ok: true });

    const baseline = await host.agentEvaluate("chat-1", null, "() => 1", null, "main", APP);
    expect(baseline).not.toHaveProperty("userInteracted");

    wc.emit("input-event", {}, { type: "mouseDown", x: 10, y: 10 });
    const afterInput = await host.agentEvaluate("chat-1", null, "() => 1", null, "main", APP);
    expect(afterInput.userInteracted).toBe(true);

    const next = await host.agentEvaluate("chat-1", null, "() => 1", null, "main", APP);
    expect(next).not.toHaveProperty("userInteracted");
  });

  test("a delayed CDP click echo arriving after settle at the clicked coords does not set userInteracted, whereas a genuine user click does without locking control", async () => {
    const { host, tab, wc } = makeHost();
    pageSays(wc, POINT);
    await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    // Late echo at the exact clicked coordinates (e.g. heavy Reddit modal stall >400ms) is consumed.
    wc.emit("input-event", {}, { type: "mouseDown", x: POINT.x, y: POINT.y });
    expect(tab.state.control).toBe("shared");
    expect(tab.userTouchedSinceEval).toBe(false);
    expect(tab.userInputAt).toBe(0);
    wc.mainFrame.executeJavaScript.mockResolvedValue({ ok: true });
    expect(await host.agentEvaluate("chat-1", null, "() => 1", null, "main", APP)).not.toHaveProperty("userInteracted");

    // A genuine user click elsewhere sets userTouchedSinceEval without locking control.
    wc.emit("input-event", {}, { type: "mouseDown", x: 10, y: 10 });
    expect(tab.state.control).toBe("shared");
    expect(tab.userTouchedSinceEval).toBe(true);
    expect((await host.agentEvaluate("chat-1", null, "() => 1", null, "main", APP)).userInteracted).toBe(true);
  });

  test("refuses to type into a password field even when toggled to type=text", async () => {
    const { host, wc, cdp } = makeHost();
    pageSays(wc, { x: 140, y: 80, tag: "input", type: "text", isPassword: true, editable: false });
    await expect(
      host.agentAct("chat-1", null, { kind: "fill", text: "secret", pressEnter: false }, TARGET, APP)
    ).rejects.toMatchObject({ code: "not_actionable", message: /GAIA never types passwords/ });
    expect(inputSent(cdp)).toEqual([]);
  });

  test("bare modifier keys and Cmd/Ctrl OS shortcuts do not record user interaction", async () => {
    const { host, tab, wc } = makeHost();
    pageSays(wc, POINT);
    await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    // Bare Meta key
    wc.emit("before-input-event", { preventDefault() {} }, { type: "keyDown", key: "Meta", meta: true });
    wc.emit("input-event", {}, { type: "rawKeyDown", modifiers: ["meta"] });
    expect(tab.state.control).toBe("shared");
    expect(tab.userInputAt).toBe(0);
    expect(tab.userTouchedSinceEval).toBe(false);
    // Bare Shift key
    wc.emit("before-input-event", { preventDefault() {} }, { type: "keyDown", key: "Shift", shift: true });
    wc.emit("input-event", {}, { type: "rawKeyDown", modifiers: ["shift"] });
    expect(tab.state.control).toBe("shared");
    expect(tab.userInputAt).toBe(0);
    expect(tab.userTouchedSinceEval).toBe(false);
    // macOS screenshot / app-switch shortcut (Cmd+Shift+4)
    wc.emit("input-event", {}, { type: "rawKeyDown", modifiers: ["meta", "shift"] });
    expect(tab.state.control).toBe("shared");
    expect(tab.userInputAt).toBe(0);
    expect(tab.userTouchedSinceEval).toBe(false);
    // Genuine user typing records interaction while keeping shared control
    wc.emit("before-input-event", { preventDefault() {} }, { type: "keyDown", key: "a", meta: false, control: false });
    wc.emit("input-event", {}, { type: "keyDown", modifiers: [] });
    expect(tab.state.control).toBe("shared");
    expect(tab.userInputAt).toBeGreaterThan(0);
    expect(tab.userTouchedSinceEval).toBe(true);
  });

  test("a delayed CDP click echo arriving during settle is not mistaken for the user", async () => {
    const { host, tab, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    cdp.send.mockImplementation((method, params) => {
      if (params && params.type === "mousePressed") {
        setTimeout(() => wc.emit("input-event", {}, { type: "mouseDown" }), 200);
      }
      return Promise.resolve({});
    });
    await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    expect(tab.state.control).toBe("shared");
    expect(tab.userInputAt).toBe(0);
    expect(tab.userTouchedSinceEval).toBe(false);
  });

  test("the agent's own input echoing back is not mistaken for the user", async () => {
    const { host, tab, wc, cdp } = makeHost();
    pageSays(wc, POINT);
    cdp.send.mockImplementation((method, params) => {
      if (params && params.type === "mousePressed") wc.emit("input-event", {}, { type: "mouseDown" });
      return Promise.resolve({});
    });
    await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    expect(tab.state.control).toBe("shared");
    expect(tab.userInputAt).toBe(0);
    expect(tab.userTouchedSinceEval).toBe(false);
    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).resolves.toBeTruthy();
  });
});

describe("private tabs", () => {
  test.each(["open", "script", "dialog"])("an interrupted %s reports possible input without reading the tab", async (kind) => {
    const { host, wc, tab } = makeHost();
    const withdraw = (current) => host.setControl(current.state.id, "private");
    let pending;
    if (kind === "open") {
      jest.spyOn(host, "agentLoad").mockImplementationOnce(async (current) => withdraw(current));
      pending = host.agentOpen("chat-1", "http://127.0.0.1:5000/new.html", APP);
    } else if (kind === "script") {
      wc.mainFrame.executeJavaScript.mockImplementationOnce(async () => {
        withdraw(tab);
        return { text: "private result" };
      });
      pending = host.agentScript("chat-1", null, "1", APP);
    } else {
      host.openDialog(tab, { type: "confirm", message: "Continue?", defaultText: "", url: wc.getURL() }, jest.fn());
      jest.spyOn(host, "settle").mockImplementationOnce(async () => withdraw(tab));
      pending = host.agentAnswerDialog("chat-1", null, false, null, APP);
    }
    await expect(pending).rejects.toMatchObject({ code: "action_interrupted", message: expect.stringContaining("do not repeat") });
  });

  test("a click waiting on user activity expires when the tab goes private, even after resuming", async () => {
    const { host, wc, tab, cdp } = makeHost();
    pageSays(wc, POINT);
    const click = () => host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    jest.useFakeTimers();
    try {
      tab.userInputAt = Date.now();
      const pending = expect(click()).rejects.toMatchObject({ code: "no_such_tab" });
      host.setControl(tab.state.id, "private");
      host.setControl(tab.state.id, "shared");
      await jest.advanceTimersByTimeAsync(USER_PAUSE_MS + 1);
      await pending;
      expect(inputSent(cdp)).toEqual([]);
    } finally {
      jest.useRealTimers();
    }
    await click();
    expect(inputSent(cdp).filter(([, params]) => params.type === "mousePressed")).toHaveLength(1);
  });

  test.each(["origin", "screenshot", "navigation"])("a queued %s ends on withdrawal", async (kind) => {
    const { host, tab } = makeHost();
    let resume;
    const waiting = new Promise((resolve) => { resume = resolve; });
    const load = jest.spyOn(host, "agentLoad");
    const image = jest.spyOn(host, "takePicture");
    const request = () => {
      if (kind === "origin") {
        host.deps.session.cookies.get.mockReturnValueOnce(waiting);
        return host.agentOrigin("chat-1", null);
      }
      if (kind === "screenshot") {
        tab.shooting = waiting;
        return host.agentScreenshot("chat-1", null, null, 800, APP);
      }
      jest.spyOn(host, "checkAgentAddress").mockReturnValueOnce(waiting);
      return host.agentNavigate("chat-1", null, "http://127.0.0.1:5000/next.html", APP);
    };
    const result = request();
    host.setControl(tab.state.id, "private");
    host.setControl(tab.state.id, "shared");
    resume([]);
    await expect(result).rejects.toMatchObject({ code: "no_such_tab" });
    expect(load).not.toHaveBeenCalled();
    expect(image).not.toHaveBeenCalled();
  });

  test("sharing again starts a new read, never resumes the previous observation", async () => {
    const { host, wc, tab } = makeHost();
    wc.mainFrame.executeJavaScript.mockImplementationOnce(async () => {
      host.setControl(tab.state.id, "private");
      host.setControl(tab.state.id, "shared");
      return "stale";
    }).mockResolvedValueOnce("current");
    const read = () => host.agentEvaluate("chat-1", null, "() => document.title", {}, "main", APP);
    await expect(read()).rejects.toMatchObject({ code: "no_such_tab" });
    await expect(read()).resolves.toMatchObject({ frames: [expect.objectContaining({ value: "current" })] });
  });

  test("making a field private after mouse down releases the button without typing", async () => {
    const { host, wc, tab, cdp } = makeHost();
    pageSays(wc, { ...POINT, tag: "input", type: "text" });
    cdp.send.mockImplementation(async (_method, params) => {
      if (params?.type === "mousePressed") host.setControl(tab.state.id, "private");
    });
    const fill = host.agentAct("chat-1", null, { kind: "fill", text: "Example", pressEnter: true }, TARGET, APP);
    await expect(fill).rejects.toMatchObject({ code: "action_interrupted", message: expect.stringContaining("do not repeat") });
    expect(inputSent(cdp).map(([, params]) => params.type)).toEqual(["mouseMoved", "mousePressed", "mouseReleased"]);
  });

  test.each(["click", "navigate"])("a private handoff during %s settle withholds completion metadata", async (kind) => {
    const { host, wc, tab } = makeHost();
    pageSays(wc, POINT);
    const title = jest.spyOn(wc, "getTitle");
    const settle = jest.spyOn(host, "settle").mockImplementation(async () => {
      host.setControl(tab.state.id, "private");
      jest.spyOn(wc, "getURL").mockReturnValue("http://127.0.0.1:5000/private.html");
      title.mockClear();
      title.mockReturnValue("Private work");
    });
    const action = kind === "navigate"
      ? host.agentNavigate("chat-1", null, "http://127.0.0.1:5000/next.html", APP)
      : host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    await expect(action).rejects.toMatchObject({ code: "action_interrupted", message: expect.stringContaining("do not repeat") });
    expect(settle).toHaveBeenCalled();
    expect(title).not.toHaveBeenCalled();
  });

  test("never appear in the agent's tab list, and an active one reads as none", () => {
    const { host } = makeHost();
    const mine = host.activeTabId;
    const other = host.openTab("http://127.0.0.1:5000/second.html");
    host.setControl(other, "private");
    expect(host.listTabs("chat-1")).toEqual({
      tabs: [expect.objectContaining({ id: mine, active: false, control: "shared" })],
      activeTabId: null,
    });
  });

  test("refuse every agent op, and a named one looks closed", async () => {
    const { host, wc } = makeHost();
    const id = host.activeTabId;
    host.setControl(id, "private");
    const handlers = createHandlers({ getHost: () => host, devServers: { list: () => [] }, appVersion: "x" });
    for (const op of ["evaluate", "screenshot", "logs", "origin", "navigate"]) {
      await expect(handlers[op]({ ...requests[op], tabId: null })).rejects.toMatchObject({ code: "private_tab" });
    }
    await expect(handlers.act(parseRequest("act", requests.act_click).req)).rejects.toMatchObject({ code: "private_tab" });
    await expect(handlers.viewport(parseRequest("viewport", requests.viewport).req)).rejects.toMatchObject({ code: "private_tab" });
    await expect(handlers.tabs({ sessionId: "chat-1", op: "select", tabId: id })).rejects.toMatchObject({ code: "no_such_tab" });
    await expect(handlers.act({ ...parseRequest("act", requests.act_click).req, tabId: id })).rejects.toMatchObject({ code: "no_such_tab" });
    expect(wc.mainFrame.executeJavaScript).not.toHaveBeenCalled();
  });
});

describe("viewport", () => {
  const mobileDark = { size: { width: 390, height: 844, mobile: true }, colorScheme: "dark" };

  test("the agent's request emulates the screen and the color scheme", async () => {
    const { host, cdp } = makeHost();
    await expect(host.agentViewport("chat-1", null, mobileDark)).resolves.toMatchObject({ applied: true, viewport: { ...mobileDark, source: "agent" } });
    expect(cdp.send).toHaveBeenCalledWith("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 0, mobile: true });
    expect(cdp.send).toHaveBeenCalledWith("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: "dark" }] });
  });

  test("the user's choice wins over a later agent request", async () => {
    const { host, cdp } = makeHost();
    const tablet = { size: { width: 820, height: 1180, mobile: true }, colorScheme: null };
    await host.setUserViewport(host.activeTabId, tablet);
    cdp.send.mockClear();
    await expect(host.agentViewport("chat-1", null, mobileDark)).resolves.toMatchObject({ applied: false, viewport: { ...tablet, source: "user" } });
    expect(cdp.send).not.toHaveBeenCalled();
    await host.setUserViewport(host.activeTabId, null);
    expect(cdp.send).toHaveBeenCalledWith("Emulation.clearDeviceMetricsOverride");
    await expect(host.agentViewport("chat-1", null, mobileDark)).resolves.toMatchObject({ applied: true });
  });
});

describe("shadow DOM piercing", () => {
  test("PROBE_JS, SELECT_TEXT_JS, FOCUS_JS, and BOX_JS find and hit-test controls inside nested open shadow roots", async () => {
    const vm = require("vm");
    const { BOX_JS, FOCUS_JS, PROBE_JS, SELECT_TEXT_JS } = require("../../src/gaia/apps/webui/services/browser-pane/input.cjs");

    const focused = [];
    const selected = [];
    const innerInput = {
      tagName: "INPUT",
      disabled: false,
      isContentEditable: false,
      labels: [],
      getAttribute: (k) => (k === "type" ? "search" : null),
      closest: () => null,
      getRootNode: () => innerShadow,
      scrollIntoView: () => {},
      getBoundingClientRect: () => ({ left: 100, top: 20, width: 200, height: 32 }),
      contains: (n) => n === innerInput,
      focus: () => focused.push("input"),
      select: () => selected.push("input"),
    };
    const innerShadow = {
      host: null,
      querySelector: (sel) => (sel === '[data-gaia-ref="g1e3"]' ? innerInput : null),
      querySelectorAll: () => [innerInput],
      elementFromPoint: () => innerInput,
    };
    const innerHost = {
      tagName: "FACEPLATE-SEARCH-INPUT",
      shadowRoot: innerShadow,
      closest: () => null,
      getRootNode: () => outerShadow,
    };
    innerShadow.host = innerHost;

    const outerShadow = {
      host: null,
      querySelector: () => null,
      querySelectorAll: () => [innerHost],
      elementFromPoint: () => innerHost,
    };
    const outerHost = {
      tagName: "REDDIT-SEARCH-LARGE",
      shadowRoot: outerShadow,
      closest: () => null,
      getRootNode: () => doc,
    };
    outerShadow.host = outerHost;

    const doc = {
      querySelector: () => null,
      querySelectorAll: () => [outerHost],
      elementFromPoint: () => outerHost,
    };

    const sandbox = {
      document: doc,
      getComputedStyle: () => ({ visibility: "visible", display: "block" }),
      requestAnimationFrame: (cb) => setTimeout(cb, 0),
      setTimeout,
    };

    const probe = vm.runInNewContext(`(${PROBE_JS})`, sandbox);
    const hit = await probe('[data-gaia-ref="g1e3"]');
    expect(hit).toEqual({ x: 200, y: 36, tag: "input", type: "search", isPassword: false, name: "", editable: false });

    const selectText = vm.runInNewContext(`(${SELECT_TEXT_JS})`, sandbox);
    expect(selectText('[data-gaia-ref="g1e3"]')).toBe(true);
    expect(focused).toEqual(["input"]);
    expect(selected).toEqual(["input"]);

    const focusFn = vm.runInNewContext(`(${FOCUS_JS})`, sandbox);
    expect(focusFn('[data-gaia-ref="g1e3"]')).toBe(true);

    const boxFn = vm.runInNewContext(`(${BOX_JS})`, sandbox);
    await expect(boxFn('[data-gaia-ref="g1e3"]')).resolves.toEqual({ x: 100, y: 20, width: 200, height: 32 });
  });

  test("PROBE_JS accepts same-href overlay links and probes alternate points when center is covered", async () => {
    const vm = require("vm");
    const { PROBE_JS } = require(path.join(PANE, "input.cjs"));

    // 1. Title link covered by a stretched overlay <a> pointing to the exact same href.
    const overlayLink = {
      tagName: "A",
      href: "https://www.reddit.com/r/Bitcoin/comments/abc/test/",
      innerText: "BTC Thread",
      closest: (sel) => (sel === "a" ? overlayLink : null),
      getRootNode: () => doc1,
    };
    const titleLink = {
      tagName: "A",
      href: "https://www.reddit.com/r/Bitcoin/comments/abc/test/",
      disabled: false,
      isContentEditable: false,
      labels: [],
      scrollIntoView: () => {},
      getBoundingClientRect: () => ({ left: 16, top: 380, right: 560, bottom: 400, width: 544, height: 20 }),
      getAttribute: () => null,
      contains: () => false,
      closest: (sel) => (sel === "a" ? titleLink : null),
      getRootNode: () => doc1,
    };
    const doc1 = {
      querySelector: (sel) => (sel === '[data-gaia-ref="g1e23"]' ? titleLink : null),
      querySelectorAll: () => [],
      elementFromPoint: () => overlayLink,
    };
    const probe1 = vm.runInNewContext(`(${PROBE_JS})`, {
      document: doc1,
      window: { innerWidth: 600, innerHeight: 800 },
      getComputedStyle: () => ({ visibility: "visible", display: "block" }),
      requestAnimationFrame: (cb) => setTimeout(cb, 0),
      setTimeout,
    });
    const hit1 = await probe1('[data-gaia-ref="g1e23"]');
    expect(hit1).toMatchObject({ tag: "a", x: 288, y: 390 });

    // 2. Stretched card link whose center (300, 350) is covered by an <img>, but top band is uncovered.
    const imgCover = {
      tagName: "IMG",
      innerText: "",
      closest: () => null,
      getRootNode: () => doc2,
    };
    const cardLink = {
      tagName: "A",
      href: "https://www.reddit.com/r/Bitcoin/comments/xyz/card/",
      disabled: false,
      isContentEditable: false,
      labels: [],
      scrollIntoView: () => {},
      getBoundingClientRect: () => ({ left: 0, top: 50, right: 600, bottom: 650, width: 600, height: 600 }),
      getAttribute: () => null,
      contains: () => false,
      closest: (sel) => (sel === "a" ? cardLink : null),
      getRootNode: () => doc2,
    };
    const doc2 = {
      querySelector: (sel) => (sel === '[data-gaia-ref="g1e20"]' ? cardLink : null),
      querySelectorAll: () => [],
      elementFromPoint: (_x, y) => (y > 100 ? imgCover : cardLink),
    };
    const probe2 = vm.runInNewContext(`(${PROBE_JS})`, {
      document: doc2,
      window: { innerWidth: 600, innerHeight: 800 },
      getComputedStyle: () => ({ visibility: "visible", display: "block" }),
      requestAnimationFrame: (cb) => setTimeout(cb, 0),
      setTimeout,
    });
    const hit2 = await probe2('[data-gaia-ref="g1e20"]');
    expect(hit2.tag).toBe("a");
    expect(hit2.y).toBeLessThanOrEqual(100);
  });

  test("upload attaches files directly to <input type=file> and via intercepted file chooser on styled upload buttons", async () => {
    const fs = require("fs");
    const os = require("os");
    const path = require("path");
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-upload-test-"));
    const f1 = path.join(tmpDir, "shot1.png");
    const f2 = path.join(tmpDir, "shot2.png");
    fs.writeFileSync(f1, "png1");
    fs.writeFileSync(f2, "png2");
    const realF1 = fs.realpathSync(f1);
    const realF2 = fs.realpathSync(f2);

    try {
      // 1. Direct <input type="file"> path (even when hidden).
      const directSent = [];
      const mainFrame = {
        parent: null,
        url: "https://chrome.google.com/webstore/devconsole/edit",
        executeJavaScript: jest.fn(async () => ({ found: true, isFile: true, multiple: true, disabled: false })),
      };
      const directCtx = {
        mainFrame,
        allowed: ["https://chrome.google.com"],
        send: jest.fn(async (method, params) => {
          directSent.push({ method, params });
          if (method === "Runtime.evaluate") return { result: { objectId: "obj-1" } };
          return {};
        }),
        rawSend: jest.fn(async (method, params) => {
          directSent.push({ method, params, raw: true });
          return {};
        }),
        exec: (frame, code) => frame.executeJavaScript(code, false),
        onPageEvent: jest.fn(() => () => {}),
      };
      await perform({
        ctx: directCtx,
        action: { kind: "upload", files: [f1, f2] },
        frame: mainFrame,
        selector: '[data-gaia-ref="g1e9"]',
      });
      expect(directSent).toContainEqual({
        method: "DOM.setFileInputFiles",
        params: { objectId: "obj-1", files: [realF1, realF2] },
      });

      // 2. Single-file <input type="file"> rejects multiple files cleanly.
      mainFrame.executeJavaScript.mockResolvedValueOnce({ found: true, isFile: true, multiple: false, disabled: false });
      await expect(
        perform({
          ctx: directCtx,
          action: { kind: "upload", files: [f1, f2] },
          frame: mainFrame,
          selector: '[data-gaia-ref="g1e9"]',
        })
      ).rejects.toThrow(/only one file/);

      // 3. Styled upload button ("Drop image here") triggers Page.fileChooserOpened interception.
      const btnSent = [];
      let chooserListener = null;
      const btnFrame = {
        parent: null,
        url: "https://chrome.google.com/webstore/devconsole/edit",
        executeJavaScript: jest.fn(async (code) => {
          if (code.includes("isFile")) return { found: true, isFile: false };
          return { x: 100, y: 200, tag: "button", type: "", editable: false };
        }),
      };
      let nextFrameOrigin = "https://chrome.google.com";
      let failGuardedSendAfterClick = false;
      const btnCtx = {
        mainFrame: btnFrame,
        allowed: ["https://chrome.google.com"],
        landing: jest.fn(async () => "https://chrome.google.com"),
        frameSite: jest.fn(() => "https://chrome.google.com"),
        send: jest.fn((method, params, sessionId) => {
          if (failGuardedSendAfterClick) throw new Error("dialog_open");
          btnSent.push({ method, params, sessionId });
          if (method === "Page.getFrameTree") {
            return Promise.resolve({
              frameTree: {
                frame: { id: "F-main", securityOrigin: nextFrameOrigin, url: `${nextFrameOrigin}/edit` },
                childFrames: [],
              },
            });
          }
          if (method === "Input.dispatchMouseEvent" && params.type === "mouseReleased" && chooserListener) {
            setImmediate(() => chooserListener({ frameId: "F-main", backendNodeId: 777, mode: "selectSingle" }));
          }
          return Promise.resolve({});
        }),
        rawSend: jest.fn((method, params, sessionId) => {
          btnSent.push({ method, params, sessionId, raw: true });
          return Promise.resolve({});
        }),
        exec: (frame, code) => frame.executeJavaScript(code, false),
        onPageEvent: jest.fn((method, fn) => {
          if (method === "Page.fileChooserOpened") chooserListener = fn;
          return () => { if (chooserListener === fn) chooserListener = null; };
        }),
      };
      await perform({
        ctx: btnCtx,
        action: { kind: "upload", files: [f1] },
        frame: btnFrame,
        selector: '[data-gaia-ref="g9e29"]',
      });
      expect(btnSent.some((c) => c.method === "Page.setInterceptFileChooserDialog" && c.params.enabled === true)).toBe(true);
      expect(btnSent.some((c) => c.method === "DOM.setFileInputFiles" && c.params.backendNodeId === 777 && c.params.files[0] === realF1)).toBe(true);
      expect(btnSent[btnSent.length - 1]).toMatchObject({
        method: "Page.setInterceptFileChooserDialog",
        params: { enabled: false },
        raw: true,
      });

      // 4. Rejects chooser opened by an unapproved frame origin AND still disables intercept via rawSend.
      nextFrameOrigin = "https://evil.example";
      btnSent.length = 0;
      await expect(
        perform({
          ctx: btnCtx,
          action: { kind: "upload", files: [f1] },
          frame: btnFrame,
          selector: '[data-gaia-ref="g9e29"]',
        })
      ).rejects.toThrow(/unapproved site/);
      expect(btnSent.some((c) => c.method === "DOM.setFileInputFiles")).toBe(false);
      expect(btnSent[btnSent.length - 1]).toMatchObject({
        method: "Page.setInterceptFileChooserDialog",
        params: { enabled: false },
        raw: true,
      });

      // 5. Even when guarded ctx.send throws synchronously (dialog opened mid-upload), rawSend still disables intercept.
      nextFrameOrigin = "https://chrome.google.com";
      btnSent.length = 0;
      btnCtx.send.mockImplementationOnce(() => Promise.resolve({})) // Page.enable
        .mockImplementationOnce(() => Promise.resolve({})) // DOM.enable
        .mockImplementationOnce(() => Promise.resolve({})) // setIntercept true
        .mockImplementationOnce(() => { failGuardedSendAfterClick = true; throw new Error("dialog_open"); });
      await expect(
        perform({
          ctx: btnCtx,
          action: { kind: "upload", files: [f1] },
          frame: btnFrame,
          selector: '[data-gaia-ref="g9e29"]',
        })
      ).rejects.toThrow(/dialog_open/);
      failGuardedSendAfterClick = false;
      expect(btnSent[btnSent.length - 1]).toMatchObject({
        method: "Page.setInterceptFileChooserDialog",
        params: { enabled: false },
        raw: true,
      });

      // 6. Rejects missing file or directory before touching the page.
      await expect(
        perform({
          ctx: btnCtx,
          action: { kind: "upload", files: [tmpDir] },
          frame: btnFrame,
          selector: '[data-gaia-ref="g9e29"]',
        })
      ).rejects.toThrow(/not a regular file/);
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });
});

describe("settle waits for SPA in-page hydration", () => {
  test("runs DOM-quiet wait when did-navigate-in-page fires during settle", async () => {
    const { host, wc } = makeHost();
    wc.mainFrame.executeJavaScript.mockResolvedValue(true);
    const settling = host.settle(wc);
    wc.emit("did-navigate-in-page", {}, "https://app.test/profile", true);
    await settling;
    const domQuietCall = wc.mainFrame.executeJavaScript.mock.calls.find(([code]) =>
      String(code).includes("MutationObserver")
    );
    expect(domQuietCall).toBeTruthy();
  });

  test("skips DOM-quiet script when no in-page navigation occurs", async () => {
    const { host, wc } = makeHost();
    wc.mainFrame.executeJavaScript.mockClear();
    await host.settle(wc);
    const domQuietCall = wc.mainFrame.executeJavaScript.mock.calls.find(([code]) =>
      String(code).includes("MutationObserver")
    );
    expect(domQuietCall).toBeUndefined();
  });
});
