// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Live GAIA agent cursor: isolated-world injection, closed shadow root visuals,
 * glide + click ripple, per-tab position tracking, immediate hide on Pause or
 * Private, clean screenshots, tab cleanup, and graceful CDP failure handling.
 */

const path = require("path");
const vm = require("vm");
const { EventEmitter } = require("events");
const { BrowserWindow } = require("electron");

const PANE = path.resolve(__dirname, "..", "..", "src", "gaia", "apps", "webui", "services", "browser-pane");
const { AgentCursor, WORLD_SOURCE } = require(path.join(PANE, "cursor.cjs"));
const { ACT_LINGER_MS, PaneHost } = require(path.join(PANE, "pane-host.cjs"));
const { devServerOrigins } = require(path.join(PANE, "bridge-server.cjs"));

const APP = devServerOrigins(5000);
const TARGET = { frameId: null, selector: '[data-gaia-ref="g1e1"]' };
const POINT = { x: 140, y: 80, tag: "button", type: "button", editable: false };

function fakeCdp() {
  let nextCtx = 100;
  const cdp = {
    send: jest.fn((method) => {
      if (method === "Page.getFrameTree") return Promise.resolve({ frameTree: { frame: { id: "frame-main" } } });
      if (method === "Page.createIsolatedWorld") return Promise.resolve({ executionContextId: ++nextCtx });
      if (method === "Runtime.evaluate") return Promise.resolve({ result: { value: true } });
      return Promise.resolve({});
    }),
    onNavigationStarted: jest.fn(),
    logs: jest.fn(),
    screenshot: jest.fn(() => Promise.resolve(Buffer.from("png"))),
    landingOrigin: jest.fn(() => Promise.resolve("http://127.0.0.1:5000")),
    shownUnapprovedSites: jest.fn(() => Promise.resolve([])),
  };
  return cdp;
}

const evalCalls = (cdp) =>
  cdp.send.mock.calls.filter(([m]) => m === "Runtime.evaluate").map(([, p]) => p);

