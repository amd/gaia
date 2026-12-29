// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Keeps GAIA from sending one thing twice. It remembers, until the agent's
 * turn ends, each press that sent something, and refuses the same control
 * while the page looks as it did before that press or no answer has come.
 */

"use strict";

const crypto = require("crypto");
const { BridgeError } = require("./bridge-error.cjs");
const { DEEP_QUERY_JS } = require("./input.cjs");

const ANSWER_TIMEOUT_MS = 10000;
/** How long a press can still start its own requests, and how long its answer gets to show on the page. */
const STARTS_WITHIN_MS = 5000;
const SHOWS_WITHIN_MS = 1500;
const LOOK_TIMEOUT_MS = 5000;
const WRITES = new Set(["POST", "PUT", "PATCH", "DELETE"]);
/** Errors that leave open whether the site acted on it. */
const UNCLEAR_STATUS = new Set([408, 502, 504]);
const NEVER_SENT = /ERR_(CONNECTION_REFUSED|NAME_NOT_RESOLVED|INTERNET_DISCONNECTED|ADDRESS_UNREACHABLE|BLOCKED_BY_(?!RESPONSE|ORB))/;

/** The control a press works, whether it submits a form, and what the page shows. `text` stands in for a field about to be filled. */
const LOOK_JS = `(sel, key, text) => {
  ${DEEP_QUERY_JS}
  let el = document.activeElement;
  while (!sel && el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement;
  if (sel) el = deepQuery(sel);
  if (!el) return null;
  const field = el;
  const typed = el.isContentEditable || (/^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) && !/^(submit|button|image|reset)$/.test(el.type));
  const isSubmit = (e) => e.type === "submit" || e.type === "image";
  if (!typed) el = el.closest("button,a,input,summary,[role=button],[onclick]") || el;
  else if (key && el.form && el.tagName === "INPUT") el = [...el.form.elements].find(isSubmit) || el.form;
  const submits = Boolean(el.tagName === "FORM" || (el.form && isSubmit(el)));
  const path = [];
  for (let n = el; n && n !== document; n = n.parentNode || n.host) {
    path.push(n.nodeName + (n.parentNode ? [...n.parentNode.childNodes].filter((c) => c.nodeName === n.nodeName).indexOf(n) : ""));
  }
  const shown = [];
  const read = (root) => {
    for (const n of root.querySelectorAll("*")) {
      if (n.shadowRoot) { for (const c of n.shadowRoot.children) shown.push(c.innerText); read(n.shadowRoot); }
      if (/^(INPUT|TEXTAREA|SELECT)$/.test(n.tagName)) shown.push(n === field && text !== null ? text : n.value, n.checked);
    }
  };
  shown.push(document.body ? document.body.innerText : "");
  read(document);
  const own = el === field && typed ? "" : el.tagName === "FORM" ? "" : el.innerText || el.value;
  const label = el.getAttribute("aria-label") || own || "";
  return { id: location.origin + location.pathname + path.join("/"), site: location.hostname, submits, label, shown: JSON.stringify(shown) };
}`;

const hostOf = (url) => {
  try {
    return new URL(url).hostname;
  } catch {
    return "";
  }
};
const siteOf = (url) => (/^[\d.]+$|:/.test(hostOf(url)) ? hostOf(url) : hostOf(url).split(".").slice(-2).join("."));

class PressGuard {
  constructor() {
    this.salt = crypto.randomBytes(16);
    /** @type {Map<string, { sent: Set<any>, tabs: Set<any> }>} Each turn owns its own records, even if a previous turn is still settling. */
    this.turns = new Map();
    /** @type {WeakMap<object, { press: any, open: Map<string, any>, unasked: Map<string, number> }>} */
    this.tabs = new WeakMap();
  }

  hash(text) {
    return crypto.createHmac("sha256", this.salt).update(text).digest("base64");
  }

