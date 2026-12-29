// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * How the agent's clicks, typing and key presses reach a pane page: trusted
 * CDP input events at the target's on-screen point, never el.click(). A
 * target is a selector Python built from its snapshot ref, in the main frame
 * or any child frame, cross-site ones included. Before any input lands the
 * target is scrolled into view and checked: still on the page, visible,
 * enabled, and not covered by something else, in its own frame and in every
 * frame above it.
 */

"use strict";

const fs = require("fs");
const { BridgeError } = require("./bridge-error.cjs");

/** @typedef {import("./contract").ActAction} ActAction */
/** @typedef {import("./contract").ActTarget} ActTarget */
/** @typedef {import("./contract").AllowedKey} AllowedKey */

/** The only keys the agent may press; model text never becomes a raw key event. */
const KEYS = Object.freeze({
  Enter: { key: "Enter", code: "Enter", keyCode: 13, text: "\r" },
  Escape: { key: "Escape", code: "Escape", keyCode: 27 },
  Tab: { key: "Tab", code: "Tab", keyCode: 9 },
  Backspace: { key: "Backspace", code: "Backspace", keyCode: 8 },
  Space: { key: " ", code: "Space", keyCode: 32, text: " " },
  PageDown: { key: "PageDown", code: "PageDown", keyCode: 34 },
  PageUp: { key: "PageUp", code: "PageUp", keyCode: 33 },
  Home: { key: "Home", code: "Home", keyCode: 36 },
  End: { key: "End", code: "End", keyCode: 35 },
  ArrowLeft: { key: "ArrowLeft", code: "ArrowLeft", keyCode: 37 },
  ArrowUp: { key: "ArrowUp", code: "ArrowUp", keyCode: 38 },
  ArrowRight: { key: "ArrowRight", code: "ArrowRight", keyCode: 39 },
  ArrowDown: { key: "ArrowDown", code: "ArrowDown", keyCode: 40 },
});

/** Input types that take no typing: the agent clicks them instead. */
const UNTYPED_INPUTS = new Set(["checkbox", "radio", "submit", "button", "reset", "image", "file", "range", "color", "hidden"]);

const PROBE_TIMEOUT_MS = 5000;

const DEEP_QUERY_JS = `const deepQuery = (sel, root = document) => {
    const hit = root.querySelector(sel);
    if (hit) return hit;
    for (const n of root.querySelectorAll("*")) {
      if (n.shadowRoot) {
        const inner = deepQuery(sel, n.shadowRoot);
        if (inner) return inner;
      }
    }
    return null;
  };`;

const DEEP_POINT_JS = `const deepElementFromPoint = (x, y) => {
    let cur = document.elementFromPoint(x, y);
    while (cur && cur.shadowRoot && typeof cur.shadowRoot.elementFromPoint === "function") {
      const inner = cur.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === cur) break;
      cur = inner;
    }
    return cur;
  };`;

const CLOSEST_DEEP_JS = `const closestDeep = (el, sel) => {
    for (let cur = el; cur; ) {
      const hit = typeof cur.closest === "function" ? cur.closest(sel) : null;
      if (hit) return hit;
      const root = typeof cur.getRootNode === "function" ? cur.getRootNode() : null;
      cur = root && root.host ? root.host : null;
    }
    return null;
  };`;