describe("AgentCursor", () => {
  test("injects into an isolated world once, tracks lastPos across moves, and pulses", async () => {
    const cdp = fakeCdp();
    const cursor = new AgentCursor(cdp, { glideMs: 0, pulseMs: 0 });

    await cursor.moveTo(120, 60, { label: "Clicking" });
    expect(cdp.send).toHaveBeenCalledWith("Page.getFrameTree");
    expect(cdp.send).toHaveBeenCalledWith(
      "Page.createIsolatedWorld",
      expect.objectContaining({ frameId: "frame-main", grantUniveralAccess: false })
    );
    expect(cursor.lastPos).toEqual({ x: 120, y: 60 });
    expect(cursor.visible).toBe(true);

    await cursor.pulse(120, 60);
    await cursor.moveTo(260, 180, { label: "Typing" });

    // Only one isolated world created across multiple moves and pulses.
    expect(cdp.send.mock.calls.filter(([m]) => m === "Page.createIsolatedWorld")).toHaveLength(1);
    const exprs = evalCalls(cdp).map((p) => p.expression);
    expect(exprs[0]).toContain("startAgentCursor");
    expect(exprs[0]).toContain("data:image/png;base64,");
    expect(exprs[1]).toContain('"x":120,"y":60');
    expect(exprs[1]).toContain('"label":"Clicking"');
    expect(exprs[2]).toContain('.pulse({"x":120,"y":60})');
    expect(exprs[3]).toContain('"x":260,"y":180,"fromX":120,"fromY":60');
    expect(exprs[3]).toContain('"label":"Typing"');
  });

  test("re-injects cleanly after navigation or stale execution context", async () => {
    const cdp = fakeCdp();
    const cursor = new AgentCursor(cdp, { glideMs: 0, pulseMs: 0 });
    await cursor.moveTo(50, 50, { label: "GAIA" });
    expect(cursor.contextId).toBe(101);

    cursor.onNavigationStarted();
    expect(cursor.contextId).toBeNull();
    expect(cursor.visible).toBe(false);

    await cursor.moveTo(90, 90, { label: "Clicking" });
    expect(cursor.contextId).toBe(102);
    expect(cdp.send.mock.calls.filter(([m]) => m === "Page.createIsolatedWorld")).toHaveLength(2);
  });

  test("withHidden hides overlay before callback and restores it after, even on error", async () => {
    const cdp = fakeCdp();
    const cursor = new AgentCursor(cdp, { glideMs: 0, pulseMs: 0 });
    await cursor.moveTo(100, 100, { label: "Clicking" });
    cdp.send.mockClear();

    const order = [];
    const result = await cursor.withHidden(async () => {
      order.push("capture");
      return "shot-bytes";
    });
    expect(result).toBe("shot-bytes");
    expect(order).toEqual(["capture"]);
    const exprs = evalCalls(cdp).map((p) => p.expression);
    expect(exprs[0]).toContain("setVisible(false)");
    expect(exprs[1]).toContain("setVisible(true)");

    cdp.send.mockClear();
    await expect(
      cursor.withHidden(async () => {
        throw new Error("boom");
      })
    ).rejects.toThrow("boom");
    const afterErr = evalCalls(cdp).map((p) => p.expression);
    expect(afterErr[0]).toContain("setVisible(false)");
    expect(afterErr[1]).toContain("setVisible(true)");
  });

  test("fails gracefully when CDP is unavailable or rejects mid-animation", async () => {
    const cdp = {
      send: jest.fn(() => Promise.reject(new Error("DevTools protocol is not attached"))),
    };
    const cursor = new AgentCursor(cdp, { glideMs: 0, pulseMs: 0 });

    await expect(cursor.moveTo(100, 200, { label: "Clicking" })).resolves.toBeUndefined();
    await expect(cursor.pulse(100, 200)).resolves.toBeUndefined();
    await expect(cursor.hide({ immediate: true })).resolves.toBeUndefined();
    await expect(cursor.dispose()).resolves.toBeUndefined();
    expect(cursor.lastPos).toEqual({ x: 100, y: 200 });
    expect(cursor.visible).toBe(false);
  });

  test("cursor-world.js mounts a closed shadow root on gaia-agent-cursor and handles move, pulse, hide, destroy", () => {
    const makeClassList = () => {
      const set = new Set();
      return {
        add: (c) => set.add(c),
        remove: (c) => set.delete(c),
        toggle: (c, force) => (force === undefined ? (set.has(c) ? set.delete(c) : set.add(c)) : force ? set.add(c) : set.delete(c)),
        has: (c) => set.has(c),
      };
    };
    const makeEl = (tag) => {
      const el = {
        tagName: tag.toUpperCase(),
        style: { cssText: "", display: "block", transform: "", left: "", top: "", width: "", height: "" },
        classList: makeClassList(),
        textContent: "",
        offsetWidth: 10,
        removed: false,
        children: [],
        attrs: {},
        setAttribute(k, v) {
          this.attrs[k] = String(v);
          if (k === "class") String(v).split(/\s+/).filter(Boolean).forEach((c) => this.classList.add(c));
        },
        appendChild(child) {
          this.children.push(child);
          return child;
        },
        remove() {
          this.removed = true;
        },
      };
      return el;
    };
    // Pages that enforce Trusted Types (Google's consoles) refuse string HTML; the cursor must not use it.
    const refuseHtml = (obj) =>
      Object.defineProperty(obj, "innerHTML", {
        set() {
          throw new TypeError("This document requires 'TrustedHTML' assignment.");
        },
      });
    const walk = (node, out = []) => {
      for (const c of node.children || []) {
        if (c && c.classList) out.push(c);
        walk(c, out);
      }
      return out;
    };
    const find = (node, sel) => walk(node).filter((n) => n.classList.has(sel.replace(/^\./, "")));

    let attachedShadowMode = null;
    let hostAppended = null;
    let shadow = null;

    const host = makeEl("gaia-agent-cursor");
    host.attachShadow = ({ mode }) => {
      attachedShadowMode = mode;
      shadow = refuseHtml({
        children: [],
        appendChild(child) {
          this.children.push(child);
          return child;
        },
        querySelector: (sel) => find(shadow, sel)[0] || null,
        querySelectorAll: (sel) => find(shadow, sel),
      });
      return shadow;
    };

    const targetButton = {
      getBoundingClientRect: () => ({ left: 100, top: 60, width: 80, height: 32 }),
    };

    const timers = [];
    const sandbox = {
      globalThis: {},
      setTimeout: (fn) => timers.push(fn),
      clearTimeout: () => {},
      window: { innerWidth: 1024, innerHeight: 768, addEventListener: () => {}, removeEventListener: () => {} },
      document: {
        createElement: (tag) => (tag === "gaia-agent-cursor" ? host : refuseHtml(makeEl(tag))),
        createElementNS: (_ns, tag) => refuseHtml(makeEl(tag)),
        createTextNode: (text) => ({ nodeType: 3, textContent: text }),
        documentElement: {
          appendChild: (node) => {
            hostAppended = node;
          },
        },
        body: {},
        elementFromPoint: () => targetButton,
      },
    };
    sandbox.globalThis = sandbox;

    const ok = vm.runInNewContext(`(${WORLD_SOURCE})({ eyesSheetUrl: "data:image/png;base64,AA==" })`, sandbox);
    expect(ok).toBe(true);
    expect(attachedShadowMode).toBe("closed");
    expect(hostAppended).toBe(host);
    expect(host.style.cssText).toContain("all:initial");
    expect(host.style.cssText).toContain("pointer-events:none");
    expect(host.style.cssText).toContain("z-index:2147483647");
    const [ring, ripple, cursorEl, pillEl, eyesEl, dotEl, labelEl] = [
      ".ring",
      ".ripple",
      ".cursor",
      ".pill",
      ".eyes",
      ".dot",
      ".label",
    ].map((sel) => shadow.querySelector(sel));
    expect(shadow.querySelectorAll(".trail-dot")).toHaveLength(4);
    expect(walk(shadow).some((n) => n.tagName === "STYLE" && n.textContent.includes(".ring{"))).toBe(true);
    expect(eyesEl.style.maskImage).toContain("data:image/png;base64,AA==");

    const api = sandbox.__gaiaAgentCursor;
    api.move({ x: 140, y: 76, fromX: 20, fromY: 20, label: "Clicking", showRing: true });
    expect(labelEl.textContent).toBe("Clicking");
    expect(cursorEl.classList.has("visible")).toBe(true);
    expect(cursorEl.style.transform).toBe("translate3d(140px, 76px, 0)");
    expect(ring.classList.has("visible")).toBe(true);
    expect(ring.style.left).toBe("100px");
    expect(ring.style.width).toBe("80px");

    api.pulse({ x: 140, y: 76 });
    expect(ripple.classList.has("active")).toBe(true);
    expect(ripple.style.left).toBe("140px");

    api.setStatus({ label: "Thinking...", thinking: true });
    expect(labelEl.textContent).toBe("Thinking...");
    expect(dotEl.classList.has("thinking")).toBe(true);
    expect(cursorEl.classList.has("visible")).toBe(true);

    api.hide({ immediate: true });
    expect(cursorEl.classList.has("visible")).toBe(false);
    expect(ring.classList.has("visible")).toBe(false);
    expect(host.style.display).toBe("none");

    // Calling setStatus while hidden shows the cursor in the viewport with the thinking pulse and read eyes.
    api.setStatus({ label: "Observing page...", thinking: true, eyes: "read" });
    expect(labelEl.textContent).toBe("Observing page...");
    expect(cursorEl.classList.has("visible")).toBe(true);
    expect(cursorEl.classList.has("floating")).toBe(true);
    expect(dotEl.classList.has("thinking")).toBe(true);
    expect(pillEl.classList.has("thinking")).toBe(true);
    expect(eyesEl.style.maskPosition).toBeTruthy();
    expect(host.style.display).toBe("block");

    // Hiding fades out first, then takes the box away unless the cursor is back by then.
    api.hide({});
    expect(host.style.display).toBe("block");
    api.setStatus({ label: "Thinking..." });
    timers.splice(0).forEach((fn) => fn());
    expect(host.style.display).toBe("block");
    api.hide({});
    timers.splice(0).forEach((fn) => fn());
    expect(host.style.display).toBe("none");

    api.destroy();
    expect(host.removed).toBe(true);
    expect(sandbox.__gaiaAgentCursor).toBeUndefined();
  });

  test("cursor-world.js avoids inline <style> tags via adoptedStyleSheets and sets explicit SVG dimensions for strict style-src CSP", () => {
    const makeClassList = () => {
      const set = new Set();
      return {
        add: (c) => set.add(c),
        remove: (c) => set.delete(c),
        toggle: (c, force) => (force === undefined ? (set.has(c) ? set.delete(c) : set.add(c)) : force ? set.add(c) : set.delete(c)),
        has: (c) => set.has(c),
      };
    };
    const styleAttrCalls = [];
    const makeEl = (tag) => ({
      tagName: tag.toUpperCase(),
      style: { cssText: "", display: "block", transform: "", left: "", top: "", width: "", height: "" },
      classList: makeClassList(),
      textContent: "",
      offsetWidth: 10,
      removed: false,
      children: [],
      attrs: {},
      setAttribute(k, v) {
        if (k.toLowerCase() === "style") styleAttrCalls.push({ tag, v });
        this.attrs[k] = String(v);
        if (k === "class") String(v).split(/\s+/).filter(Boolean).forEach((c) => this.classList.add(c));
      },
      appendChild(child) {
        this.children.push(child);
        return child;
      },
      remove() {
        this.removed = true;
      },
    });
    const walk = (node, out = []) => {
      for (const c of node.children || []) {
        if (c && c.classList) out.push(c);
        walk(c, out);
      }
      return out;
    };
    const find = (node, sel) => walk(node).filter((n) => n.classList.has(sel.replace(/^\./, "")));

    class FakeCSSStyleSheet {
      constructor() {
        this.cssText = "";
      }
      replaceSync(css) {
        this.cssText = String(css);
      }
    }

    let shadow = null;
    const host = makeEl("gaia-agent-cursor");
    host.attachShadow = () => {
      shadow = {
        children: [],
        adoptedStyleSheets: [],
        appendChild(child) {
          // Simulate strict "style-src 'self'" CSP where inline <style> tags are blocked.
          this.children.push(child);
          return child;
        },
        querySelector: (sel) => find(shadow, sel)[0] || null,
        querySelectorAll: (sel) => find(shadow, sel),
      };
      return shadow;
    };

    const sandbox = {
      globalThis: {},
      CSSStyleSheet: FakeCSSStyleSheet,
      window: { innerWidth: 1024, innerHeight: 768, addEventListener: () => {}, removeEventListener: () => {} },
      document: {
        createElement: (tag) => (tag === "gaia-agent-cursor" ? host : makeEl(tag)),
        createElementNS: (_ns, tag) => makeEl(tag),
        createTextNode: (text) => ({ nodeType: 3, textContent: text }),
        documentElement: { appendChild: () => {} },
        body: {},
        elementFromPoint: () => null,
      },
    };
    sandbox.globalThis = sandbox;

    const ok = vm.runInNewContext(`(${WORLD_SOURCE})({ eyesSheetUrl: "" })`, sandbox);
    expect(ok).toBe(true);

    // Adopted constructable stylesheet is used instead of an inline <style> tag.
    expect(walk(shadow).filter((n) => n.tagName === "STYLE")).toHaveLength(0);
    expect(styleAttrCalls).toHaveLength(0);
    expect(shadow.adoptedStyleSheets).toHaveLength(1);
    const css = shadow.adoptedStyleSheets[0].cssText;
    expect(css).toContain(":host{");
    expect(css).toContain("pointer-events:none");
    expect(css).toContain("z-index:2147483647");
    expect(css).toContain(".pointer{");
    expect(css).toContain("width:24px");
    expect(css).toContain("height:24px");
    expect(css).toContain(".pill{");

    // Both SVGs carry explicit width/height attributes so they can never blow up to viewport width.
    const pointerSvg = shadow.querySelector(".pointer");
    const eyesFallbackSvg = shadow.querySelector(".eyes-fallback");
    expect(pointerSvg.attrs).toMatchObject({ width: "24", height: "24", viewBox: "0 0 24 24" });
    expect(eyesFallbackSvg.attrs).toMatchObject({ width: "16", height: "16", viewBox: "0 0 16 16" });

    // Positioning, status, visibility, and teardown still work under strict CSP.
    const api = sandbox.__gaiaAgentCursor;
    const cursorEl = shadow.querySelector(".cursor");
    const labelEl = shadow.querySelector(".label");
    api.move({ x: 200, y: 120, label: "Inspecting" });
    expect(cursorEl.classList.has("visible")).toBe(true);
    expect(cursorEl.style.transform).toBe("translate3d(200px, 120px, 0)");
    expect(labelEl.textContent).toBe("Inspecting");
    api.setVisible(false);
    expect(host.style.display).toBe("none");
    api.setVisible(true);
    expect(host.style.display).toBe("block");
    api.destroy();
    expect(host.removed).toBe(true);
  });
});