  /** Follow what a tab sends, for as long as the tab lives. */
  watch(cdp) {
    if (typeof cdp.onPageEvent !== "function") return;
    const tab = { press: null, open: new Map(), unasked: new Map() };
    this.tabs.set(cdp, tab);
    const answer = (id, state) => {
      if (tab.open.has(id)) tab.open.get(id).state = state;
      tab.open.delete(id);
    };
    const answered = (id, status) => answer(id, status < 400 ? "ok" : UNCLEAR_STATUS.has(status) ? "unclear" : "failed");
    cdp.onPageEvent("Network.requestWillBeSent", ({ requestId, request, type, documentURL, redirectResponse }) => {
      if (redirectResponse) return answered(requestId, redirectResponse.status);
      const press = tab.press && Date.now() < tab.press.at + STARTS_WITHIN_MS ? tab.press : null;
      const page = type === "Document";
      const near = page || siteOf(request.url) === siteOf(documentURL);
      const counts = page ? WRITES.has(request.method) || (press && press.submits) : WRITES.has(request.method) && type !== "Ping" && (near || (press && press.submits));
      if (!counts) return undefined;
      const key = this.hash(`${request.method} ${request.url} ${request.postData || ""}`);
      const unasked = tab.unasked.get(key) || 0;
      if (press && (page || !unasked || (unasked < 2 && !press.requests.some((r) => r.key === key)))) {
        const sent = { key, near, state: "waiting" };
        tab.open.set(requestId, sent);
        press.requests.push(sent);
        return this.keep(press);
      }
      if (tab.unasked.size > 200) tab.unasked.clear();
      tab.unasked.set(key, unasked + 1);
      return page || unasked === 0 ? undefined : this.drop(tab, key);
    });
    cdp.onPageEvent("Network.responseReceived", ({ requestId, response }) => answered(requestId, response.status));
    cdp.onPageEvent("Network.loadingFailed", ({ requestId, errorText }) => answer(requestId, NEVER_SENT.test(errorText) ? "failed" : "unclear"));
  }

  keep(press) {
    if (this.turns.get(press.chat) === press.turn) press.turn.sent.add(press);
  }

  /** A page's background requests say nothing about a press in another tab. */
  drop(tab, key) {
    if (!tab.press) return;
    const { sent } = tab.press.turn;
    for (const p of sent) {
      if (p.tab !== tab) continue;
      p.requests = p.requests.filter((r) => r.key !== key);
      if (!p.requests.length && !p.opened.length) sent.delete(p);
    }
  }

  async look(frame, selector, action, timeoutData) {
    const args = [selector, action.kind !== "click", action.kind === "fill" ? action.text : null].map((a) => JSON.stringify(a)).join(",");
    const reading = frame.executeJavaScript(`(${LOOK_JS})(${args})`, false).catch(() => null);
    let timer;
    const timeout = new Promise((done) => { timer = setTimeout(done, LOOK_TIMEOUT_MS, "slow"); });
    const seen = await Promise.race([reading, timeout]).finally(() => clearTimeout(timer));
    if (seen === "slow") throw new BridgeError("timeout", "Nothing was pressed: the page took too long to answer. Read the page, then try again.", timeoutData);
    return seen && typeof seen === "object" && seen.id ? { ...seen, shown: this.hash(seen.shown) } : null;
  }