// Runs in the target's frame. Waits two frames after scrolling (or 120 ms when
// a hidden view does not paint) so the point is where the element settled.
// The point is in that frame's viewport; toMainFrame moves it to the page's.
const PROBE_JS = `async (sel) => {
  ${DEEP_QUERY_JS}
  ${DEEP_POINT_JS}
  ${CLOSEST_DEEP_JS}
  const el = deepQuery(sel);
  if (!el) return { fail: "gone" };
  el.scrollIntoView({ block: "center", inline: "center" });
  await new Promise((r) => { requestAnimationFrame(() => requestAnimationFrame(r)); setTimeout(r, 120); });
  const r = el.getBoundingClientRect();
  const st = getComputedStyle(el);
  if (r.width < 1 || r.height < 1 || st.visibility === "hidden" || st.display === "none" || closestDeep(el, "[inert]")) return { fail: "hidden" };
  if (el.disabled || closestDeep(el, "fieldset[disabled]") || el.getAttribute("aria-disabled") === "true") return { fail: "disabled" };
  const x = r.left + r.width / 2;
  const y = r.top + r.height / 2;
  const elHref = el.tagName === "A" && el.href ? el.href : "";
  const mine = (n) => {
    if (n === el || el.contains(n)) return true;
    if ([...(el.labels || [])].some((l) => l.contains(n))) return true;
    if (n.tagName === "SLOT" && typeof n.assignedElements === "function" &&
        n.assignedElements({ flatten: true }).some((a) => a === el || a.contains(el))) return true;
    if (elHref) {
      const topLink = closestDeep(n, "a");
      if (topLink && topLink.href && topLink.href === elHref) return true;
    }
    return false;
  };
  const vwMax = typeof window !== "undefined" && window.innerWidth ? window.innerWidth : 0;
  const vhMax = typeof window !== "undefined" && window.innerHeight ? window.innerHeight : 0;
  const rRight = typeof r.right === "number" ? r.right : r.left + r.width;
  const rBottom = typeof r.bottom === "number" ? r.bottom : r.top + r.height;
  const vl = Math.max(0, r.left);
  const vt = Math.max(0, r.top);
  const vr = vwMax > 0 ? Math.min(vwMax, rRight) : rRight;
  const vb = vhMax > 0 ? Math.min(vhMax, rBottom) : rBottom;
  const vw = vr - vl;
  const vh = vb - vt;
  if (vw < 1 || vh < 1) return { fail: "hidden" };
  const candidates = [[vl + vw / 2, vt + vh / 2]];
  if (typeof el.getClientRects === "function") {
    for (const cr of el.getClientRects()) {
      const cl = Math.max(0, cr.left);
      const ct = Math.max(0, cr.top);
      const crR = vwMax > 0 ? Math.min(vwMax, cr.right) : cr.right;
      const crB = vhMax > 0 ? Math.min(vhMax, cr.bottom) : cr.bottom;
      if (crR - cl >= 1 && crB - ct >= 1) {
        candidates.push([(cl + crR) / 2, (ct + crB) / 2]);
        break;
      }
    }
  }
  candidates.push(
    [vl + Math.min(24, vw * 0.25), vt + Math.min(16, vh * 0.2)],
    [vl + vw / 2, vt + Math.min(16, vh * 0.2)],
    [vl + vw * 0.85, vt + Math.min(16, vh * 0.2)],
    [vl + Math.min(16, vw * 0.15), vt + vh / 2],
    [vl + vw / 2, vb - Math.min(16, vh * 0.2)],
    [x, y],
  );
  let firstCovered = null;
  for (const [px, py] of candidates) {
    if (px < 0 || py < 0 || (vwMax > 0 && px >= vwMax) || (vhMax > 0 && py >= vhMax)) continue;
    const top = deepElementFromPoint(px, py);
    if (!top) continue;
    if (mine(top)) {
      const tag = el.tagName.toLowerCase();
      const type = (el.getAttribute("type") || "").toLowerCase();
      const pwRe = /\\b(pass(word|code|phrase)|current-password|new-password)\\b/i;
      const labelText = [...(el.labels || [])].map((l) => l.innerText || "").join(" ");
      const hints = [
        el.getAttribute("autocomplete") || "",
        el.getAttribute("name") || "",
        el.getAttribute("id") || "",
        el.getAttribute("aria-label") || "",
        el.getAttribute("placeholder") || "",
        labelText,
      ].join(" ");
      const isPassword = type === "password" || (tag === "input" && pwRe.test(hints));
      const name = (el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.innerText || "").replace(/\\s+/g, " ").trim().slice(0, 80);
      return { x: px, y: py, tag, type, isPassword, name, editable: el.isContentEditable };
    }
    if (!firstCovered) firstCovered = top;
  }
  if (!firstCovered) return { fail: "hidden" };
  const label = (firstCovered.innerText || "").replace(/\\s+/g, " ").trim().slice(0, 60);
  return { fail: "covered", by: label ? '"' + label + '"' : "a <" + firstCovered.tagName.toLowerCase() + "> element" };
}`;

// Selects the field's current text, so the typing that follows replaces it.
const SELECT_TEXT_JS = `(sel) => {
  ${DEEP_QUERY_JS}
  const el = deepQuery(sel);
  if (!el) return false;
  el.focus();
  if (typeof el.select === "function") el.select();
  else { const range = document.createRange(); range.selectNodeContents(el); const s = getSelection(); s.removeAllRanges(); s.addRange(range); }
  return true;
}`;

