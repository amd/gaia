// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The live GAIA agent cursor on one pane tab. cursor-world.js runs in a CDP
 * isolated world and renders a pointer, pill label, target highlight ring, and
 * click ripple inside a closed shadow root. Every operation fails gracefully
 * when CDP is unavailable or the page navigates mid-animation, so cursor
 * visuals can never cause an agent action to fail.
 */

"use strict";

const crypto = require("crypto");
const fs = require("fs");
const path = require("path");

const WORLD_SOURCE = fs.readFileSync(path.join(__dirname, "cursor-world.js"), "utf8");
const EYES_SHEET_DATA_URL = (() => {
  try {
    const pngPath = path.join(__dirname, "..", "..", "src", "assets", "gaia-eyes.png");
    const buf = fs.readFileSync(pngPath);
    return `data:image/png;base64,${buf.toString("base64")}`;
  } catch (err) {
    console.error("The browser cursor falls back to plain eyes:", err);
    return null;
  }
})();
/** What the cursor says when the agent sent no label of its own. */
const LABELS = {
  en: { thinking: "Thinking...", observing: "Observing page..." },
  ar: { thinking: "جارٍ التفكير...", observing: "جارٍ قراءة الصفحة..." },
  pt: { thinking: "Pensando...", observing: "Lendo a página..." },
  es: { thinking: "Pensando...", observing: "Leyendo la página..." },
  de: { thinking: "Denkt nach...", observing: "Liest die Seite..." },
};

/** The cursor's labels for an OS locale such as "ar-EG"; English for any language without them. */
function cursorLabels(locale) {
  const lang = String(locale || "").toLowerCase().split(/[-_]/)[0];
  return LABELS[lang] || LABELS.en;
}

const DEFAULT_GLIDE_MS = 420;
const DEFAULT_PULSE_MS = 220;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

class AgentCursor {
  /**
   * @param {import("./cdp-session.cjs").TabCdp} cdp
   * @param {{ glideMs?: number, pulseMs?: number }} [opts]
   */
  constructor(cdp, opts = {}) {
    this.cdp = cdp;
    this.glideMs = typeof opts.glideMs === "number" ? opts.glideMs : DEFAULT_GLIDE_MS;
    this.pulseMs = typeof opts.pulseMs === "number" ? opts.pulseMs : DEFAULT_PULSE_MS;
    this.worldName = `gaia-agent-cursor-${crypto.randomBytes(6).toString("hex")}`;
    /** @type {number | null} */
    this.contextId = null;
    /** @type {{ x: number, y: number } | null} */
    this.lastPos = null;
    this.visible = false;
    this.hideEpoch = 0;
    this.statusSeq = 0;
    this.injectingPromise = null;
    this.disposed = false;
  }

  /** Inject cursor-world.js into an isolated world on the main frame. Returns false if unavailable. */
  async ensureInjected() {
    if (this.disposed || !this.cdp || typeof this.cdp.send !== "function") return false;
    if (this.contextId !== null) return true;
    if (this.injectingPromise) return this.injectingPromise;
    this.injectingPromise = (async () => {
      try {
        const tree = await this.cdp.send("Page.getFrameTree");
        const frameId = tree && tree.frameTree && tree.frameTree.frame && tree.frameTree.frame.id;
        if (!frameId) return false;
        const world = await this.cdp.send("Page.createIsolatedWorld", {
          frameId,
          worldName: this.worldName,
          grantUniveralAccess: false,
        });
        if (!world || typeof world.executionContextId !== "number") return false;
        this.contextId = world.executionContextId;
        await this.evalInWorld(`(${WORLD_SOURCE})(${JSON.stringify({ eyesSheetUrl: EYES_SHEET_DATA_URL })})`);
        return true;
      } catch {
        this.contextId = null;
        return false;
      } finally {
        this.injectingPromise = null;
      }
    })();
    return this.injectingPromise;
  }

  async evalInWorld(expression) {
    const res = await this.cdp.send("Runtime.evaluate", {
      expression,
      contextId: this.contextId,
      returnByValue: true,
    });
    if (res && res.exceptionDetails) {
      const d = res.exceptionDetails;
      throw new Error((d.exception && d.exception.description) || d.text || "cursor script failed");
    }
    return res && res.result ? res.result.value : undefined;
  }

  async invoke(method, arg) {
    if (this.disposed || !this.cdp) return false;
    const expr = `globalThis.__gaiaAgentCursor && globalThis.__gaiaAgentCursor.${method}(${JSON.stringify(arg)})`;
    if (this.contextId === null) {
      const ok = await this.ensureInjected();
      if (!ok) return false;
    }
    try {
      const val = await this.evalInWorld(expr);
      if (val === true) return true;
      // Isolated world may exist without our cursor (e.g. after navigation); re-inject once.
      this.contextId = null;
      const reinjected = await this.ensureInjected();
      if (!reinjected) return false;
      return (await this.evalInWorld(expr)) === true;
    } catch {
      this.contextId = null;
      const reinjected = await this.ensureInjected();
      if (!reinjected) return false;
      try {
        return (await this.evalInWorld(expr)) === true;
      } catch {
        this.contextId = null;
        return false;
      }
    }
  }