  /** What `action` would press, or null if it presses nothing. Throws when that would send the same thing again. */
  async check(chat, frame, selector, action) {
    if (!(action.kind === "click" || (action.kind === "fill" && action.pressEnter) || ["Enter", "Space"].includes(action.key))) return null;
    const turn = this.turns.get(chat) || { sent: new Set(), tabs: new Set() };
    this.turns.set(chat, turn);
    // Here even a fill followed by Enter has not typed yet. settled() looks again after input.
    const seen = await this.look(frame, selector, action, { beforeInput: true });
    if (this.turns.get(chat) !== turn) throw new BridgeError("not_actionable", "Nothing was pressed: this turn ended while reading the page.");
    if (!seen) return null;
    const press = { ...seen, chat, turn, frame, selector, action, at: Date.now(), requests: [], opened: [], unchanged: false };
    press.label = seen.label.replace(/[^\p{L}\p{N}\p{P} +]|["[\]]/gu, " ").replace(/\s+/g, " ").trim().slice(0, 40);
    const earlier = [...turn.sent];
    // A banner above the button moves it, so while an answer is due its name will do.
    const before = earlier.filter((p) => p.id === press.id || (this.waiting(p) && p.label && p.label === press.label && p.site === press.site)).pop();
    if (before && !this.failed(before) && (this.waiting(before) || before.shown === press.shown)) {
      throw new BridgeError("already_sent", `Not pressed again. ${this.line([before])} Pressing again could do it twice. Read the page or its new tab. If you can't tell whether it worked, say so and ask the user; only their next message allows another press.`);
    }
    return press;
  }

  /** A submit can write to both the shop and its payment service. Only clear failures from all of them allow a retry. */
  failed(press) {
    return press.requests.length > 0 && press.requests.every((r) => r.state === "failed");
  }

  waiting(press) {
    return press.requests.some((r) => r.state === "waiting");
  }

  start(cdp, press) {
    const tab = this.tabs.get(cdp);
    if (!tab) return;
    press.at = Date.now();
    tab.press = press;
    press.tab = tab;
    press.turn.tabs.add(tab);
  }

  /** Wait for the answer to what the press sent, and for the page to show it. */
  async settled(press) {
    const until = press.at + ANSWER_TIMEOUT_MS;
    // Remote writes guard against repeats without making the user wait on third-party traffic.
    while (press.turn.sent.has(press) && press.requests.some((r) => r.near && r.state === "waiting") && Date.now() < until) {
      await new Promise((done) => setTimeout(done, 50));
    }
    if (!press.turn.sent.has(press)) return;
    const shows = Date.now() + (this.waiting(press) ? 0 : SHOWS_WITHIN_MS);
    do {
      const now = await this.look(press.frame, press.selector, press.action).catch(() => null);
      if (!press.turn.sent.has(press)) return;
      press.unchanged = Boolean(now) && now.id === press.id && now.shown === press.shown;
      if (press.unchanged) await new Promise((done) => setTimeout(done, 100));
    } while (press.unchanged && press.turn.sent.has(press) && Date.now() < shows);
  }

  needsConfirmation(press) {
    // Recurring page traffic may have been removed while the page was settling.
    return press.turn.sent.has(press) && !this.failed(press) && (this.waiting(press) || press.unchanged);
  }

  opened(press, urls) {
    press.opened = urls.map(hostOf);
    if (press.submits) this.keep(press);
  }

  line(presses) {
    const p = presses[presses.length - 1];
    const what = p.label ? `"${p.label}"` : "a form or field";
    const answer = p.opened.length ? "it opened a new tab" : this.failed(p) ? "it failed" : p.requests.some((r) => r.state === "ok") && !this.waiting(p) ? "the site answered" : "the site hasn't answered yet";
    const times = presses.length === 1 ? "once" : `${presses.length} times`;
    return `GAIA pressed ${what} on ${p.site} ${times} this turn, last ${Math.round((Date.now() - p.at) / 1000)} s ago; ${answer}.`;
  }

  /** What was sent this turn from, or to a tab opened on, the site of `url`. */
  lines(chat, url) {
    const byControl = new Map();
    for (const p of this.turns.get(chat)?.sent || []) {
      if (![p.site, ...p.opened].includes(hostOf(url))) continue;
      byControl.set(p.id, [...(byControl.get(p.id) || []), p]);
    }
    return [...byControl.values()].slice(-5).map((presses) => this.line(presses));
  }

  endTurn(chat) {
    const turn = this.turns.get(chat);
    if (!turn) return;
    this.turns.delete(chat);
    turn.sent.clear();
    for (const tab of turn.tabs) {
      if (tab.press?.turn !== turn) continue;
      tab.press = null;
      tab.open.clear();
    }
  }
}

module.exports = { PressGuard };