// A <select> opens a native popup that input events cannot drive, so the option is set the way a pick would set it.
const CHOOSE_OPTION_JS = `([sel, label]) => {
  ${DEEP_QUERY_JS}
  const el = deepQuery(sel);
  if (!el) return { fail: "gone" };
  const want = label.trim().toLowerCase();
  const opt = [...el.options].find((o) => (o.label || o.text).trim().toLowerCase() === want);
  if (!opt) return { fail: "option", options: [...el.options].map((o) => (o.label || o.text).trim()).slice(0, 20) };
  el.value = opt.value;
  el.dispatchEvent(new Event("input", { bubbles: true }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
  return { chosen: opt.label || opt.text };
}`;

const FOCUS_JS = `(sel) => { ${DEEP_QUERY_JS} const el = deepQuery(sel); if (!el) return false; el.focus(); return true; }`;

const VIEWPORT_CENTER_JS = `() => ({ x: Math.round((window.innerWidth || 0) / 2), y: Math.round((window.innerHeight || 0) / 2) })`;

// Many apps never scroll the page itself, only the box that fills it.
const SCROLL_JS = `(deltaY) => {
  const by = { top: deltaY, behavior: "instant" };
  const from = window.scrollY;
  window.scrollBy(by);
  if (window.scrollY !== from) return true;
  let box = null;
  for (const el of document.querySelectorAll("*")) {
    if (el.scrollHeight <= el.clientHeight || el.clientHeight <= window.innerHeight / 2) continue;
    if (!/auto|scroll/.test(getComputedStyle(el).overflowY)) continue;
    if (!box || el.clientWidth * el.clientHeight > box.clientWidth * box.clientHeight) box = el;
  }
  if (box) box.scrollBy(by);
  return true;
}`;

const FILE_INPUT_PROBE_JS = `(sel) => {
  ${DEEP_QUERY_JS}
  ${CLOSEST_DEEP_JS}
  const el = deepQuery(sel);
  if (!el) return { found: false };
  const isFile = el.tagName === "INPUT" && (el.type || "").toLowerCase() === "file";
  if (!isFile) return { found: true, isFile: false };
  const disabled = Boolean(el.disabled || closestDeep(el, "fieldset[disabled]") || el.getAttribute("aria-disabled") === "true");
  return { found: true, isFile: true, multiple: Boolean(el.multiple), disabled };
}`;

// Scrolls an element into view in its frame and returns its box there; no actionability checks.
const BOX_JS = `async (sel) => {
  ${DEEP_QUERY_JS}
  const el = deepQuery(sel);
  if (!el) return null;
  el.scrollIntoView({ block: "center", inline: "center" });
  await new Promise((r) => { requestAnimationFrame(() => requestAnimationFrame(r)); setTimeout(r, 120); });
  const r = el.getBoundingClientRect();
  return { x: r.left, y: r.top, width: r.width, height: r.height };
}`;

// Runs in a child frame: its index in window.parent, which works across sites.
const FRAME_INDEX_JS = `() => {
  if (window.parent === window) return -1;
  for (let i = 0; i < parent.length; i++) if (parent[i] === window) return i;
  return -1;
}`;

// Runs in the parent of a frame: where that frame's content box starts in this
// viewport, after scrolling it so the point (x, y) in the child shows, and
// whether something in this frame covers that point.
const FRAME_BOX_JS = `([index, x, y]) => {
  const fe = [...document.querySelectorAll("iframe, frame")].find((f) => f.contentWindow === window[index]);
  if (!fe) return { fail: "frame" };
  const corner = () => {
    const r = fe.getBoundingClientRect();
    const st = getComputedStyle(fe);
    return { left: r.left + fe.clientLeft + parseFloat(st.paddingLeft), top: r.top + fe.clientTop + parseFloat(st.paddingTop) };
  };
  const shows = (c) => c.left + x >= 0 && c.top + y >= 0 && c.left + x < innerWidth && c.top + y < innerHeight;
  let c = corner();
  if (!shows(c)) { fe.scrollIntoView({ block: "center", inline: "center" }); c = corner(); }
  if (!shows(c)) return { fail: "hidden" };
  const top = document.elementFromPoint(c.left + x, c.top + y);
  if (top !== fe) {
    if (!top) return { fail: "hidden" };
    const label = (top.innerText || "").replace(/\\s+/g, " ").trim().slice(0, 60);
    return { fail: "covered", by: label ? '"' + label + '"' : "a <" + top.tagName.toLowerCase() + "> element" };
  }
  return c;
}`;

// Notes whether a press reached the frame: CDP answers a mouse event without error even when no page sees it.
const ARM_PRESS_JS = `(key) => {
  let seen = false;
  const on = () => { seen = true; };
  window.addEventListener("pointerdown", on, true);
  window.addEventListener("mousedown", on, true);
  Object.defineProperty(window, key, {
    configurable: true,
    value: () => {
      window.removeEventListener("pointerdown", on, true);
      window.removeEventListener("mousedown", on, true);
      delete window[key];
      return seen;
    },
  });
  return true;
}`;