  /**
   * Smoothly glide the cursor to (x, y) and wait for the CSS transition.
   *
   * @param {number} x
   * @param {number} y
   * @param {{ label?: string, rect?: { x: number, y: number, width: number, height: number } | null, showRing?: boolean }} [opts]
   */
  async moveTo(x, y, opts = {}) {
    if (this.disposed) return;
    const epoch = this.hideEpoch;
    const tx = Math.round(Number(x) || 0);
    const ty = Math.round(Number(y) || 0);
    const from = this.lastPos || { x: Math.max(0, tx - 40), y: Math.max(0, ty - 40) };
    const moved = await this.invoke("move", {
      x: tx,
      y: ty,
      fromX: from.x,
      fromY: from.y,
      label: opts.label || "GAIA",
      rect: opts.rect || null,
      showRing: opts.showRing !== false,
      durationMs: this.glideMs,
      eyes: opts.eyes || "tool",
      mode: opts.mode || "click",
    });
    this.lastPos = { x: tx, y: ty };
    if (!moved) return;
    if (this.hideEpoch !== epoch || this.disposed) {
      await this.evalInWorld('globalThis.__gaiaAgentCursor && globalThis.__gaiaAgentCursor.hide({"immediate":true})').catch(() => {});
      return;
    }
    this.visible = true;
    if (this.glideMs > 0) await sleep(this.glideMs);
  }

  /** Trigger the click ripple animation at (x, y) (or lastPos). */
  async pulse(x, y) {
    if (this.disposed) return;
    const pos =
      typeof x === "number" && typeof y === "number"
        ? { x: Math.round(x), y: Math.round(y) }
        : this.lastPos;
    if (!pos) return;
    const ok = await this.invoke("pulse", pos);
    if (ok && this.pulseMs > 0) await sleep(this.pulseMs);
  }

  /** Update the cursor pill label immediately (and show the cursor if hidden) without gliding. */
  async setStatus(label, { thinking = false, eyes } = {}) {
    if (this.disposed) return;
    const epoch = this.hideEpoch;
    const seq = ++this.statusSeq;
    const ready = await this.ensureInjected();
    if (!ready) return;
    if (this.hideEpoch !== epoch || this.disposed) {
      await this.evalInWorld('globalThis.__gaiaAgentCursor && globalThis.__gaiaAgentCursor.hide({"immediate":true})').catch(() => {});
      return;
    }
    if (this.statusSeq !== seq) return;
    const ok = await this.invoke("setStatus", {
      label: label || "GAIA",
      thinking: Boolean(thinking),
      eyes: eyes || (thinking ? "think" : "read"),
    });
    if (!ok) return;
    if (this.hideEpoch !== epoch || this.disposed) {
      await this.evalInWorld('globalThis.__gaiaAgentCursor && globalThis.__gaiaAgentCursor.hide({"immediate":true})').catch(() => {});
      return;
    }
    this.visible = true;
  }

  /** Fade out (default) or immediately hide the cursor overlay. */
  async hide({ immediate = false } = {}) {
    this.hideEpoch += 1;
    if (this.contextId === null && !this.visible) return;
    this.visible = false;
    if (this.contextId === null || !this.cdp) return;
    try {
      await this.evalInWorld(`globalThis.__gaiaAgentCursor && globalThis.__gaiaAgentCursor.hide(${JSON.stringify({ immediate })})`);
    } catch {
      this.contextId = null;
    }
  }

  /** Run `fn` with the cursor overlay hidden (display:none), restoring it if it was visible. */
  async withHidden(fn) {
    const wasVisible = this.visible;
    const hadContext = this.contextId !== null;
    if (hadContext) {
      await this.evalInWorld("globalThis.__gaiaAgentCursor && globalThis.__gaiaAgentCursor.setVisible(false)").catch(() => {});
    }
    try {
      return await fn();
    } finally {
      if (hadContext && wasVisible && this.visible && !this.disposed && this.contextId !== null) {
        await this.evalInWorld("globalThis.__gaiaAgentCursor && globalThis.__gaiaAgentCursor.setVisible(true)").catch(() => {});
      }
    }
  }

  /** Reset isolated world state when the main frame navigates to a new document. */
  onNavigationStarted() {
    this.contextId = null;
    this.visible = false;
  }

  /** Remove the overlay and mark this cursor disposed. Safe to call multiple times. */
  async dispose() {
    if (this.disposed) return;
    this.disposed = true;
    this.visible = false;
    if (this.contextId !== null && this.cdp) {
      const ctxId = this.contextId;
      this.contextId = null;
      await this.cdp
        .send("Runtime.evaluate", {
          expression: "globalThis.__gaiaAgentCursor && globalThis.__gaiaAgentCursor.destroy()",
          contextId: ctxId,
          returnByValue: true,
        })
        .catch(() => {});
    }
  }
}

module.exports = { AgentCursor, cursorLabels, DEFAULT_GLIDE_MS, DEFAULT_PULSE_MS, WORLD_SOURCE };