describe("PaneHost cursor lifecycle", () => {
  function makeHost({ cdpOverride, locale } = {}) {
    const ses = new EventEmitter();
    ses.cookies = { get: jest.fn(() => Promise.resolve([])) };
    const cdps = [];
    const cursors = [];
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
      locale,
      createCdp: (wcArg) => {
        const cdp = cdpOverride ? cdpOverride(wcArg) : fakeCdp();
        cdps.push(cdp);
        return cdp;
      },
      createCursor: (cdp) => {
        const cur = new AgentCursor(cdp, { glideMs: 0, pulseMs: 0 });
        cursors.push(cur);
        return cur;
      },
    });
    host.setView("chat-1", false);
    host.openTab("http://127.0.0.1:5000/app.html");
    const tab = host.tabs.get(host.activeTabId);
    const wc = tab.view.webContents;
    wc.mainFrame.executeJavaScript.mockImplementation((code) =>
      Promise.resolve(code.includes("scrollIntoView") ? POINT : true)
    );
    return { host, tab, wc, cdp: cdps[0], cursor: cursors[0] };
  }

  test("agentAct glides and pulses before clicking, lingers between steps, then fades cursor after ACT_LINGER_MS", async () => {
    jest.useFakeTimers();
    try {
      const { host, cdp } = makeHost();
      jest.spyOn(host, "settle").mockResolvedValue(undefined);
      await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);

      const callsBefore = cdp.send.mock.calls.map(([m, p]) =>
        m === "Runtime.evaluate" ? `eval:${p.expression}` : `${m}:${p && p.type}`
      );
      const moveIdx = callsBefore.findIndex((c) => c.includes(".move("));
      const pulseIdx = callsBefore.findIndex((c) => c.includes(".pulse("));
      const clickIdx = callsBefore.findIndex((c) => c === "Input.dispatchMouseEvent:mousePressed");

      expect(moveIdx).toBeGreaterThan(-1);
      expect(pulseIdx).toBeGreaterThan(moveIdx);
      expect(clickIdx).toBeGreaterThan(pulseIdx);
      expect(callsBefore.some((c) => c.includes(".hide("))).toBe(false);

      jest.advanceTimersByTime(ACT_LINGER_MS);
      await Promise.resolve();
      await Promise.resolve();

      const callsAfter = cdp.send.mock.calls.map(([m, p]) =>
        m === "Runtime.evaluate" ? `eval:${p.expression}` : `${m}:${p && p.type}`
      );
      const hideIdx = callsAfter.findIndex((c) => c.includes(".hide("));
      expect(hideIdx).toBeGreaterThan(clickIdx);
    } finally {
      jest.useRealTimers();
    }
  });

  test("setControl('user') and setControl('private') immediately hide the cursor", async () => {
    const { host, tab, cursor } = makeHost();
    const hideSpy = jest.spyOn(cursor, "hide");
    await cursor.moveTo(80, 90, { label: "Clicking" });

    host.setControl(tab.state.id, "user");
    expect(hideSpy).toHaveBeenCalledWith({ immediate: true });

    hideSpy.mockClear();
    await cursor.moveTo(80, 90, { label: "Clicking" });
    host.setControl(tab.state.id, "private");
    expect(hideSpy).toHaveBeenCalledWith({ immediate: true });
  });

  test("agentScreenshot hides the cursor during capture so screenshots stay clean", async () => {
    const { host, cdp, cursor } = makeHost();
    const { nativeImage } = require("electron");
    const image = { getSize: () => ({ width: 800, height: 600 }), toPNG: () => Buffer.from("png"), resize: () => image };
    nativeImage.createFromBuffer = jest.fn(() => image);

    await cursor.moveTo(100, 100, { label: "Clicking" });
    cdp.send.mockClear();

    const events = [];
    const origSend = cdp.send.getMockImplementation();
    cdp.send.mockImplementation((method, params) => {
      if (method === "Runtime.evaluate" && params.expression.includes("setVisible(false)")) events.push("hide");
      if (method === "Runtime.evaluate" && params.expression.includes("setVisible(true)")) events.push("show");
      return origSend(method, params);
    });
    cdp.screenshot.mockImplementation(() => {
      events.push("screenshot");
      return Promise.resolve(Buffer.from("png"));
    });

    await host.agentScreenshot("chat-1", null, null, 1280, APP);
    expect(events).toEqual(["hide", "screenshot", "show"]);
  });

  test("closing a tab or disposing PaneHost cleans up the cursor", async () => {
    const { host, tab, cursor } = makeHost();
    const disposeSpy = jest.spyOn(cursor, "dispose");
    await cursor.moveTo(10, 20, { label: "GAIA" });

    host.closeTab(tab.state.id);
    expect(disposeSpy).toHaveBeenCalledTimes(1);
    expect(cursor.disposed).toBe(true);

    const next = host.tabs.get(host.activeTabId);
    host.navigate(next.state.id, "http://127.0.0.1:5000/second.html");
    const secondDispose = jest.spyOn(next.cursor, "dispose");
    host.dispose();
    expect(secondDispose).toHaveBeenCalledTimes(1);
  });

  test("CDP failure in cursor overlay never fails an agentAct call", async () => {
    const { host, cdp } = makeHost({
      cdpOverride: () => ({
        send: jest.fn((method) => {
          if (method.startsWith("Input.")) return Promise.resolve({});
          return Promise.reject(new Error("CDP detached"));
        }),
        onNavigationStarted: jest.fn(),
        logs: jest.fn(),
        screenshot: jest.fn(),
        landingOrigin: jest.fn(() => Promise.resolve("http://127.0.0.1:5000")),
        shownUnapprovedSites: jest.fn(() => Promise.resolve([])),
      }),
    });

    await expect(host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP)).resolves.toMatchObject({
      url: "http://127.0.0.1:5000/app.html",
    });
    expect(cdp.send.mock.calls.filter(([m]) => m.startsWith("Input."))).toHaveLength(3);
  });

  test("hide called while setStatus is still injecting immediately hides once injection finishes", async () => {
    let releaseFrameTree;
    const cdp = {
      send: jest.fn((method) => {
        if (method === "Page.getFrameTree") {
          return new Promise((resolve) => {
            releaseFrameTree = () => resolve({ frameTree: { frame: { id: "F1" } } });
          });
        }
        if (method === "Page.createIsolatedWorld") return Promise.resolve({ executionContextId: 7 });
        return Promise.resolve({ result: { value: true } });
      }),
    };
    const cursor = new AgentCursor(cdp, { glideMs: 0, pulseMs: 0 });
    const statusPromise = cursor.setStatus("Observing page...", { thinking: true, eyes: "read" });
    await cursor.hide({ immediate: true });
    releaseFrameTree();
    await statusPromise;

    const evals = cdp.send.mock.calls.filter(([m]) => m === "Runtime.evaluate").map(([, p]) => p.expression);
    expect(evals.some((expr) => expr.includes('.hide({"immediate":true})'))).toBe(true);
    expect(cursor.visible).toBe(false);
  });

  test("concurrent setStatus calls deduplicate injection and keep the latest Thinking status", async () => {
    let releaseFrameTree;
    const cdp = {
      send: jest.fn((method) => {
        if (method === "Page.getFrameTree") {
          return new Promise((resolve) => {
            releaseFrameTree = () => resolve({ frameTree: { frame: { id: "F1" } } });
          });
        }
        if (method === "Page.createIsolatedWorld") return Promise.resolve({ executionContextId: 9 });
        return Promise.resolve({ result: { value: true } });
      }),
    };
    const cursor = new AgentCursor(cdp, { glideMs: 0, pulseMs: 0 });
    const p1 = cursor.setStatus("Observing page...", { thinking: true, eyes: "read" });
    const p2 = cursor.setStatus("Thinking...", { thinking: true, eyes: "think" });
    releaseFrameTree();
    await Promise.all([p1, p2]);

    expect(cdp.send.mock.calls.filter(([m]) => m === "Page.createIsolatedWorld")).toHaveLength(1);
    const statusEvals = cdp.send.mock.calls
      .filter(([m, p]) => m === "Runtime.evaluate" && p.expression.includes(".setStatus("))
      .map(([, p]) => p.expression);
    expect(statusEvals).toHaveLength(1);
    expect(statusEvals[0]).toContain('"label":"Thinking..."');
    expect(statusEvals[0]).toContain('"eyes":"think"');
  });

  test.each([
    ["de-DE", "Denkt nach...", "Liest die Seite..."],
    ["es-419", "Pensando...", "Leyendo la página..."],
    ["pt-BR", "Pensando...", "Lendo a página..."],
    ["ar", "جارٍ التفكير...", "جارٍ قراءة الصفحة..."],
    ["en-US", "Thinking...", "Observing page..."],
    ["fr-FR", "Thinking...", "Observing page..."],
  ])("the cursor's own labels follow the OS language: %s", async (locale, thinking, observing) => {
    const { host, tab, wc, cursor } = makeHost({ locale });
    const setStatus = jest.spyOn(cursor, "setStatus").mockResolvedValue(undefined);
    jest.spyOn(host, "settle").mockResolvedValue(undefined);
    await host.agentAct("chat-1", null, { kind: "click" }, TARGET, APP);
    expect(setStatus.mock.calls.map(([label]) => label)).toEqual([thinking]);
    wc.mainFrame.executeJavaScript.mockResolvedValue({ ok: true });
    await host.agentEvaluate("chat-1", tab.state.id, "() => ({ ok: true })", null, "main", APP);
    expect(setStatus.mock.calls.map(([label]) => label)).toEqual([thinking, observing, thinking]);
    host.dispose();
  });

  test("agentEvaluate with label transitions cursor to Thinking and lingers for ACT_LINGER_MS", async () => {
    jest.useFakeTimers();
    try {
      const { host, tab, wc, cursor } = makeHost();
      const setStatusSpy = jest.spyOn(cursor, "setStatus").mockResolvedValue(undefined);
      const hideSpy = jest.spyOn(cursor, "hide").mockResolvedValue(undefined);
      wc.mainFrame.executeJavaScript.mockResolvedValue({ ok: true });

      await host.agentEvaluate("chat-1", tab.state.id, "() => ({ ok: true })", null, "main", ["http://127.0.0.1:5000"], "Observing page...");
      expect(setStatusSpy).toHaveBeenNthCalledWith(1, "Observing page...", { thinking: true, eyes: "read" });
      expect(setStatusSpy).toHaveBeenNthCalledWith(2, "Thinking...", { thinking: true, eyes: "think" });

      // Does not hide after 1.5s BUSY_LINGER_MS; lingers for ACT_LINGER_MS while LLM thinks.
      jest.advanceTimersByTime(ACT_LINGER_MS - 1);
      expect(hideSpy).not.toHaveBeenCalled();

      jest.advanceTimersByTime(1);
      expect(hideSpy).toHaveBeenCalledWith({ immediate: false });
    } finally {
      jest.useRealTimers();
    }
  });
});