const PRESS_SEEN_JS = `(key) => (typeof window[key] === "function" ? window[key]() : null)`;

const call = (fn, arg) => `(${fn})(${JSON.stringify(arg)})`;


/** @param {string} name */
function keyFor(name) {
  if (!Object.prototype.hasOwnProperty.call(KEYS, name)) {
    throw new BridgeError("bad_request", `"${name}" is not a key GAIA may press. Keys: ${Object.keys(KEYS).join(", ")}.`);
  }
  return KEYS[name];
}

/**
 * The frame a target lives in, in this process or another.
 *
 * @param {Electron.WebContents} wc
 * @param {string | null} frameId "processId:routingId", or null for the main frame.
 */
function frameFor(wc, frameId) {
  const main = wc.mainFrame;
  if (frameId === null) return main;
  const frame = main.framesInSubtree.find((f) => `${f.processId}:${f.routingId}` === frameId);
  if (!frame) {
    throw new BridgeError("element_not_found", "The frame that element was in is gone. Call browser_snapshot() to get current refs.");
  }
  return frame;
}

/**
 * The http(s) origin a frame acts as, or null. An about:blank or srcdoc frame
 * acts as the frame that made it, and Chromium reports that origin; a
 * sandboxed or data: frame has an opaque origin, which no approval covers.
 */
function frameOrigin(frame) {
  const origin = frame.origin;
  if (typeof origin === "string") return /^https?:\/\/[^/]+$/.test(origin) ? origin : null;
  try {
    const url = new URL(frame.url);
    return url.protocol === "http:" || url.protocol === "https:" ? url.origin : null;
  } catch {
    return null;
  }
}

function withTimeout(promise, what) {
  let timer;
  const deadline = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new BridgeError("timeout", `${what} took longer than ${PROBE_TIMEOUT_MS / 1000} s.`)), PROBE_TIMEOUT_MS);
  });
  return Promise.race([promise, deadline]).finally(() => clearTimeout(timer));
}

/**
 * What one action sends to the page. Once `stop.reason` is set (a box opened
 * on the page mid-action, or GAIA gave up waiting) every later step throws
 * instead of reaching the page.
 *
 * `sent.did` says what the page was already sent, "" while it was sent nothing;
 * `sent.whole` is false while part of the action is still missing.
 *
 * @param {{ send: (method: string, params?: object) => Promise<any> }} cdp
 * @param {{ reason: string | null }} [stop]
 */
function context(cdp, stop = { reason: null }) {
  const guard = () => {
    if (stop.reason) throw new BridgeError("dialog_open", stop.reason);
  };
  return {
    sent: { did: "", whole: false },
    send: (method, params, sessionId) => {
      guard();
      return cdp.send(method, params, sessionId);
    },
    rawSend: (method, params, sessionId) => cdp.send(method, params, sessionId),
    exec: (frame, code, what = "Reading the page") => {
      guard();
      return withTimeout(frame.executeJavaScript(code, false), what);
    },
    onPageEvent: typeof cdp.onPageEvent === "function" ? (method, fn) => cdp.onPageEvent(method, fn) : null,
  };
}

const unreachableFrame = () =>
  new BridgeError("unsupported", "That element is inside a frame GAIA can't reach from the page. Ask the user to do this step in the browser pane.");

/**
 * Move a point in `frame`'s viewport into the main frame's, one parent at a
 * time: each parent finds the frame's element, scrolls it into view if the
 * point is off screen, and adds where its content box starts.
 *
 * @returns {Promise<{ x: number, y: number }>}
 */
async function toMainFrame(ctx, frame, x, y) {
  for (let f = frame; f.parent; f = f.parent) {
    let box;
    try {
      const index = await ctx.exec(f, `(${FRAME_INDEX_JS})()`);
      box = index >= 0 ? await ctx.exec(f.parent, call(FRAME_BOX_JS, [index, x, y])) : { fail: "frame" };
    } catch (err) {
      if (err instanceof BridgeError && err.code !== "timeout") throw err;
      throw unreachableFrame();
    }
    if (!box || box.fail === "frame") throw unreachableFrame();
    if (box.fail === "hidden") {
      throw new BridgeError("not_actionable", "That element's frame is not visible on the page, so it can't be clicked. Call browser_snapshot() to see what is there now.");
    }
    if (box.fail === "covered") {
      throw new BridgeError("not_actionable", `That element is covered by ${box.by}. Close or dismiss that first, then try again.`, { coveredBy: box.by });
    }
    x += box.left;
    y += box.top;
  }
  return { x, y };
}

/**
 * Scroll the target into view and check it can take input. The point it
 * returns is in the main frame's viewport, where trusted input lands.
 *
 * @returns {Promise<{ x: number, y: number, tag: string, type: string, editable: boolean }>}
 */
async function locate(ctx, frame, selector) {
  const found = await ctx.exec(frame, call(PROBE_JS, selector), "Finding the element");
  if (!found || found.fail === "gone") {
    throw new BridgeError("element_not_found", "That element is not on the page any more. Call browser_snapshot() to get current refs, then retry.");
  }
  if (found.fail === "hidden") {
    // A page opened while the window is hidden is never laid out, so it has no room for any element.
    const roomless = ctx.windowHidden && ctx.windowHidden() && !(await ctx.exec(frame, "innerWidth * innerHeight > 0"));
    if (roomless) throw windowHiddenError();
    throw new BridgeError("not_actionable", "That element is not visible on the page, so it can't be clicked. Call browser_snapshot() to see what is there now.");
  }
  if (found.fail === "disabled") {
    throw new BridgeError("not_actionable", "That element is disabled (greyed out or a non-selectable heading). Pick an enabled option or fill in what the page still needs first, then try again.");
  }
  if (found.fail === "covered") {
    throw new BridgeError("not_actionable", `That element is covered by ${found.by}. Close or dismiss that first, then try again.`, { coveredBy: found.by });
  }
  return { ...found, ...(await toMainFrame(ctx, frame, found.x, found.y)) };
}

/**
 * An element's box in the main frame's viewport, scrolled into view, for a picture of it.
 *
 * @returns {Promise<{ x: number, y: number, width: number, height: number }>}
 */
async function elementBox(ctx, frame, selector) {
  const box = await ctx.exec(frame, call(BOX_JS, selector), "Finding the element");
  if (!box || box.width < 1 || box.height < 1) {
    throw new BridgeError("element_not_found", "That element is not on the page any more, or has no size. Call browser_snapshot() to get current refs.");
  }
  const centre = await toMainFrame(ctx, frame, box.x + box.width / 2, box.y + box.height / 2);
  return { x: centre.x - box.width / 2, y: centre.y - box.height / 2, width: box.width, height: box.height };
}

/** Call right before input that changes the page: from here on, a failure can't mean "not done". */
function markSent(ctx, did, whole = true) {
  if (did && ctx.sent && !ctx.sent.did) ctx.onFirstInput?.();
  if (ctx.sent) Object.assign(ctx.sent, { did, whole });
}

const windowHiddenError = () =>
  new BridgeError(
    "window_hidden",
    "Nothing was clicked or typed: the GAIA window is hidden or still in the tray, so the page never gets the input. Stop here, tell the user this step is not done, and ask them to open the GAIA window. Don't try again until they say it is open. The page and its buttons are not broken."
  );

async function clickAt(ctx, { x, y }, did, whole) {
  await ctx.send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y });
  // A mousedown handler can open a dialog or hang before we send mouseup.
  markSent(ctx, "The mouse press was sent without a release, so the click may not have counted.", false);
  await ctx.send("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", buttons: 1, clickCount: 1 });
  markSent(ctx, did, whole);
  await ctx.send("Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", buttons: 0, clickCount: 1 });
}

async function pressKey(ctx, name, did = `${name} was pressed.`, whole = true) {
  const def = keyFor(name);
  // Pages act on the key going down: Enter submits a form then, not on its release.
  markSent(ctx, did, whole);
  const base = { key: def.key, code: def.code, windowsVirtualKeyCode: def.keyCode, nativeVirtualKeyCode: def.keyCode };
  await ctx.send("Input.dispatchKeyEvent", def.text ? { type: "keyDown", ...base, text: def.text, unmodifiedText: def.text } : { type: "rawKeyDown", ...base });
  await ctx.send("Input.dispatchKeyEvent", { type: "keyUp", ...base });
}

async function previewTarget(ctx, frame, selector, intent) {
  const at = await locate(ctx, frame, selector);
  if (!ctx.pointer) return at;
  const labels = new Map([["Date grid", "Open date grid"], ["Price graph", "View prices"],
    ["Departure", "Departure"], ["Return", "Return"], ["Search", "Search"]]);
  await ctx.preview(at.x, at.y, intent === "Click" ? labels.get(at.name) || intent : intent);
  const now = await locate(ctx, frame, selector);
  if (Math.hypot(now.x - at.x, now.y - at.y) > 1 || now.tag !== at.tag || now.type !== at.type || now.name !== at.name) {
    await ctx.pointer.command("hide");
    throw new BridgeError("not_actionable", "The target moved during the preview. No input was sent.");
  }
  return now;
}

async function fill(ctx, frame, selector, text, pressEnter, label = "Typing") {
  const at = await previewTarget(ctx, frame, selector, "Fill field");
  if (at.tag === "select") {
    if (ctx.cursor) {
      await ctx.cursor.moveTo(at.x, at.y, { label });
    }
    markSent(ctx, "The option was chosen.");
    const res = await ctx.exec(frame, call(CHOOSE_OPTION_JS, [selector, text]));
    if (!res || res.fail) markSent(ctx, "", false);
    if (res && res.fail === "option") {
      throw new BridgeError("not_actionable", `That dropdown has no option "${text}". Its options: ${res.options.join(", ")}.`);
    }
    if (!res || res.fail) throw new BridgeError("element_not_found", "That dropdown is not on the page any more. Call browser_snapshot() to get current refs.");
    return;
  }
  if (at.tag === "input" && (at.type === "password" || at.isPassword)) {
    throw new BridgeError(
      "not_actionable",
      "That is a password field. GAIA never types passwords. Ask the user to sign in by hand in the browser pane, then continue."
    );
  }
  const typeable = at.tag === "textarea" || at.editable || (at.tag === "input" && !UNTYPED_INPUTS.has(at.type));
  if (!typeable) {
    throw new BridgeError("not_actionable", "That element doesn't take typing (it is a button, link, checkbox or similar). Use browser_click on it instead.");
  }
  await clickIn(ctx, frame, at, label, "The field was clicked, but nothing was typed into it.", false);
  await ctx.exec(frame, call(SELECT_TEXT_JS, selector));
  const typed = text ? "The text was typed" : "The field was emptied";
  // A timeout during the edit stops the action before it can submit the form.
  const editing = pressEnter ? "The edit was sent, but Enter was not pressed." : `${typed}.`;
  if (text) {
    markSent(ctx, editing, !pressEnter);
    await ctx.send("Input.insertText", { text });
  } else await pressKey(ctx, "Backspace", editing, !pressEnter);
  if (pressEnter) {
    await pressKey(ctx, "Enter", `${typed} and Enter was pressed.`);
  }
}

/**
 * Click at `at` only if the browser's own hit test puts that point inside
 * `frame`'s site. The point comes from scripts the page can tamper with, so
 * it is checked where the page can't reach before any input is sent.
 */
async function clickIn(ctx, frame, at, label = "Clicking", did = "The click was sent.", whole = true) {
  if (typeof ctx.landing !== "function" || typeof ctx.frameSite !== "function") {
    throw new BridgeError("internal", "GAIA can't check where a click lands in this tab, so it sends none.");
  }
  const want = ctx.frameSite(frame);
  const got = await ctx.landing(at.x, at.y);
  if (!want || got !== want) {
    throw new BridgeError(
      "not_actionable",
      "Nothing was clicked: the spot the page gave for that element is not inside the element's own frame, so the click could land somewhere else. Call browser_snapshot() and try again, or ask the user to do this step."
    );
  }
  if (ctx.cursor) {
    await ctx.cursor.moveTo(at.x, at.y, { label, eyes: "tool", mode: "click" });
    await ctx.cursor.pulse(at.x, at.y);
  }
  const key = `__gaiaPress${Math.random().toString(36).slice(2)}`;
  await ctx.exec(frame, call(ARM_PRESS_JS, key));
  await clickAt(ctx, at, did, whole);
  if (ctx.pointer) void ctx.pointer.command("pulse");
  let seen;
  try {
    seen = await ctx.exec(frame, call(PRESS_SEEN_JS, key));
  } catch {
    // The press navigated the frame away or opened a box on the page, so it landed.
    seen = null;
  }
  if (seen === false) {
    markSent(ctx, "", false);
    if (ctx.windowHidden && ctx.windowHidden()) throw windowHiddenError();
    throw new BridgeError(
      "not_actionable",
      "The click was sent but the page never registered it, so nothing on it changed. Something drawn over the element, like a banner or dialog, can take the click, or the page can ignore it: observe the page again, close anything covering the element, or try another way to reach the same thing. Don't conclude the button is broken."
    );
  }
}

/** Keys land in the focused frame: it must be the target's frame, or with no target, a frame on an approved site. */
function checkFocus(ctx, frame) {
  if (typeof ctx.focusedFrame !== "function" || typeof ctx.frameSite !== "function") {
    throw new BridgeError("internal", "GAIA can't check where a key press lands in this tab, so it sends none.");
  }
  const focused = ctx.focusedFrame();
  const ok = frame ? focused === frame : (ctx.allowed || []).includes(ctx.frameSite(focused));
  if (!ok) {
    throw new BridgeError(
      "not_actionable",
      "No key was pressed: the keyboard focus is in a different frame than the element, so the key could land somewhere else. Call browser_snapshot() and try again, or ask the user to do this step."
    );
  }
}

function findFrameInTree(tree, frameId) {
  if (!tree || !tree.frame) return null;
  if (!frameId || tree.frame.id === frameId) return tree.frame;
  for (const child of tree.childFrames || []) {
    const hit = findFrameInTree(child, frameId);
    if (hit) return hit;
  }
  return null;
}

function originFromCdpFrame(cdpFrame) {
  if (!cdpFrame) return null;
  if (typeof cdpFrame.securityOrigin === "string" && /^https?:\/\/[^/]+$/.test(cdpFrame.securityOrigin)) {
    return cdpFrame.securityOrigin;
  }
  if (typeof cdpFrame.url === "string") {
    try {
      const u = new URL(cdpFrame.url);
      return u.protocol === "http:" || u.protocol === "https:" ? u.origin : null;
    } catch {
      return null;
    }
  }
  return null;
}

async function cleanupCdp(ctx, method, params, sessionId) {
  const fn = typeof ctx.rawSend === "function" ? ctx.rawSend : ctx.send;
  try {
    await Promise.resolve(fn(method, params, sessionId));
  } catch {
    // Best-effort cleanup after dialog/detach/timeout; never mask the primary error.
  }
}

/**
 * Attach local files to a file input directly or via a clicked upload button's
 * intercepted file chooser dialog, using Chromium's trusted CDP file-input API.
 */
async function upload(ctx, frame, selector, files, label = "Uploading") {
  const realFiles = [];
  for (const raw of files) {
    let real;
    try {
      real = fs.realpathSync(raw);
      if (!fs.statSync(real).isFile()) {
        throw new BridgeError("bad_request", `Upload path is not a regular file: ${raw}`);
      }
    } catch (err) {
      if (err instanceof BridgeError) throw err;
      throw new BridgeError("bad_request", `Upload file does not exist or cannot be read: ${raw}`);
    }
    realFiles.push(real);
  }

  const probe = await ctx.exec(frame, call(FILE_INPUT_PROBE_JS, selector), "Checking upload target");
  if (!probe || !probe.found) {
    throw new BridgeError("element_not_found", "That element is not on the page any more. Call browser_snapshot() to get current refs, then retry.");
  }

  if (probe.isFile && frame === ctx.mainFrame) {
    if (probe.disabled) {
      throw new BridgeError("not_actionable", "That file input is disabled and cannot accept files right now.");
    }
    if (!probe.multiple && realFiles.length > 1) {
      throw new BridgeError("bad_request", "That file input accepts only one file at a time. Upload one file per call.");
    }
    await ctx.send("DOM.enable");
    const evalRes = await ctx.send("Runtime.evaluate", {
      expression: `(() => { ${DEEP_QUERY_JS} return deepQuery(${JSON.stringify(selector)}); })()`,
      returnByValue: false,
    });
    const objectId = evalRes && evalRes.result && evalRes.result.objectId;
    if (!objectId) {
      throw new BridgeError("element_not_found", "That file input is not on the page any more. Call browser_snapshot() to get current refs, then retry.");
    }
    try {
      markSent(ctx, "The files were attached.");
      await ctx.send("DOM.setFileInputFiles", { objectId, files: realFiles });
    } finally {
      await cleanupCdp(ctx, "Runtime.releaseObject", { objectId });
    }
    return;
  }

  if (typeof ctx.onPageEvent !== "function") {
    throw new BridgeError("unsupported", "File chooser interception is not available on this tab.");
  }

  await ctx.send("Page.enable");
  await ctx.send("DOM.enable");
  await ctx.send("Page.setInterceptFileChooserDialog", { enabled: true });

  let resolveChooser = null;
  let earlyChooser = null;
  let unsub = null;
  let timer = null;
  unsub = ctx.onPageEvent("Page.fileChooserOpened", (params) => {
    if (unsub) {
      unsub();
      unsub = null;
    }
    clearTimeout(timer);
    if (resolveChooser) resolveChooser(params);
    else earlyChooser = params;
  });

  try {
    const at = await locate(ctx, frame, selector);
    await clickIn(ctx, frame, at, label, "The upload button was clicked, but no file was attached.", false);
    const chooser = earlyChooser || (await new Promise((resolve, reject) => {
      resolveChooser = resolve;
      timer = setTimeout(() => {
        reject(new BridgeError("not_actionable", "Clicking that element did not open a file picker. Pass the ref of the upload button or file input."));
      }, 5000);
    }));
    if (chooser && chooser.mode === "selectSingle" && realFiles.length > 1) {
      throw new BridgeError("bad_request", "That upload control accepts only one file at a time. Upload one file per call.");
    }
    if (!chooser || typeof chooser.backendNodeId !== "number") {
      throw new BridgeError("internal", "The browser opened a file picker without a file input node.");
    }
    if (Array.isArray(ctx.allowed)) {
      const treeRes = await ctx.send("Page.getFrameTree", {}, chooser.sessionId || null);
      const cdpFrame = findFrameInTree(treeRes && treeRes.frameTree, chooser.frameId || null);
      const chooserOrigin = originFromCdpFrame(cdpFrame);
      if (!chooserOrigin || !ctx.allowed.includes(chooserOrigin)) {
        throw new BridgeError("off_scope", "The file picker opened from an unapproved site; upload cancelled.");
      }
    }
    markSent(ctx, "The files were attached.");
    await ctx.send(
      "DOM.setFileInputFiles",
      { backendNodeId: chooser.backendNodeId, files: realFiles },
      chooser.sessionId || null
    );
  } finally {
    clearTimeout(timer);
    if (unsub) unsub();
    await cleanupCdp(ctx, "Page.setInterceptFileChooserDialog", { enabled: false });
  }
}

/**
 * Carry out one agent action as trusted input. The caller has already
 * checked the tab is the agent's to act in, and the frame's site.
 *
 * @param {{ ctx: ReturnType<typeof context>, action: ActAction, frame: Electron.WebFrameMain | null, selector: string | null }} op
 */
async function perform({ ctx, action, frame, selector }) {
  if (action.kind === "press") {
    keyFor(action.key);
    if (frame) {
      await previewTarget(ctx, frame, selector, "Press key");
      await ctx.exec(frame, call(FOCUS_JS, selector));
    }
    checkFocus(ctx, frame);
    await pressKey(ctx, action.key);
    return;
  }
  if (action.kind === "scroll") {
    const targetFrame = frame || ctx.mainFrame || null;
    if (ctx.cursor || ctx.pointer) {
      let center = { x: 512, y: 384 };
      if (ctx.mainFrame) {
        try {
          const measured = await ctx.exec(ctx.mainFrame, `(${VIEWPORT_CENTER_JS})()`, "Measuring the viewport");
          if (measured && typeof measured.x === "number" && typeof measured.y === "number" && (measured.x > 0 || measured.y > 0)) {
            center = measured;
          }
        } catch {
          // Fall back to default center if viewport measurement fails.
        }
      }
      if (ctx.pointer) await ctx.preview(center.x, center.y, "Scrolling");
      else await ctx.cursor.moveTo(center.x, center.y, { label: action.label || "Scrolling", showRing: false, eyes: "tool", mode: "scroll" });
    }
    markSent(ctx, "The page was scrolled.");
    if (targetFrame) {
      await ctx.exec(targetFrame, call(SCROLL_JS, action.deltaY), "Scrolling the page");
    } else {
      await ctx.send("Input.dispatchMouseEvent", { type: "mouseWheel", x: 512, y: 384, deltaX: 0, deltaY: action.deltaY });
    }
    return;
  }
  if (!frame) throw new BridgeError("bad_request", `A ${action.kind} needs a target element.`);
  if (action.kind === "click") await clickIn(ctx, frame, await previewTarget(ctx, frame, selector, "Click"), action.label || "Clicking");
  else if (action.kind === "upload") await upload(ctx, frame, selector, action.files, action.label || "Uploading");
  else await fill(ctx, frame, selector, action.text, action.pressEnter, action.label || "Typing");
}

module.exports = { BOX_JS, DEEP_QUERY_JS, FOCUS_JS, FRAME_BOX_JS, FRAME_INDEX_JS, KEYS, PROBE_JS, SCROLL_JS, SELECT_TEXT_JS, VIEWPORT_CENTER_JS, context, elementBox, frameFor, frameOrigin, keyFor, locate, perform, windowHiddenError };
