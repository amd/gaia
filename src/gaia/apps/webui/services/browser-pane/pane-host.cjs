// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * PaneHost owns every tab of the browser pane for one app window. Each tab
 * with a page is a WebContentsView on its own partition, sandboxed and with
 * no preload. The renderer draws the toolbar and a placeholder; this class
 * keeps the native views on top of that placeholder and pushes the whole
 * PaneState to the renderer after every change.
 *
 * Every tab belongs to one chat: the chat shown when it opened, or the
 * new-chat screen (chat null) until its first message makes the chat. The
 * window shows one chat's tabs at a time, and an agent only ever reaches its
 * own chat's tabs. Other chats' pages stay alive, hidden, up to
 * LIVE_VIEW_CAP; past it the least recently shown chat's pages close and
 * load again from their saved history when that chat shows.
 *
 * Hidden always means view.setVisible(false). Offscreen or zero-size bounds
 * stall or freeze page capture, so they are never used to hide a view.
 */

"use strict";

const { WebContentsView, nativeImage } = require("electron");
const { appServiceMessage, attachTabPolicy, classifyNavigation, isAuthHostUrl, isLocalPageHost, portOf, reachesAppService } = require("./navigation-policy.cjs");
const { TabCdp } = require("./cdp-session.cjs");
const { BridgeError } = require("./bridge-error.cjs");
const input = require("./input.cjs");
const { PressGuard } = require("./press-guard.cjs");
const { AgentCursor, cursorLabels } = require("./cursor.cjs");
const { PickerSession } = require("./picker.cjs");
const chromeCookieImport = require("./chrome-cookie-import.cjs");
const {
  AUTH_SESSION_COOKIE_NAMES,
  GOOGLE_AUTH_COOKIE_NAMES,
  baseDomainOf,
  compareGoogleFirst,
  isLoggedOutCookie,
  isLoopbackCookieDomain,
  isNoiseCookieDomain,
  isNonAuthCookie,
  normalizeCookieDomain,
} = require("./cookie-sites.cjs");

/** @typedef {import("./contract").TabId} TabId */
/** @typedef {import("./contract").ChatKey} ChatKey */
/** @typedef {ChatKey | number} TabOwner Includes a held draft, never a view or an agent id. */
/** @typedef {import("./contract").TabState} TabState */
/** @typedef {import("./contract").PaneState} PaneState */
/** @typedef {import("./contract").RecentPage} RecentPage */
/** @typedef {import("./contract").CssRect} CssRect */
/** @typedef {import("./contract").HistoryAction} HistoryAction */
/** @typedef {import("./contract").HistoryEntry} HistoryEntry */
/** @typedef {import("./contract").BrowserImportStatus} BrowserImportStatus */

const PANE_PARTITION = "persist:gaia-browser-pane";
// Docks DevTools inside the tab's own view, so it stays in the pane and moves with it.
const DEVTOOLS_MODE = "bottom";
const RECENT_LIMIT = 8;
const IMPORTED_HISTORY_LIMIT = 500;
const SEED_RECENT_LIMIT = 6;
const SEARCH_HISTORY_MAX_LIMIT = 20;
// Chats whose recent pages are kept; the least recently visited drop first.
const RECENT_CHATS = 50;
const ERR_ABORTED = -3;
// Size a page lays out at before the pane has ever been shown; hidden, it still captures.
const HIDDEN_BOUNDS = { x: 0, y: 0, width: 1024, height: 768 };
// Keeps "GAIA is reading this page" up long enough to be seen between quick reads.
const BUSY_LINGER_MS = 1500;
// Lets a script redirect fire after load, so the agent reads where the page settled.
const SETTLE_MS = 400;
const SPA_DOM_QUIET_MS = 250;
const SPA_DOM_MAX_WAIT_MS = 1200;

function waitForDomQuietScript(quietMs, maxWaitMs) {
  return `(() => new Promise((resolve) => {
    const root = document.body || document.documentElement;
    if (!root || typeof MutationObserver !== "function") {
      resolve(false);
      return;
    }
    let settled = false;
    let quietTimer = null;
    const finish = (quiet) => {
      if (settled) return;
      settled = true;
      clearTimeout(quietTimer);
      clearTimeout(maxTimer);
      observer.disconnect();
      resolve(quiet);
    };
    const arm = () => {
      clearTimeout(quietTimer);
      quietTimer = setTimeout(() => finish(true), ${Number(quietMs)});
    };
    const observer = new MutationObserver(() => arm());
    observer.observe(root, { childList: true, subtree: true });
    const maxTimer = setTimeout(() => finish(false), ${Number(maxWaitMs)});
    arm();
  }))()`;
}
const LOAD_TIMEOUT_MS = 30000;
/** A load this slow checks that the page being left still answers. */
const LEAVE_CHECK_MS = 3000;
/** How long that page may stay silent before it counts as frozen and is ended. */
const FROZEN_MS = 7000;
/** How far each history step moves in the tab's list of pages. */
const HISTORY_STEPS = { back: -1, forward: 1, reload: 0 };
/** How long a read waits for a page that is still arriving, before it reads what is there. */
const READY_TIMEOUT_MS = 10000;
/** How long a read waits for a loaded page's own scripts to put something on it. */
const BLANK_WAIT_MS = 3000;
const PAGE_SHOWS_SCRIPT = `(() => {
  const body = document.body;
  const shows = Boolean(body) && (
    (body.innerText || "").trim() !== "" ||
    body.querySelector("a[href],button,input,select,textarea,img,svg,canvas,video,iframe,frame,object,embed") !== null ||
    [...body.querySelectorAll("*")].some((el) => el.shadowRoot)
  );
  return { state: document.readyState, shows };
})()`;
const EVAL_TIMEOUT_MS = 15000;
const ACT_TIMEOUT_MS = 15000;
const SHOT_TIMEOUT_MS = 20000;
// A page on screen answers a capture in well under this; one that isn't drawing never does.
const SHOT_TRY_MS = 3000;
const SHOT_HIDDEN_MS = 10000;
const SHOT_NUDGE_MS = 100;
/** The most of a page one picture shows, in CSS pixels a side: a taller page is cut off below this. */
const MAX_SHOT_SIDE = 4096;
// After the user clicks or types in a tab, the agent yields this long so user input can finish.
const USER_PAUSE_MS = 1500;
/** Actions that press the mouse on the page. */
const POINTER_ACTIONS = new Set(["click", "fill", "upload"]);
const USER_YIELD_MAX_MS = 6000;
// "GAIA is using this tab" stays up this long after an action, covering the model's think time between steps.
const ACT_LINGER_MS = 10000;
// The page reports the agent's own CDP input back as input events for a moment after it lands.
const AGENT_ECHO_MS = 100;
// A page may open one popup within this long of a click or keypress, as Chromium allows.
const POPUP_GESTURE_MS = 5000;
const USER_INPUT = new Set(["mouseDown", "rawKeyDown", "keyDown", "touchStart"]);
const MODIFIER_KEYS = new Set(["Meta", "Shift", "Control", "Alt", "AltGraph", "CapsLock", "Fn", "OS", "Super", "Hyper"]);
const PASSIVE_MODIFIERS = new Set(["meta", "cmd", "command", "control", "ctrl"]);
const CONTROLS = new Set(["shared", "user", "private"]);
// Electron answers a page's alert, confirm and prompt in this internal webContents
// listener: a native box over the whole window, and prompt() always cancelled.
// The pane replaces it so the user answers in the pane and the agent can answer too.
// tests/electron/pane-dialogs.test.cjs pins the Electron versions this was read in.
const RUN_DIALOG = "-run-dialog";
const CANCEL_DIALOGS = "-cancel-dialogs";
const LEAVE_MESSAGE = "Leave this page? Changes you made may not be saved.";
// Accepting a "leave this page?" box for a navigation the page started allows the next leave this long.
const LEAVE_ONCE_MS = 30000;
const SCRIPT_TIMEOUT_MS = 5000;
const MAX_SCRIPT_RESULT = 4000;
const STOPPED_WAITING = "GAIA stopped waiting for this step, so the rest of it was not sent.";
const STOPPED_FOR_DIALOG = "A box opened on the page, so GAIA stopped this step there.";
// Pages kept alive across all chats. Each is a renderer process of roughly 50 to 150 MB,
// so 12 stays near 1 to 2 GB while holding a QA chat's tabs and a few chats besides.
const LIVE_VIEW_CAP = 12;

/** True when an agent op may read or land on `url`: an origin the user approved, or one of the chat's dev servers (the bridge adds those). */
function inScope(url, allowedOrigins) {
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return false;
  }
  if (parsed.href === "about:blank") return true;
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return false;
  return allowedOrigins.includes(parsed.origin);
}

/** True for a page on this computer (localhost, 127.x, ::1, *.localhost): the only pages browser_eval runs on. */
function isLoopbackUrl(url) {
  try {
    const parsed = new URL(url);
    return (parsed.protocol === "http:" || parsed.protocol === "https:") && isLocalPageHost(parsed.hostname);
  } catch {
    return false;
  }
}

/** The origin a frame acts as, for approval: its site's, or null when it has no http(s) one. */
function frameOriginOf(frame) {
  const origin = input.frameOrigin(frame);
  return origin && /^https?:\/\//.test(origin) ? origin : null;
}

/** True for a frame the op was not approved to read: approval is per frame origin, like a page's. */
function isUnapprovedFrame(frame, allowedOrigins) {
  const origin = input.frameOrigin(frame);
  return origin === null || !allowedOrigins.includes(origin);
}

/** True when `frame` sits somewhere inside `outer`. */
function isInside(frame, outer) {
  for (let up = frame.parent; up; up = up.parent) if (up === outer) return true;
  return false;
}

/** The unapproved frames a picture must leave out: each one whose ancestors up to the page are all approved. */
function unapprovedTopFrames(wc, allowedOrigins) {
  const main = wc.mainFrame;
  return main.framesInSubtree.filter((frame) => {
    if (frame === main || !isUnapprovedFrame(frame, allowedOrigins)) return false;
    for (let up = frame.parent; up && up !== main; up = up.parent) {
      if (isUnapprovedFrame(up, allowedOrigins)) return false;
    }
    return true;
  });
}

/**
 * The page script browser_eval runs: the model's expression, awaited, as JSON
 * capped at MAX_SCRIPT_RESULT characters. Elements, functions and cycles are
 * written as short markers.
 */
function scriptSource(expression) {
  const body = expression.trim().replace(/;+$/, "");
  return `(async () => {
  let value;
  try {
    value = await (
${body}
    );
  } catch (e) {
    return { error: (e && e.name ? e.name + ": " : "") + ((e && e.message) || String(e)) };
  }
  const seen = new WeakSet();
  const json = JSON.stringify(value, (key, v) => {
    if (typeof v === "bigint") return v.toString();
    if (typeof v === "function") return "[function]";
    if (typeof Node !== "undefined" && v instanceof Node) return "[" + (v.nodeName || "node").toLowerCase() + " element]";
    if (typeof v === "object" && v !== null) {
      if (seen.has(v)) return "[already shown]";
      seen.add(v);
    }
    return v;
  });
  const text = json === undefined ? "undefined" : json;
  return { text: text.slice(0, ${MAX_SCRIPT_RESULT}), truncated: text.length > ${MAX_SCRIPT_RESULT} };
})()`;
}

function originOf(url) {
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.origin : null;
  } catch {
    return null;
  }
}

// The address bar changes before a load commits and title events can arrive
// late. Send only the title paired with this URL by Chromium, never the
// independently updated title still visible in the tab strip.
function agentTabTitle(view, url) {
  const wc = view?.webContents;
  if (!wc || wc.isDestroyed() || !url || wc.getURL() !== url) return "";
  const history = wc.navigationHistory;
  const page = history.getEntryAtIndex(history.getActiveIndex());
  return page?.url === url ? page.title : "";
}

function withTimeout(promise, ms, what) {
  let timer;
  const deadline = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new BridgeError("timeout", `${what} took longer than ${ms / 1000} s.`)), ms);
  });
  return Promise.race([promise, deadline]).finally(() => clearTimeout(timer));
}

/** What `promise` gives, or null if it takes longer than `ms`. */
function within(promise, ms) {
  let timer;
  const late = new Promise((resolve) => {
    timer = setTimeout(() => resolve(null), ms);
  });
  promise.catch(() => {});
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

/** What a read says of a page that never answered it, and the step that gets the page back. */
function notRespondingMessage(tab) {
  const what = "The page isn't responding, so it was not read. ";
  if (tab.view.webContents.isDevToolsOpened()) return `${what}It may be paused in the developer tools the user has open; ask them to resume it.`;
  if (tab.endedUrl === tab.view.webContents.mainFrame.url) {
    return "The page still isn't responding after it was reloaded, so it was not read. Don't open it again or read it again: tell the user this page keeps freezing.";
  }
  return `${what}Don't read it again yet: call browser_open with ${tab.state.url}, which reloads it if it is frozen. Text typed in it is then lost.`;
}

const ENDED_FROZEN = "The page before had stopped responding, so GAIA ended it, and text typed in it is lost.";

/** Where Chromium says it is when it could not load an address. */
const LOAD_ERROR_URL = "chrome-error://chromewebdata/";

const shotHiddenError = () =>
  new BridgeError(
    "window_hidden",
    "No picture was taken: the GAIA window is hidden or in the tray, so the page isn't drawn. Ask the user to open the GAIA window, then take the picture. browser_snapshot can still read the page's text."
  );

function isShortcut(input, key) {
  return (
    input.type === "keyDown" &&
    (input.meta || input.control) &&
    input.shift &&
    !input.alt &&
    input.key.toLowerCase() === key
  );
}

/** True for the key that toggles the pane: Cmd or Ctrl, Shift and B. */
function isToggleShortcut(input) {
  return isShortcut(input, "b");
}

/** True for the key that starts or ends picking elements: Cmd or Ctrl, Shift and S. */
function isPickShortcut(input) {
  return isShortcut(input, "s");
}

/** A crop as a PNG data URL no wider than maxWidth. */
function encodeCrop(png, maxWidth) {
  let image = nativeImage.createFromBuffer(png);
  if (image.getSize().width > maxWidth) image = image.resize({ width: maxWidth });
  return image.toPNG().toString("base64");
}

/**
 * Turn the placeholder's CSS rect into view bounds in window DIPs, clipped to
 * the window's content. Null when nothing of it is inside the window.
 *
 * @param {CssRect} rect
 * @param {number} zoomFactor The app window's zoom; CSS px times it gives DIPs.
 * @param {{ width: number, height: number }} content
 * @returns {Electron.Rectangle | null}
 */
function toViewBounds(rect, zoomFactor, content) {
  const left = Math.max(0, Math.round(rect.x * zoomFactor));
  const top = Math.max(0, Math.round(rect.y * zoomFactor));
  const right = Math.min(content.width, Math.round((rect.x + rect.width) * zoomFactor));
  const bottom = Math.min(content.height, Math.round((rect.y + rect.height) * zoomFactor));
  if (right <= left || bottom <= top) return null;
  return { x: left, y: top, width: right - left, height: bottom - top };
}

function isWebUrl(url) {
  return /^https?:/i.test(url);
}

function profileOpts(profileDir) {
  return profileDir !== undefined && profileDir !== null ? { profileDir } : {};
}

/** @returns {BrowserImportStatus} */
function defaultImportStatus() {
  return {
    lastImportedAt: null,
    profileDir: null,
    profileName: null,
    importedSiteCount: 0,
    historyImportedCount: 0,
  };
}

function upsertHistoryEntry(byUrl, raw) {
  if (!raw || typeof raw.url !== "string" || !raw.url) return;
  const url = raw.url;
  const title = typeof raw.title === "string" && raw.title.trim() ? raw.title.trim() : url;
  const visitCount = Math.max(0, Number(raw.visitCount) || 0);
  const lastVisitedAt = Math.max(0, Number(raw.lastVisitedAt) || 0);
  const prev = byUrl.get(url);
  if (prev) {
    if (
      (lastVisitedAt >= prev.lastVisitedAt && typeof raw.title === "string" && raw.title.trim()) ||
      (prev.title === prev.url && title !== url)
    ) {
      prev.title = title;
    }
    prev.visitCount = Math.max(prev.visitCount, visitCount);
    prev.lastVisitedAt = Math.max(prev.lastVisitedAt, lastVisitedAt);
  } else {
    byUrl.set(url, { url, title, visitCount, lastVisitedAt });
  }
}

/** Merge history entries by URL, keeping max visitCount and lastVisitedAt, sorted newest first. */
function mergeHistoryEntries(existing, incoming, cap = IMPORTED_HISTORY_LIMIT) {
  /** @type {Map<string, HistoryEntry>} */
  const byUrl = new Map();
  for (const list of [existing, incoming]) {
    if (!Array.isArray(list)) continue;
    for (const raw of list) upsertHistoryEntry(byUrl, raw);
  }
  return [...byUrl.values()]
    .sort((a, b) => b.lastVisitedAt - a.lastVisitedAt || b.visitCount - a.visitCount)
    .slice(0, cap);
}

/** Pick up to maxCount distinct-origin RecentPage entries, preferring higher visitCount then recency. */
function seedRecentFromHistory(entries, maxCount = SEED_RECENT_LIMIT) {
  if (!Array.isArray(entries) || entries.length === 0) return [];
  const ranked = [...entries]
    .filter((e) => e && typeof e.url === "string" && e.url)
    .sort((a, b) => (Number(b.visitCount) || 0) - (Number(a.visitCount) || 0) || (Number(b.lastVisitedAt) || 0) - (Number(a.lastVisitedAt) || 0));
  const seenOrigins = new Set();
  /** @type {RecentPage[]} */
  const seeded = [];
  for (const entry of ranked) {
    const key = originOf(entry.url) || entry.url;
    if (seenOrigins.has(key)) continue;
    seenOrigins.add(key);
    seeded.push({
      url: entry.url,
      title: typeof entry.title === "string" && entry.title.trim() ? entry.title.trim() : entry.url,
    });
    if (seeded.length >= maxCount) break;
  }
  return seeded;
}

const AUTH_PATH_RE = /(?:^|\/)(?:log[_-]?in|sign[_-]?in|sign[_-]?out|log[_-]?out|oauth[^/]*|auth(?:enticate|orize)?|sso|saml|rejected)(?:\.[a-z0-9]+)?(?:\/|$)/i;

function isGoogleSigninRejectedUrl(rawUrl) {
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return false;
  }
  if (parsed.protocol !== "https:") return false;
  const host = parsed.hostname.toLowerCase().replace(/\.$/, "");
  if (host !== "accounts.google.com") return false;
  return (
    parsed.pathname === "/v3/signin/rejected" ||
    parsed.pathname.startsWith("/v3/signin/rejected/") ||
    parsed.pathname === "/signin/rejected" ||
    parsed.pathname.startsWith("/signin/rejected/")
  );
}

/**
 * Group active non-loopback session cookies by registrable site and choose the best https URL to open each site.
 *
 * @param {Array<{ domain?: string, name?: string, value?: string, expirationDate?: number }>} cookies
 * @param {RecentPage[]} [recentPages]
 * @returns {import("./contract").SignedInSite[]}
 */
function groupSignedInSites(cookies, recentPages = []) {
  const now = Date.now();
  /** @type {Map<string, { cookieCount: number, subdomains: Map<string, number>, hasGoogleAuth: boolean, hasAuthSession: boolean }>} */
  const groups = new Map();
  /** @type {Set<string>} */
  const loggedOutSites = new Set();
  for (const cookie of cookies || []) {
    if (!cookie) continue;
    if (typeof cookie.expirationDate === "number" && cookie.expirationDate > 0 && cookie.expirationDate * 1000 < now) {
      continue;
    }
    const domain = normalizeCookieDomain(cookie.domain);
    if (!domain || isLoopbackCookieDomain(domain)) continue;
    const site = baseDomainOf(domain);
    if (!site || isNoiseCookieDomain(site)) continue;
    const name = String(cookie.name || "").trim().toLowerCase();
    if (isLoggedOutCookie(cookie)) {
      loggedOutSites.add(site);
    }
    if (isNonAuthCookie(cookie)) continue;
    let entry = groups.get(site);
    if (!entry) {
      entry = { cookieCount: 0, subdomains: new Map(), hasGoogleAuth: false, hasAuthSession: false };
      groups.set(site, entry);
    }
    entry.cookieCount += 1;
    if (site === "google.com" && GOOGLE_AUTH_COOKIE_NAMES.has(name)) {
      entry.hasGoogleAuth = true;
    }
    if (AUTH_SESSION_COOKIE_NAMES.has(name)) {
      entry.hasAuthSession = true;
    }
    if (domain !== site) {
      entry.subdomains.set(domain, (entry.subdomains.get(domain) || 0) + 1);
    }
  }

  for (const site of loggedOutSites) {
    const entry = groups.get(site);
    if (entry && !entry.hasAuthSession) groups.delete(site);
  }

  let sawRejectedGoogle = false;
  /** @type {Map<string, string>} */
  const recentUrlBySite = new Map();
  /** @type {Map<string, number>} */
  const recentRankBySite = new Map();
  for (const page of recentPages || []) {
    if (!page || typeof page.url !== "string") continue;
    if (isGoogleSigninRejectedUrl(page.url)) {
      sawRejectedGoogle = true;
      continue;
    }
    let parsed;
    try {
      parsed = new URL(page.url);
    } catch {
      continue;
    }
    if (parsed.protocol !== "https:") continue;
    const host = normalizeCookieDomain(parsed.hostname);
    if (!host) continue;
    const site = baseDomainOf(host);
    if (!groups.has(site)) continue;
    if (!recentRankBySite.has(site)) {
      recentRankBySite.set(site, recentRankBySite.size);
    }
    if (recentUrlBySite.has(site)) continue;
    if (host !== site && isAuthHostUrl(parsed.href)) continue;
    const targetUrl = AUTH_PATH_RE.test(parsed.pathname) ? parsed.origin : parsed.href;
    recentUrlBySite.set(site, targetUrl);
  }

  if (sawRejectedGoogle) {
    const google = groups.get("google.com");
    if (google && !google.hasGoogleAuth) groups.delete("google.com");
  }

  const sites = [];
  for (const [site, entry] of groups.entries()) {
    let url = recentUrlBySite.get(site) || null;
    if (!url) {
      let preferredHost = site;
      const nonAuthSubs = [...entry.subdomains.entries()].filter(([sub]) => !isAuthHostUrl(`https://${sub}`));
      if (nonAuthSubs.length > 0) {
        nonAuthSubs.sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
        preferredHost = nonAuthSubs[0][0];
      }
      url = `https://${preferredHost}`;
    }
    sites.push({ site, url, cookieCount: entry.cookieCount });
  }
  return sites.sort((a, b) => {
    const googleOrder = compareGoogleFirst(a.site, b.site);
    if (googleOrder !== 0) return googleOrder;
    const aRecent = recentRankBySite.get(a.site) ?? Infinity;
    const bRecent = recentRankBySite.get(b.site) ?? Infinity;
    if (aRecent !== bRecent) return aRecent - bRecent;
    if (a.cookieCount !== b.cookieCount) return b.cookieCount - a.cookieCount;
    return a.site.localeCompare(b.site);
  });
}

class PaneHost {
  /**
   * @param {{
   *   window: Electron.BrowserWindow,
   *   session: Electron.Session,
   *   publish: (state: PaneState) => void,
   *   blockedPorts: () => number[],
   *   recentStore: { load: () => Map<ChatKey, RecentPage[]>, save: (pages: Map<ChatKey, RecentPage[]>) => void },
   *   historyStore?: { load: () => HistoryEntry[], save: (entries: HistoryEntry[]) => void },
   *   importStatusStore?: { load: () => BrowserImportStatus, save: (status: BrowserImportStatus) => void },
   *   goneChats: Set<string>,
   *   locale?: string,
   *   onToggleRequest: () => void,
   *   onShowRequest: (chat: string) => void,
   *   openExternal: (url: string) => void,
   *   onPicked: (event: import("./contract").PickEvent) => void,
   *   createCdp?: (webContents: Electron.WebContents) => TabCdp,
   *   createPicker?: (deps: ConstructorParameters<typeof PickerSession>[0]) => PickerSession,
   *   chromeImporter?: typeof chromeCookieImport,
   * }} deps
   */
  constructor(deps) {
    const historyStore = deps.historyStore || { load: () => [], save: () => {} };
    const importStatusStore = deps.importStatusStore || { load: defaultImportStatus, save: () => {} };
    this.deps = { ...deps, historyStore, importStatusStore };
    this.chromeImporter = deps.chromeImporter || chromeCookieImport;
    this.window = deps.window;
    this.presses = new PressGuard();
    /** Every chat's tabs; each record's `chat` says whose. */
    /** @type {Map<TabId, { chat: TabOwner, state: TabState, view: Electron.WebContentsView | null }>} */
    this.tabs = new Map();
    /** Each chat's own active tab. A chat with no tabs has no entry. */
    /** @type {Map<TabOwner, TabId>} */
    this.activeByChat = new Map();
    /** @type {ChatKey} The chat the window shows; the bridge's attach answers from it. */
    this.shown = null;
    /** Chats most recently shown first: whose pages to close first past LIVE_VIEW_CAP. */
    /** @type {TabOwner[]} */
    this.recency = [null];
    this.nextId = 1;
    this.visible = false;
    this.occluded = false;
    /** @type {Electron.Rectangle | null} */
    this.bounds = null;
    /** Each chat's recent pages, the chat visited last at the end. */
    /** @type {Map<TabOwner, RecentPage[]>} */
    this.recent = deps.recentStore.load();
    /** Recent pages seeded from imported history: shown, but never written to the plain-text recent file. */
    this.seededRecent = new WeakSet();
    const loadedHistory = this.deps.historyStore.load();
    /** Imported browsing history entries used for address bar suggestions. */
    /** @type {HistoryEntry[]} */
    this.importedHistory = Array.isArray(loadedHistory) ? loadedHistory.slice(0, IMPORTED_HISTORY_LIMIT) : [];
    const loadedImportStatus = this.deps.importStatusStore.load();
    /** App-wide summary of the last browser import. */
    /** @type {BrowserImportStatus} */
    this.importStatus =
      loadedImportStatus && typeof loadedImportStatus === "object"
        ? { ...defaultImportStatus(), ...loadedImportStatus }
        : defaultImportStatus();
    /** Cache of profileDir -> display name observed during previewChromeLogins. */
    /** @type {Map<string, string>} */
    this.knownProfileNames = new Map();
    this.disposed = false;
    /** A page missed a click while the window was hidden, and the window has not been opened since. */
    this.missedWhileHidden = false;
    this._onWindowOpened = () => {
      this.missedWhileHidden = false;
    };
    this.window.on("show", this._onWindowOpened);
    this.window.on("restore", this._onWindowOpened);
    /** Chats the user deleted, shared by every window this app run; their ids never come back. */
    /** @type {Set<string>} */
    this.gone = deps.goneChats;
    /** @type {{ tabId: TabId, session: PickerSession } | null} */
    this.picker = null;
    this.pickingPaused = false;
    this.pickRuns = 0;
    this.nextPickRef = 1;
    this._cookieDebounceTimer = null;
    this._onCookieChanged = () => {
      if (this.disposed) return;
      clearTimeout(this._cookieDebounceTimer);
      this._cookieDebounceTimer = setTimeout(() => {
        this._cookieDebounceTimer = null;
        if (!this.disposed) this.notifySignedInSitesChanged();
      }, 250);
      this._cookieDebounceTimer.unref?.();
    };
    const cookiesApi = deps.session && deps.session.cookies;
    if (cookiesApi && typeof cookiesApi.on === "function") {
      cookiesApi.on("changed", this._onCookieChanged);
    }
  }

  /** The tab the user sees: the shown chat's active tab, or null while that chat has none. */
  get activeTabId() {
    return this.activeByChat.get(this.shown) ?? null;
  }

  /** @returns {PaneState} */
  state() {
    return {
      chat: this.shown,
      visible: this.visible,
      occluded: this.occluded,
      tabs: this.chatTabs(this.shown).map((t) => ({ ...t.state })),
      activeTabId: this.activeTabId,
      recent: (this.recent.get(this.shown) ?? []).slice(),
      picking: this.picker !== null,
    };
  }

  // ── Placement ─────────────────────────────────────────────────────────

  /** @param {CssRect} rect */
  setBounds(rect) {
    const content = this.window.getContentBounds();
    const zoom = this.window.webContents.getZoomFactor();
    this.bounds = toViewBounds(rect, zoom, content);
    this.syncViews();
  }

  /**
   * The chat the window shows and whether its pane is open, set together so
   * a switch never shows one chat's pages under another's open state. An
   * open pane on a chat with no tabs gets a new tab page.
   *
   * @param {ChatKey} chat
   * @param {boolean} visible
   * @param {boolean} [pickingPaused] The first message already owns its selection.
   */
  setView(chat, visible, pickingPaused = false) {
    if (chat !== null) this.requireLiveChat(chat);
    const before = this.shown;
    if (chat !== before) {
      this.stopPicking();
      this.shown = chat;
      this.recency = [chat, ...this.recency.filter((c) => c !== chat)];
      if (before !== null) this.releaseDialogs(before);
      for (const tab of this.chatTabs(chat)) if (tab.saved) this.restoreView(tab);
    }
    this.visible = visible;
    this.pickingPaused = pickingPaused;
    if (!visible || pickingPaused) this.stopPicking();
    if (visible && this.activeTabId === null) this.activeByChat.set(chat, this.addTab(chat));
    this.trimViews(chat);
    this.syncViews();
    this.publish();
  }

  /**
   * Transfer the draft in place. A numeric ticket is local to this window.
   * Neither a real session id nor the next draft (null) can select its tabs.
   * @param {import("./contract").DraftClaim} claim
   */
  claimDraft(claim) {
    const direct = typeof claim === "string";
    const from = direct || claim.action === "hold" ? null : claim.ticket;
    if (!direct && claim.action === "discard") {
      for (const tab of this.chatTabs(claim.ticket)) this.dropTab(tab);
      this.activeByChat.delete(claim.ticket);
      this.recent.delete(claim.ticket);
      return;
    }
    const to = direct ? claim : claim.action === "hold" ? claim.ticket : claim.sessionId;
    if (typeof to === "string") this.requireLiveChat(to);
    if (typeof to === "number" && this.activeByChat.has(to)) return;
    const moved = this.chatTabs(from);
    for (const tab of moved) tab.chat = to;
    const active = this.activeByChat.get(from);
    this.activeByChat.delete(from);
    if (active !== undefined && (to === null || !this.activeByChat.has(to))) {
      if (to === this.shown) this.stopPicking();
      this.activeByChat.set(to, active);
    }
    // A failed request can be restored into a pane that is already on
    // screen. No chat switch will reload its pages after memory pressure.
    if (to === this.shown && moved.length) {
      for (const tab of moved) if (tab.saved) this.restoreView(tab);
      this.trimViews(to);
    }
    const pages = this.recent.get(from);
    if (pages) {
      this.recent.delete(from);
      const urls = new Set(pages.map((page) => page.url));
      const rest = (this.recent.get(to) ?? []).filter((page) => !urls.has(page.url));
      this.recent.set(to, [...pages, ...rest].slice(0, RECENT_LIMIT));
      this.saveRecent();
    }
    if (from === null && this.shown === null) {
      if (typeof to === "number") {
        this.stopPicking();
        this.visible = false;
      } else {
        this.shown = to;
        this.recency = [to, ...this.recency.filter((c) => c !== to)];
      }
    }
    this.syncViews();
    this.publish();
  }

  /**
   * The user deleted the chat: close its tabs, and refuse its id from now on.
   *
   * @param {string} sessionId
   */
  forgetChat(sessionId) {
    this.gone.add(sessionId);
    this.presses.endTurn(sessionId);
    for (const tab of this.chatTabs(sessionId)) this.dropTab(tab);
    this.activeByChat.delete(sessionId);
    this.recency = this.recency.filter((c) => c !== sessionId);
    if (this.recent.delete(sessionId)) this.saveRecent();
    this.syncViews();
    this.publish();
  }

  /** @param {string} chat */
  requireLiveChat(chat) {
    if (this.gone.has(chat)) throw new Error(`Chat ${chat} was deleted, so the browser pane has no tabs for it.`);
  }

  /**
   * While an app overlay covers the pane the live view is hidden, since a
   * native view would paint over the overlay. Resolves with a still frame of
   * the page for the placeholder, or null when no page was showing.
   *
   * @param {boolean} occluded
   * @returns {Promise<string | null>}
   */
  async setOccluded(occluded) {
    const wasShown = this.isShown();
    this.occluded = occluded;
    this.syncViews();
    this.publish();
    const tab = this.shownTab();
    const view = tab && tab.view;
    if (!occluded || !wasShown || !view) return null;
    // A hidden view still captures a fresh frame, so hiding first keeps the overlay clear.
    const image = await view.webContents.capturePage();
    return image.toDataURL();
  }

  // ── Tabs ──────────────────────────────────────────────────────────────

  /**
   * A new tab in the shown chat, from the user.
   *
   * @param {string | null} url null opens a new tab page.
   * @returns {TabId}
   */
  openTab(url) {
    return this.openTabIn(this.shown, url);
  }

  /**
   * A new tab that becomes `chat`'s active tab, or with `behind` waits in the
   * tab strip. A popup opens in its opener's chat.
   *
   * @param {TabOwner} chat
   * @param {string | null} url
   * @param {{ behind?: boolean }} [options]
   * @returns {TabId}
   */
  openTabIn(chat, url, { behind = false } = {}) {
    if (typeof chat === "string") this.requireLiveChat(chat);
    if (chat === this.shown && !behind) this.stopPicking();
    const id = this.addTab(chat);
    if (!behind) this.activeByChat.set(chat, id);
    if (url !== null) this.navigateTab(this.requireTab(id), url);
    this.syncViews();
    this.publish();
    return id;
  }

  /** @param {TabId} id */
  closeTab(id) {
    this.removeTab(this.userTab(id));
  }

  /** Close `tab` and show the one beside it if it was its chat's active tab. */
  removeTab(tab) {
    const { chat } = tab;
    const { id } = tab.state;
    const order = this.chatTabs(chat).map((t) => t.state.id);
    const index = order.indexOf(id);
    this.dropTab(tab);
    const rest = order.filter((t) => t !== id);
    if (rest.length === 0) {
      // Closing the chat's last tab leaves a new tab page, never an empty open pane.
      this.activeByChat.set(chat, this.addTab(chat));
    } else if (this.activeByChat.get(chat) === id) {
      this.activeByChat.set(chat, rest[Math.min(index, rest.length - 1)]);
    }
    this.syncViews();
    this.publish();
  }

  /** @param {TabId} id */
  selectTab(id) {
    const tab = this.userTab(id);
    this.activate(tab);
  }

  /** Make `tab` its chat's active tab. */
  activate(tab) {
    if (tab.chat === this.shown && tab.state.id !== this.activeTabId) this.stopPicking();
    this.activeByChat.set(tab.chat, tab.state.id);
    this.syncViews();
    this.publish();
  }

  /**
   * @param {TabId} id
   * @param {string} url Already a full URL; the address bar normalizes what was typed.
   */
  navigate(id, url) {
    this.navigateTab(this.userTab(id), url);
  }

  navigateTab(tab, url) {
    const verdict = classifyNavigation(url, { blockedPorts: this.deps.blockedPorts() });
    if (!verdict.allowed) {
      tab.state.notice = { kind: "blocked", url, message: verdict.message };
      this.publish();
      return;
    }
    this.load(tab, url).catch((err) => {
      // did-fail-load puts the failure on the tab; this only keeps the rejection handled.
      console.warn(`[browser-pane] ${url} did not finish loading: ${err.message}`);
    });
  }

  /** Start loading an already-allowed URL; resolves when the page loads, rejects if it doesn't. */
  load(tab, url) {
    const view = this.ensureView(tab, url);
    if (isAuthHostUrl(url)) this.suspendAuthCdp(tab, { inFlight: true });
    tab.leaving = () => this.load(tab, url);
    tab.state.notice = null;
    tab.state.url = url;
    const wc = view.webContents;
    const loading = wc.isCrashed() ? this.loadAfterCrash(tab, url) : wc.loadURL(url);
    this.publish();
    return this.pastFrozenPage(tab, loading, () => this.loadAfterCrash(tab, url));
  }

  /** Load `url` where a page ended. Chromium then lists the same address twice, and Back would seem to do nothing. */
  async loadAfterCrash(tab, url) {
    const wc = tab.view.webContents;
    const nav = wc.navigationHistory;
    const before = nav.getActiveIndex();
    await wc.loadURL(url);
    const [ended, now] = [before, before + 1].map((index) => nav.getEntryAtIndex(index));
    if (nav.getActiveIndex() !== before + 1 || !ended || !now || ended.url !== now.url) return;
    nav.removeEntryAtIndex(before);
    this.readNavigation(tab);
    this.publish();
  }

  /**
   * Chromium loads nothing until the page being left lets go, which a page
   * stuck in a script never does. End such a page, and load `again`.
   */
  async pastFrozenPage(tab, loading, again) {
    const wc = tab.view.webContents;
    let onLeft;
    const left = new Promise((resolve) => {
      onLeft = () => resolve(true);
      wc.once("did-navigate", onLeft);
      loading.then(onLeft, onLeft);
    });
    try {
      const current = this.leaveGuard(tab);
      if (!(await this.isFrozen(tab, current, left)) || !current()) return await loading;
      await this.endFrozenPage(tab);
      if (!current()) throw new BridgeError("navigation_failed", "Navigation was stopped.");
      return await again();
    } finally {
      wc.removeListener("did-navigate", onLeft);
    }
  }

  /** Stop, a change of control or another navigation cancels this recovery, even across awaits. */
  leaveGuard(tab) {
    const wc = tab.view.webContents;
    const current = () =>
      tab.leaveCheck === current &&
      this.tabs.get(tab.state.id) === tab &&
      tab.view?.webContents === wc &&
      !wc.isDestroyed() &&
      tab.state.dialog === null &&
      !wc.isDevToolsOpened();
    tab.leaveCheck = current;
    return current;
  }

  /**
   * True once the page has kept GAIA waiting for about 10 s, gives no answer,
   * and nothing explains its silence. With `left`, the page is asked only once
   * leaving it takes a while.
   *
   * @param {Promise<unknown> | null} left Settles when the page has been left.
   */
  async isFrozen(tab, current, left = null) {
    const wc = tab.view.webContents;
    if (left && (await within(left, LEAVE_CHECK_MS))) return false;
    if (!current() || wc.isCrashed()) return false;
    const answer = wc.mainFrame.executeJavaScript("0", false).then(() => true, () => true);
    const answered = left ? within(Promise.race([left, answer]), FROZEN_MS) : within(answer, LEAVE_CHECK_MS + FROZEN_MS);
    return !(await answered) && current() && !wc.isCrashed();
  }

  async endFrozenPage(tab) {
    const wc = tab.view.webContents;
    tab.endedUrl = wc.mainFrame.url;
    const gone = new Promise((resolve) => wc.once("render-process-gone", resolve));
    wc.forcefullyCrashRenderer();
    await gone;
    if (tab.scope) tab.scope.endedFrozen = true;
  }

  /**
   * @param {TabId} id
   * @param {HistoryAction} action
   */
  history(id, action) {
    this.historyStep(this.userTab(id), action).catch((err) => {
      console.warn(`[browser-pane] ${action} did not finish: ${err.message}`);
    });
  }

  /** Take a history step; resolves when its load finishes. */
  historyStep(tab, action) {
    if (!tab.view) throw new Error(`Tab ${tab.state.id} has no page to ${action}; open a page in it first.`);
    const wc = tab.view.webContents;
    if (action === "stop") {
      tab.leaveCheck = null;
      wc.stop();
      return Promise.resolve();
    }
    if (!Object.hasOwn(HISTORY_STEPS, action)) throw new Error(`Unknown history action "${action}"; use back, forward, reload or stop.`);
    const nav = wc.navigationHistory;
    if ((action === "back" && !nav.canGoBack()) || (action === "forward" && !nav.canGoForward())) return Promise.resolve();
    const target = nav.getActiveIndex() + HISTORY_STEPS[action];
    tab.leaving = () => this.historyStep(tab, action);
    const done = this.nextLoad(wc);
    if (action === "back") nav.goBack();
    else if (action === "forward") nav.goForward();
    else wc.reload();
    return this.pastFrozenPage(tab, done, () => {
      const again = this.nextLoad(wc);
      // By place, not another step: a second "back" could skip a page.
      if (action === "reload") wc.reload();
      else nav.goToIndex(target);
      return again;
    });
  }

  /** @param {TabId} id */
  toggleDevTools(id) {
    const tab = this.userTab(id);
    if (!tab.view) throw new Error(`Tab ${id} has no page to inspect; open a page in it first.`);
    const wc = tab.view.webContents;
    if (wc.isDevToolsOpened()) wc.closeDevTools();
    else wc.openDevTools({ mode: DEVTOOLS_MODE });
  }

  /**
   * Who may drive a tab: shared with the agent, held by the user (the agent
   * is paused there), or private (the agent can't see it at all).
   *
   * @param {TabId} id
   * @param {import("./contract").TabControl} control
   */
  setControl(id, control) {
    if (!CONTROLS.has(control)) throw new Error(`Unknown tab control "${control}"; use shared, user or private.`);
    const tab = this.userTab(id);
    if (tab.state.control !== control) tab.leaveCheck = null;
    tab.state.control = control;
    tab.state.pauseReason = control === "user" ? "user" : null;
    tab.state.loginReason = null;
    // Resume means go now, not after the last click's pause runs out.
    if (control === "shared") tab.userInputAt = 0;
    if ((control === "user" || control === "private") && tab.cursor) {
      tab.cursor.hide({ immediate: true }).catch(() => {});
    }
    this.publish();
  }

  /**
   * The user's Responsive choice. While it is set, an agent viewport request
   * is reported back to the agent and not applied.
   *
   * @param {TabId} id
   * @param {import("./contract").ViewportChoice | null} choice null fills the pane again.
   */
  async setUserViewport(id, choice) {
    const tab = this.userTab(id);
    tab.state.viewport = choice ? { ...choice, source: "user" } : null;
    this.publish();
    await this.applyViewport(tab);
  }

  /** Writes recent pages to disk, leaving out those seeded from imported history (kept encrypted in the history store). */
  saveRecent() {
    /** @type {Map<ChatKey, RecentPage[]>} */
    const kept = new Map();
    for (const [chat, list] of this.recent) {
      if (typeof chat === "number") continue;
      const own = list.filter((page) => !this.seededRecent.has(page));
      if (own.length > 0) kept.set(chat, own);
    }
    this.deps.recentStore.save(kept);
  }

  /** Clears the pane's cookies, storage, cache, tab histories, recent pages, and imported history. Nothing outside the pane. */
  async clearBrowsingData() {
    const ses = this.deps.session;
    await Promise.all([ses.clearStorageData(), ses.clearCache(), ses.clearAuthCache()]);
    this.recent.clear();
    this.saveRecent();
    this.importedHistory = [];
    this.deps.historyStore.save([]);
    this.importStatus = defaultImportStatus();
    this.deps.importStatusStore.save(this.importStatus);
    for (const tab of this.tabs.values()) {
      if (tab.saved) {
        const current = tab.saved.entries[tab.saved.index];
        tab.saved = { entries: [{ url: current.url, title: current.title }], index: 0 };
        tab.state.canGoBack = false;
        tab.state.canGoForward = false;
      }
      if (!tab.view) continue;
      tab.view.webContents.navigationHistory.clear();
      this.readNavigation(tab);
    }
    this.publish();
    this.flushSignedInSitesChanged();
  }

  /** @returns {Promise<import("./contract").SignedInSite[]>} */
  async listSignedInSites() {
    const ses = this.deps.session;
    const cookies = ses && ses.cookies && typeof ses.cookies.get === "function" ? await ses.cookies.get({}) : [];
    const recentPages = [];
    const shownRecent = this.recent.get(this.shown);
    if (shownRecent) recentPages.push(...shownRecent);
    for (const [chat, list] of [...this.recent.entries()].reverse()) {
      if (chat === this.shown) continue;
      recentPages.push(...list);
    }
    return groupSignedInSites(cookies, recentPages);
  }

  /**
   * Clear cookies and site storage for one site and return the remaining signed-in sites.
   *
   * @param {string} site
   * @returns {Promise<import("./contract").SignedInSite[]>}
   */
  async signOutSite(site) {
    if (typeof site !== "string") {
      throw new Error(`Browser pane: site must be a non-empty string, got ${JSON.stringify(site)}`);
    }
    const target = normalizeCookieDomain(site);
    if (!target) {
      throw new Error(`Browser pane: site must be a non-empty string, got ${JSON.stringify(site)}`);
    }
    const ses = this.deps.session;
    const cookies = ses && ses.cookies && typeof ses.cookies.get === "function" ? await ses.cookies.get({}) : [];
    const hosts = new Set([target]);
    const removals = [];
    for (const cookie of cookies || []) {
      if (!cookie) continue;
      const domain = normalizeCookieDomain(cookie.domain);
      if (domain !== target && !domain.endsWith(`.${target}`)) continue;
      hosts.add(domain);
      if (ses.cookies && typeof ses.cookies.remove === "function") {
        const scheme = cookie.secure ? "https" : "http";
        const cookiePath = cookie.path && cookie.path.startsWith("/") ? cookie.path : "/";
        removals.push(ses.cookies.remove(`${scheme}://${domain}${cookiePath}`, cookie.name));
      }
    }
    await Promise.all(removals);

    const matchingTabs = [];
    const storageOrigins = new Set([...hosts].map((host) => `https://${host}`));
    this.forEachLiveHttpTab((_tab, wc, parsed, host) => {
      if (baseDomainOf(host) === target || host === target || host.endsWith(`.${target}`)) {
        storageOrigins.add(parsed.origin);
        matchingTabs.push(wc);
      }
    });

    if (ses && typeof ses.clearStorageData === "function") {
      await Promise.all(
        [...storageOrigins].map((origin) =>
          Promise.resolve(ses.clearStorageData({ origin })).catch(() => {})
        )
      );
    }
    for (const wc of matchingTabs) {
      if (typeof wc.reload === "function") wc.reload();
    }
    this.flushSignedInSitesChanged();
    return await this.listSignedInSites();
  }

  /** @param {string} [profileDir] @returns {Promise<import("./contract").ChromeImportPreview>} */
  async previewChromeLogins(profileDir) {
    const preview = await this.chromeImporter.listImportableChromeSites(profileOpts(profileDir));
    if (preview && Array.isArray(preview.profiles)) {
      for (const profile of preview.profiles) {
        if (profile && typeof profile.dir === "string" && profile.dir && typeof profile.name === "string" && profile.name) {
          this.knownProfileNames.set(profile.dir, profile.name);
        }
      }
    }
    return preview;
  }

  /** @param {string[]} sites @param {string} [profileDir] @param {import("./contract").ChromeImportOptions} [options] @returns {Promise<import("./contract").ChromeImportResult>} */
  async importChromeLogins(sites, profileDir, options = {}) {
    const includeHistory = Boolean(options && options.includeHistory);
    const siteList = Array.isArray(sites) ? sites : [];
    const rawResult =
      siteList.length === 0 && includeHistory
        ? { ok: true, importedSites: [], importedCookies: 0, skippedCookies: 0, hasGoogle: false }
        : await this.chromeImporter.importChromeSites({
            session: this.deps.session,
            sites: siteList,
            ...profileOpts(profileDir),
          });
    const result = { ...rawResult };

    if (siteList.length > 0) {
      const importedSet = new Set(Array.isArray(result.importedSites) ? result.importedSites : []);
      const hasGoogle = Boolean(result.hasGoogle);

      this.forEachLiveHttpTab((tab, wc, _parsed, host) => {
        if (tab.state.notice && tab.state.notice.kind === "auth-blocked" && hasGoogle) {
          tab.state.notice = null;
          Promise.resolve(this.load(tab, "https://mail.google.com")).catch((err) => {
            console.warn(`[browser-pane] Loading https://mail.google.com after Chrome import failed: ${err.message}`);
          });
          return;
        }
        if (importedSet.has(baseDomainOf(host)) && typeof wc.reload === "function") {
          wc.reload();
        }
      });
    }

    if (includeHistory && typeof this.chromeImporter.readImportableHistory === "function") {
      const rawImported = await Promise.resolve(
        this.chromeImporter.readImportableHistory({
          ...profileOpts(profileDir),
          limit: IMPORTED_HISTORY_LIMIT,
        })
      );
      const importedEntries = Array.isArray(rawImported) ? rawImported : [];
      this.importedHistory = mergeHistoryEntries(this.importedHistory, importedEntries, IMPORTED_HISTORY_LIMIT);
      this.deps.historyStore.save(this.importedHistory);

      const currentRecent = this.recent.get(this.shown);
      let seededRecents = false;
      if ((!currentRecent || currentRecent.length === 0) && importedEntries.length > 0) {
        const seeded = seedRecentFromHistory(importedEntries, SEED_RECENT_LIMIT);
        if (seeded.length > 0) {
          this.recent.delete(this.shown);
          for (const page of seeded) this.seededRecent.add(page);
          this.recent.set(this.shown, seeded);
          for (const old of [...this.recent.keys()].slice(0, -RECENT_CHATS)) this.recent.delete(old);
          this.saveRecent();
          seededRecents = true;
        }
      }

      result.importedHistoryCount = importedEntries.length;
      if (seededRecents) this.publish();
    }

    const resolvedDir = profileDir || this.importStatus.profileDir || null;
    const resolvedName =
      (profileDir && this.knownProfileNames.get(profileDir)) ||
      (resolvedDir && this.knownProfileNames.get(resolvedDir)) ||
      (resolvedDir && resolvedDir === this.importStatus.profileDir ? this.importStatus.profileName : null) ||
      resolvedDir ||
      null;
    this.importStatus = {
      lastImportedAt: Date.now(),
      profileDir: resolvedDir,
      profileName: resolvedName,
      importedSiteCount:
        siteList.length > 0
          ? (Array.isArray(result.importedSites) ? result.importedSites.length : this.importStatus.importedSiteCount)
          : this.importStatus.importedSiteCount,
      historyImportedCount: this.importedHistory.length,
    };
    this.deps.importStatusStore.save(this.importStatus);
    this.flushSignedInSitesChanged();

    return result;
  }

  /** @returns {BrowserImportStatus} */
  getImportStatus() {
    return { ...this.importStatus, historyImportedCount: this.importedHistory.length };
  }

  /**
   * Search GAIA's own recent pages and imported browsing history for address bar suggestions.
   *
   * @param {string} [query]
   * @param {number} [limit]
   * @returns {HistoryEntry[]}
   */
  searchHistory(query = "", limit = 8) {
    const q = String(query || "").trim().toLowerCase();
    const maxResults = Math.min(Math.max(1, Math.floor(Number(limit) || 8)), SEARCH_HISTORY_MAX_LIMIT);

    /** @type {Map<string, HistoryEntry>} */
    const byUrl = new Map();
    const shownPages = this.recent.get(this.shown);
    if (Array.isArray(shownPages)) {
      for (const page of shownPages) {
        if (page && typeof page.url === "string") {
          upsertHistoryEntry(byUrl, { url: page.url, title: page.title || page.url, visitCount: 1, lastVisitedAt: 0 });
        }
      }
    }
    for (const [chat, list] of [...this.recent.entries()].reverse()) {
      if (chat === this.shown || !Array.isArray(list)) continue;
      for (const page of list) {
        if (page && typeof page.url === "string") {
          upsertHistoryEntry(byUrl, { url: page.url, title: page.title || page.url, visitCount: 1, lastVisitedAt: 0 });
        }
      }
    }
    for (const entry of this.importedHistory) {
      upsertHistoryEntry(byUrl, entry);
    }

    const scored = [];
    for (const entry of byUrl.values()) {
      if (!q) {
        scored.push({ tier: 0, entry });
        continue;
      }
      let hostname = "";
      try {
        hostname = new URL(entry.url).hostname.toLowerCase();
      } catch {
        hostname = "";
      }
      const bareHostname = hostname.replace(/^www\./, "");
      const urlLower = entry.url.toLowerCase();
      const titleLower = entry.title.toLowerCase();
      let tier = 0;
      if (hostname.startsWith(q) || bareHostname.startsWith(q)) {
        tier = 3;
      } else if (hostname.includes(q)) {
        tier = 2;
      } else if (urlLower.includes(q) || titleLower.includes(q)) {
        tier = 1;
      }
      if (tier > 0) scored.push({ tier, entry });
    }

    scored.sort(
      (a, b) =>
        b.tier - a.tier ||
        b.entry.visitCount - a.entry.visitCount ||
        b.entry.lastVisitedAt - a.entry.lastVisitedAt
    );

    return scored.slice(0, maxResults).map((item) => item.entry);
  }

  /** @param {TabId} id */
  openExternal(id) {
    const { url } = this.userTab(id).state;
    if (url === null || !isWebUrl(url)) {
      throw new Error(`Tab ${id} has no web page to open in the system browser.`);
    }
    this.deps.openExternal(url);
  }

  // ── Element picker ────────────────────────────────────────────────────

  /** Start picking elements on the tab the user is looking at, or end it if it runs. */
  async togglePicking() {
    if (this.pickingPaused) return;
    if (this.picker) {
      this.stopPicking();
      return;
    }
    const tab = this.shownTab();
    if (!tab || !tab.view || tab.state.url === null) {
      throw new Error("There is no page to pick from: open a page in the browser pane first.");
    }
    const wc = tab.view.webContents;
    const run = ++this.pickRuns;
    const session = (this.deps.createPicker || ((d) => new PickerSession(d)))({
      cdp: tab.cdp,
      wc,
      allocateRef: () => `p${this.nextPickRef++}`,
      encodeCrop,
      onSelection: (elements) => {
        if (this.picker?.session === session) this.deps.onPicked({ chat: this.shown, run, elements });
      },
      onEnd: () => {
        if (this.picker && this.picker.session === session) {
          this.picker = null;
          this.publish();
        }
      },
    });
    this.picker = { tabId: tab.state.id, session };
    this.publish();
    try {
      await session.start();
    } catch (err) {
      if (this.picker?.session !== session) return;
      this.picker = null;
      this.publish();
      throw new Error(`Could not start picking elements on ${tab.state.url}: ${err.message}`);
    }
    // Switching chats can stop the picker while the page is getting ready.
    if (this.picker?.session === session) wc.focus();
  }

  /** End picking, keeping the chips already made. */
  stopPicking() {
    if (!this.picker) return;
    const { session } = this.picker;
    this.picker = null;
    this.publish();
    session.stop().catch((err) => console.error(`[browser-pane] Ending the element picker failed: ${err.message}`));
  }

  // ── Agent ops (the bridge) ────────────────────────────────────────────
  //
  // Every op that loads or reads a page takes allowedOrigins: this chat's dev
  // servers plus the origins Python's site gate approved for that one call. A
  // page or frame on any other origin is never read or shown in a picture,
  // and a navigation that would land on one while the op runs is stopped.
  //
  // Every op names its chat (sessionId) and only ever finds that chat's
  // tabs: another chat's tab id is "no such tab", like a closed one.

  /** @param {string} sessionId */
  attachSession(sessionId) {
    if (this.disposed || sessionId !== this.shown || this.gone.has(sessionId)) return { status: "not_in_desktop" };
    return { status: "attached", tabId: this.activeTabId, paneVisible: this.isShown() };
  }

  /** @param {string} sessionId */
  requireSession(sessionId) {
    if (sessionId !== this.shown || this.gone.has(sessionId)) {
      throw new BridgeError(
        "not_in_desktop",
        "This chat isn't the one open in the GAIA window, so it can't use the browser pane now. Ask the user to open this chat there."
      );
    }
  }

  /**
   * The tabs the agent may know about: its own chat's, without private ones; an active private tab reads as none.
   *
   * @param {string} sessionId
   */
  listTabs(sessionId) {
    const active = this.activeByChat.get(sessionId) ?? null;
    const visible = this.chatTabs(sessionId).filter(({ state }) => state.control !== "private");
    return {
      tabs: visible.map(({ state, view }) => ({
        id: state.id,
        url: state.url,
        title: agentTabTitle(view, state.url),
        active: state.id === active,
        openedBy: state.openedBy,
        control: state.control,
        pauseReason: state.pauseReason,
        loginReason: state.loginReason,
      })),
      activeTabId: visible.some(({ state }) => state.id === active) ? active : null,
      ...(this.missedWhileHidden ? { windowNeeded: true } : {}),
    };
  }

  /**
   * @param {string} sessionId
   * @param {TabId | null} id null means the chat's active tab, the one the user sees.
   */
  agentTab(sessionId, id) {
    const active = this.activeByChat.get(sessionId);
    if (id === null && active === undefined) {
      throw new BridgeError("no_page", "This chat has no tab in the browser pane yet. Open one with browser_open(url).");
    }
    const tab = this.tabs.get(id === null ? active : id);
    if (tab && tab.state.control === "private" && id === null) {
      throw new BridgeError(
        "private_tab",
        "The user marked the tab they are looking at private, so GAIA can't see or use it. Open your own tab with browser_open(url), or ask the user to switch tabs."
      );
    }
    // Another chat's tab and a private tab are invisible to the agent, so naming one gets the same answer as a closed tab.
    if (!tab || tab.chat !== sessionId || tab.state.control === "private") throw new BridgeError("no_such_tab", `No browser pane tab "${id}"; it may have been closed.`);
    return tab;
  }

  windowHidden() {
    return !this.window.isVisible() || this.window.isMinimized();
  }

  /**
   * Keep a tab's page drawing while the agent works in it, even with the pane
   * out of sight. Chromium stops drawing a page in a covered window, and a page
   * that has never been drawn silently loses every click sent to it.
   */
  setAwake(tab, awake) {
    if (!awake && !tab.awake) return;
    tab.awake = awake;
    const wc = tab.view && tab.view.webContents;
    if (wc && !wc.isDestroyed()) wc.setBackgroundThrottling(!awake);
  }

  /** Agent input lands only when the user has not paused the tab (manually or for sign-in). */
  requireAgentInput(tab) {
    if (tab.state.control === "user") {
      if (tab.state.pauseReason === "login") {
        throw new BridgeError(
          "user_active",
          "This browser tab is paused for sign-in. Ask the user to finish signing in and press Resume in the browser pane (or reply in chat when ready)."
        );
      }
      throw new BridgeError(
        "user_active",
        "FAILED: this step was not done. The user paused GAIA in this browser tab. Stop using the browser now. Tell the user which steps are not done, and ask how to continue (they can press Resume in the browser pane)."
      );
    }
  }

  /** Wait briefly for recent user clicks or typing to settle before dispatching agent input. */
  async yieldToUserInput(tab) {
    let waited = 0;
    while (tab.userInputAt > 0) {
      const elapsed = Date.now() - tab.userInputAt;
      if (elapsed >= USER_PAUSE_MS || waited >= USER_YIELD_MAX_MS || tab.state.control !== "shared") break;
      const step = Math.max(10, Math.min(USER_PAUSE_MS - elapsed, USER_YIELD_MAX_MS - waited));
      await new Promise((resolve) => setTimeout(resolve, step));
      waited += step;
    }
    this.requireAgentInput(tab);
  }

  requirePage(tab, allowedOrigins) {
    const wc = tab.view && tab.view.webContents;
    if (!wc || tab.state.url === null) {
      throw new BridgeError("no_page", "The browser pane shows a new tab page with no web page in it. Open one with browser_open(url).");
    }
    const url = wc.getURL() || tab.state.url;
    if (!inScope(url, allowedOrigins)) {
      throw new BridgeError("off_scope", `The page is on ${originOf(url) || url}, which this call was not approved to read.`, {
        origin: originOf(url) || url,
      });
    }
    if (isAuthHostUrl(url) || isAuthHostUrl(tab.state.url || "")) {
      this.suspendAuthCdp(tab);
    } else {
      const loading = typeof wc.isLoading === "function" && wc.isLoading();
      this.reconcileAuthCdp(tab, url, { allowResume: !loading });
    }
    return wc;
  }

  /** Detach CDP for an identity-provider page or an in-flight navigation to one. */
  suspendAuthCdp(tab, { inFlight = false } = {}) {
    if (!tab) return;
    if (inFlight) tab.authNavInFlight = true;
    if (tab.cdp && typeof tab.cdp.suspendForAuth === "function") tab.cdp.suspendForAuth();
    if (tab.cursor) tab.cursor.hide({ immediate: true }).catch(() => {});
  }

  /** Keep CDP auth suspension aligned with a committed main-frame URL. */
  reconcileAuthCdp(tab, url, { allowResume = true } = {}) {
    if (!tab || !tab.cdp || !url) return;
    if (isAuthHostUrl(url)) {
      this.suspendAuthCdp(tab);
    } else if (allowResume && !tab.authNavInFlight && tab.cdp.suspendedForAuth && typeof tab.cdp.resumeAfterAuth === "function") {
      tab.cdp.resumeAfterAuth();
    }
  }

  /**
   * Run one agent op on a tab: shows the strip, and stops navigations off the
   * allowed origins. An acting op shows "GAIA is using this tab", which stays
   * up between the agent's steps.
   */
  async withAgent(tab, allowedOrigins, fn, { acting = false } = {}) {
    tab.busy = (tab.busy || 0) + 1;
    clearTimeout(tab.busyTimer);
    this.setAwake(tab, !this.windowHidden());
    tab.state.agentBusy = true;
    if (acting) {
      clearTimeout(tab.actTimer);
      tab.state.agentActing = true;
    }
    tab.scope = { allowed: allowedOrigins, blocked: null, acting, opened: [] };
    this.publish();
    try {
      const result = await fn();
      if (tab.scope.refused) throw tab.scope.refused;
      if (tab.scope.blocked) throw this.blockedError(tab.scope.blocked);
      return result;
    } catch (err) {
      // Whatever went wrong next, the page and its text are gone.
      if (!tab.scope?.endedFrozen || !(err instanceof BridgeError)) throw err;
      throw new BridgeError(err.code, `${ENDED_FROZEN} ${err.message}`, err.data);
    } finally {
      tab.scope = null;
      tab.busy -= 1;
      if (tab.busy === 0) {
        tab.busyTimer = setTimeout(() => {
          if (tab.busy !== 0 || !this.tabs.has(tab.state.id)) return;
          this.setAwake(tab, false);
          tab.state.agentBusy = false;
          if (!tab.state.agentActing && tab.cursor) tab.cursor.hide().catch(() => {});
          this.publish();
        }, BUSY_LINGER_MS);
        tab.busyTimer.unref?.();
      }
      if (acting) {
        tab.actTimer = setTimeout(() => {
          if (!this.tabs.has(tab.state.id)) return;
          tab.state.agentActing = false;
          if (!tab.state.agentBusy && tab.cursor) tab.cursor.hide({ immediate: false }).catch(() => {});
          this.publish();
        }, ACT_LINGER_MS);
        tab.actTimer.unref?.();
      }
    }
  }

  blockedError(url) {
    const origin = originOf(url) || url;
    return new BridgeError("blocked_navigation", `Stopped the page from going to ${url}; ${origin} was not approved.`, { url, origin });
  }

  /** @param {string} sessionId @param {string} url @param {string[]} allowedOrigins */
  async agentOpen(sessionId, url, allowedOrigins) {
    this.checkAgentUrl(url, allowedOrigins);
    const resolving = this.checkAgentAddress(url);
    if (resolving) await resolving;
    const id = this.addTab(sessionId);
    const tab = this.requireTab(id);
    tab.state.openedBy = sessionId;
    if (sessionId === this.shown) this.stopPicking();
    this.activeByChat.set(sessionId, id);
    this.syncViews();
    this.deps.onShowRequest(sessionId);
    await this.withAgent(tab, allowedOrigins, () => this.agentLoad(tab, url));
    return this.listTabs(sessionId);
  }

  /** browser_tabs(switch_to): show one of the chat's own tabs. */
  agentSelect(sessionId, id) {
    this.activate(this.agentTab(sessionId, id));
    return this.listTabs(sessionId);
  }

  /** Reveal the chat's browser pane without navigating anywhere yet. */
  agentShow(sessionId) {
    this.requireSession(sessionId);
    const visible = this.chatTabs(sessionId).filter(({ state }) => state.control !== "private");
    if (visible.length === 0) {
      const id = this.addTab(sessionId);
      const tab = this.requireTab(id);
      tab.state.openedBy = sessionId;
      this.activeByChat.set(sessionId, id);
      this.syncViews();
    }
    this.deps.onShowRequest(sessionId);
    this.publish();
    return this.listTabs(sessionId);
  }

  /** Hand a tab to the user so they can sign in, hiding the agent cursor and pausing automation there. */
  agentPauseForLogin(sessionId, id, reason = null) {
    this.requireSession(sessionId);
    this.deps.onShowRequest(sessionId);
    const tab = this.agentTab(sessionId, id);
    if (!tab.view || !tab.state.url || tab.state.url === "about:blank") {
      throw new BridgeError("no_page", "Cannot pause a blank tab for sign-in. Open a page first.");
    }
    if (this.activeByChat.get(sessionId) !== tab.state.id) {
      this.activate(tab);
    }
    if (tab.cursor) tab.cursor.hide({ immediate: true }).catch(() => {});
    clearTimeout(tab.busyTimer);
    clearTimeout(tab.actTimer);
    tab.busyTimer = null;
    tab.actTimer = null;
    this.setAwake(tab, false);
    tab.state.agentBusy = false;
    tab.state.agentActing = false;
    tab.leaveCheck = null;
    tab.state.control = "user";
    tab.state.pauseReason = "login";
    const trimmedReason = typeof reason === "string" ? reason.trim() : "";
    tab.state.loginReason = trimmedReason || null;
    this.publish();
    return {
      tabId: tab.state.id,
      url: tab.state.url,
      title: agentTabTitle(tab.view, tab.state.url),
      control: tab.state.control,
      pauseReason: tab.state.pauseReason,
      loginReason: tab.state.loginReason,
    };
  }

  /**
   * @param {string} sessionId
   * @param {TabId | null} id
   * @param {string} to A URL, or back, forward or reload.
   * @param {string[]} allowedOrigins
   */
  async agentNavigate(sessionId, id, to, allowedOrigins) {
    const tab = this.agentTab(sessionId, id);
    this.requireAgentInput(tab);
    if (tab.userInputAt > 0 && Date.now() - tab.userInputAt < USER_PAUSE_MS) {
      await this.yieldToUserInput(tab);
      this.agentTab(sessionId, tab.state.id);
    }
    this.requireNoDialog(tab, allowedOrigins);
    let endedFrozen = false;
    if (to === "back" || to === "forward" || to === "reload") {
      if (!tab.view) throw new BridgeError("no_page", "This tab has no page yet, so it has no history.");
      const wc = tab.view.webContents;
      const nav = wc.navigationHistory;
      if (to === "back" && !nav.canGoBack()) throw new BridgeError("navigation_failed", "There is no earlier page in this tab.", { url: wc.getURL() });
      if (to === "forward" && !nav.canGoForward()) throw new BridgeError("navigation_failed", "There is no later page in this tab.", { url: wc.getURL() });
      // History moves no will-navigate sees, so the page it lands on is checked before it moves.
      const entries = nav.getAllEntries();
      const dest = (entries[nav.getActiveIndex() + HISTORY_STEPS[to]] || {}).url || "";
      if (!inScope(dest, allowedOrigins)) throw this.offScopeError(dest, "open");
      const reply = await this.withAgent(tab, allowedOrigins, async () => {
        const done = withTimeout(this.historyStep(tab, to), LOAD_TIMEOUT_MS, "The page");
        let went;
        try {
          went = await this.raceDialog(tab, done);
          this.agentTab(sessionId, tab.state.id);
          if (went.dialog) {
            if (to !== "back") throw this.dialogError(went.dialog, allowedOrigins);
            return { ...this.actedReply(tab, wc, null), uncertain: true };
          }
          await this.settle(wc);
        } catch (err) {
          this.agentTab(sessionId, tab.state.id);
          if (to !== "back") throw err;
          // A second browser_back would skip a page if the first one already moved.
          return { ...this.actedReply(tab, wc, err), uncertain: !went };
        }
        this.agentTab(sessionId, tab.state.id);
        if (to === "back") return this.actedReply(tab, wc, null);
        endedFrozen = Boolean(tab.scope.endedFrozen);
      });
      if (reply) return reply;
    } else {
      this.checkAgentUrl(to, allowedOrigins);
      const resolving = this.checkAgentAddress(to);
      if (resolving) {
        await resolving;
        this.requireAgentInput(this.agentTab(sessionId, tab.state.id));
      }
      this.deps.onShowRequest(sessionId);
      endedFrozen = await this.withAgent(tab, allowedOrigins, () => this.agentLoad(tab, to));
      this.agentTab(sessionId, tab.state.id);
    }
    const wc = tab.view.webContents;
    // Where a page lands is the agent's to read only on an approved site.
    if (!inScope(wc.getURL(), allowedOrigins)) {
      const err = this.offScopeError(wc.getURL(), "read");
      if (endedFrozen) err.message = `${ENDED_FROZEN} ${err.message}`;
      throw err;
    }
    return { tabId: tab.state.id, url: wc.getURL(), title: wc.getTitle(), ...(endedFrozen ? { endedFrozen } : {}) };
  }

  /**
   * browser_open on the address the tab already shows. A page that answers is
   * left as it is, so what was typed in it stays; one that froze or crashed is
   * loaded again, and so is an address that never loaded.
   *
   * @param {string} sessionId
   * @param {TabId | null} id
   * @param {string[]} allowedOrigins
   * @returns {Promise<{ reloaded: boolean }>} reloaded: a page was lost to a freeze or crash.
   */
  async agentReopen(sessionId, id, allowedOrigins) {
    const tab = this.agentTab(sessionId, id);
    this.requireAgentInput(tab);  // A declined request must not cancel the user's own reload.
    const wc = this.requirePage(tab, allowedOrigins);
    return this.withAgent(tab, allowedOrigins, async () => {
      const current = this.leaveGuard(tab);
      const crashed = wc.isCrashed();
      const failed = !crashed && wc.mainFrame.url === LOAD_ERROR_URL;
      if (!crashed && !failed) {
        const checked = await this.raceDialog(tab, this.isFrozen(tab, current));
        this.agentTab(sessionId, tab.state.id);
        if (checked.dialog || !checked.value) return { reloaded: false };
      }
      this.requireAgentInput(tab);
      const { url } = tab.state;
      this.checkAgentUrl(url, allowedOrigins);
      await this.checkAgentAddress(url);
      this.requireAgentInput(this.agentTab(sessionId, tab.state.id));
      if (!current() || tab.state.url !== url || wc.isCrashed() !== crashed) return { reloaded: false };
      if (crashed) {
        tab.endedUrl = url;
        tab.scope.endedFrozen = true;
      } else if (!failed) {
        await this.endFrozenPage(tab);
        this.requireAgentInput(this.agentTab(sessionId, tab.state.id));
        if (!current()) throw new BridgeError("navigation_failed", "The reload was stopped.");
      }
      await this.agentLoad(tab, url);
      return { reloaded: !failed };
    });
  }

  /** A page or frame on a site this call was not approved for; names the site, never the address or title. */
  offScopeError(url, verb) {
    const origin = originOf(url) || "a page that is not a web address";
    return new BridgeError("off_scope", `The page is on ${origin}, which this call was not approved to ${verb}.`, { origin });
  }

  /**
   * Refuse an address whose name resolves to one of GAIA's own services on
   * this computer. Only an address on one of those ports needs the lookup, so
   * any other returns null at once and the load starts without waiting.
   */
  checkAgentAddress(url) {
    const parsed = new URL(url);
    const ports = this.deps.blockedPorts();
    if (!ports.includes(portOf(parsed))) return null;
    return reachesAppService(parsed, ports, this.deps.lookup).then((reaches) => {
      if (reaches) throw new BridgeError("blocked_url", appServiceMessage(parsed), { url });
    });
  }

  /** Why the pane would refuse `url` whatever the user approves, or "". Never looks a name up: nobody approved it yet. */
  urlRefusal(url) {
    const verdict = classifyNavigation(url, { blockedPorts: this.deps.blockedPorts() });
    return verdict.allowed ? "" : verdict.message;
  }

  checkAgentUrl(url, allowedOrigins) {
    const verdict = classifyNavigation(url, { blockedPorts: this.deps.blockedPorts() });
    if (!verdict.allowed) throw new BridgeError("blocked_url", verdict.message, { url });
    if (!inScope(url, allowedOrigins)) throw this.blockedError(url);
  }

  /** Load `url` for the agent; true when the page before it was frozen and had to be ended. */
  async agentLoad(tab, url) {
    try {
      const loaded = await this.raceDialog(tab, withTimeout(this.load(tab, url), LOAD_TIMEOUT_MS, `Loading ${url}`));
      if (loaded.dialog) throw this.dialogError(loaded.dialog, tab.scope.allowed);
    } catch (err) {
      if (tab.scope && tab.scope.blocked) throw this.blockedError(tab.scope.blocked);
      // "Leave this page?" stops the load first; the box is the answer, not the failed load.
      if (tab.state.dialog) throw this.dialogError(tab.state.dialog, tab.scope.allowed);
      if (err instanceof BridgeError) throw err;
      // An in-scope client or canonical-URL redirect (e.g. Reddit /r/cryptocurrency -> /r/CryptoCurrency)
      // aborts the original loadURL() promise with ERR_ABORTED (-3) while the replacement navigation loads.
      const isAborted =
        err &&
        (err.errno === ERR_ABORTED ||
          err.code === "ERR_ABORTED" ||
          /ERR_ABORTED\s*\(-3\)/.test(String(err.message || "")));
      if (isAborted && tab.view) {
        const wc = tab.view.webContents;
        if (wc.isLoading()) {
          const done = await this.raceDialog(tab, this.nextLoad(wc));
          if (done.dialog) throw this.dialogError(done.dialog, tab.scope.allowed);
        }
        if (tab.scope && tab.scope.blocked) throw this.blockedError(tab.scope.blocked);
      } else {
        throw new BridgeError("navigation_failed", err.message, { url });
      }
    }
    await this.settle(tab.view.webContents);
    if (tab.scope && tab.scope.blocked) throw this.blockedError(tab.scope.blocked);
    return Boolean(tab.scope && tab.scope.endedFrozen);
  }

  /** Resolves when the next navigation in `wc` finishes, or rejects after LOAD_TIMEOUT_MS. */
  nextLoad(wc) {
    let done;
    const finished = new Promise((resolve) => {
      done = resolve;
      wc.once("did-stop-loading", done);
      // A same-document history step never starts loading, so it never stops either.
      wc.once("did-navigate-in-page", done);
    });
    return withTimeout(finished, LOAD_TIMEOUT_MS, "The page").finally(() => {
      wc.removeListener("did-stop-loading", done);
      wc.removeListener("did-navigate-in-page", done);
    });
  }

  /** Wait until the page has something to read: one read too early looks like an empty page. */
  async pageReady(wc) {
    if (typeof wc.isLoadingMainFrame !== "function") return;
    const start = Date.now();
    while (!wc.isDestroyed()) {
      const loading = wc.isLoadingMainFrame();
      const left = start + (loading ? READY_TIMEOUT_MS : BLANK_WAIT_MS) - Date.now();
      const main = wc.mainFrame;
      const arrived = Boolean(main.url) && main.url !== "about:blank";
      if (!loading && !arrived) return;
      // A page that has only begun to arrive answers with nothing at all.
      const page = arrived
        ? await withTimeout(main.executeJavaScript(PAGE_SHOWS_SCRIPT, false), Math.max(left, 500), "Loading the page").catch(() => null)
        : null;
      if (page && page.shows && page.state !== "loading") return;
      if (left <= 0) {
        if (!loading || (page && page.shows)) return;
        throw new BridgeError("timeout", "The page is still loading and shows nothing yet, so it was not read. That doesn't mean an earlier step failed. Call browser_snapshot again in a moment.");
      }
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
  }

  /** Wait briefly for a script redirect or SPA route render, and for its load if one starts. */
  async settle(wc) {
    let started = false;
    let spaNavigated = false;
    const onStart = (details) => {
      if (details && details.isMainFrame && !details.isSameDocument) started = true;
    };
    const onSpaNav = (_event, _url, isMainFrame) => {
      if (isMainFrame !== false) spaNavigated = true;
    };
    wc.on("did-start-navigation", onStart);
    wc.on("did-navigate-in-page", onSpaNav);
    await new Promise((resolve) => setTimeout(resolve, SETTLE_MS));
    wc.removeListener("did-start-navigation", onStart);
    wc.removeListener("did-navigate-in-page", onSpaNav);
    if (started && wc.isLoading()) {
      await this.nextLoad(wc).catch(() => {});
    } else if (
      spaNavigated &&
      wc &&
      (!wc.isDestroyed || !wc.isDestroyed()) &&
      wc.mainFrame &&
      typeof wc.mainFrame.executeJavaScript === "function"
    ) {
      await withTimeout(
        wc.mainFrame.executeJavaScript(waitForDomQuietScript(SPA_DOM_QUIET_MS, SPA_DOM_MAX_WAIT_MS), false),
        SPA_DOM_MAX_WAIT_MS + 300,
        "Waiting for page update"
      ).catch(() => {});
    }
  }

  /**
   * Run a script in the page's frames. The script is Python's own (the
   * snapshot or find script), never text from the model.
   */
  async agentEvaluate(sessionId, id, script, args, frames, allowedOrigins, label = null) {
    const tab = this.agentTab(sessionId, id);
    const wc = this.requirePage(tab, allowedOrigins);
    this.requireNoDialog(tab, allowedOrigins);
    return this.withAgent(tab, allowedOrigins, async () => {
      if (tab.cursor && tab.state.control === "shared") {
        tab.cursor.setStatus(label || cursorLabels(this.deps.locale).observing, { thinking: true, eyes: "read" }).catch(() => {});
      }
      const ready = await this.raceDialog(tab, this.pageReady(wc));
      if (ready.dialog) throw this.dialogError(ready.dialog, allowedOrigins);
      this.requirePage(tab, allowedOrigins);
      const main = wc.mainFrame;
      const targets = frames === "all" ? [main, ...main.framesInSubtree.filter((f) => f !== main)] : [main];
      const code = `(${script})(${JSON.stringify(args)})`;
      const results = [];
      for (const frame of targets) {
        const frameId = frame === main ? null : `${frame.processId}:${frame.routingId}`;
        const origin = frameOriginOf(frame);
        // A frame from another site is read only once that site is approved, like a page on it.
        if (frame !== main && isUnapprovedFrame(frame, allowedOrigins)) {
          results.push({ frameId, url: frame.url, origin, ok: false, error: `Not read: a frame from ${origin || frame.url}, which was not approved.`, unapproved: origin });
          continue;
        }
        const moved = () => frame !== main && frameOriginOf(frame) !== origin;
        try {
          const read = await this.raceDialog(tab, withTimeout(frame.executeJavaScript(code, false), EVAL_TIMEOUT_MS, "Reading the page"));
          if (read.dialog) throw this.dialogError(read.dialog, allowedOrigins);
          if (frame === main) tab.endedUrl = null;
          if (moved()) throw new Error("Not read: the frame moved to another site while GAIA was reading it.");
          results.push({ frameId, url: frame.url, origin, ok: true, value: read.value });
        } catch (err) {
          if (err instanceof BridgeError && err.code === "dialog_open") throw err;
          if (frame === main && err.code === "timeout") {
            // Its frames share the stuck page: asking each would only repeat the wait.
            results.push({ frameId, url: frame.url, origin, ok: false, error: notRespondingMessage(tab) });
            break;
          }
          // Moving can also make the read itself fail.
          results.push({ frameId, url: frame.url, origin, ok: false, error: err.message, ...(moved() ? { moved: true } : {}) });
        }
      }
      this.requirePage(tab, allowedOrigins);
      if (tab.cursor && tab.state.control === "shared") {
        tab.cursor.setStatus(cursorLabels(this.deps.locale).thinking, { thinking: true, eyes: "think" }).catch(() => {});
      }
      const userInteracted = Boolean(tab.userTouchedSinceEval);
      tab.userTouchedSinceEval = false;
      return { tabId: tab.state.id, url: wc.getURL(), frames: results, pressed: this.presses.lines(sessionId, wc.getURL()), ...(userInteracted ? { userInteracted: true } : {}) };
    }, { acting: Boolean(label) });
  }

  /** @param {string} sessionId @param {TabId | null} id */
  async agentOrigin(sessionId, id) {
    const tab = this.agentTab(sessionId, id);
    const url = tab.view ? tab.view.webContents.getURL() || tab.state.url : tab.state.url;
    const origin = url ? originOf(url) : null;
    const hasCookies = origin ? (await this.deps.session.cookies.get({ url: origin })).length > 0 : false;
    const main = tab.view ? tab.view.webContents.mainFrame : null;
    const frameOrigins = main
      ? [...new Set(main.framesInSubtree.filter((f) => f !== main).map(frameOriginOf))].filter((o) => o && o !== origin)
      : [];
    return { tabId: tab.state.id, url, origin, hasCookies, frameOrigins };
  }

  async agentScreenshot(sessionId, id, clip, maxWidth, allowedOrigins) {
    const tab = this.agentTab(sessionId, id);
    // One at a time per tab: overlapping captures of a page can leave it at the wrong size.
    const before = tab.shooting;
    let done;
    tab.shooting = new Promise((resolve) => {
      done = resolve;
    });
    try {
      await before;
      const wc = this.requirePage(tab, allowedOrigins);
      this.requireNoDialog(tab, allowedOrigins);
      // In the tray nothing is drawn, so a capture would only ever time out.
      if (!this.window.isVisible() && !this.window.isMinimized()) throw shotHiddenError();
      return await this.withAgent(tab, allowedOrigins, async () => {
        const shot = await this.raceDialog(tab, this.whilePageLives(tab, wc, this.takePicture(tab, wc, clip, maxWidth, allowedOrigins)));
        if (shot.dialog) throw this.dialogError(shot.dialog, allowedOrigins);
        return shot.value;
      });
    } finally {
      done();
    }
  }

  /** `work`, or a clear error once the page crashes or takes too long: a dead page never answers DevTools. */
  async whilePageLives(tab, wc, work) {
    const crashed = () => new BridgeError("no_page", "No picture was taken: the page stopped working. Open it again with browser_open(url).");
    let onGone;
    const gone = new Promise((_, reject) => {
      onGone = () => reject(crashed());
      wc.once("render-process-gone", onGone);
      if (wc.isCrashed()) onGone();
    });
    try {
      return await withTimeout(Promise.race([work, gone]), SHOT_TIMEOUT_MS, "No picture was taken: the page may be stuck, so open it again with browser_open(url). It");
    } catch (err) {
      work.catch(() => {});
      throw err;
    } finally {
      wc.removeListener("render-process-gone", onGone);
    }
  }

  /**
   * One capture, also of a page nobody can see: Chromium draws no new frame for
   * it, and a capture waits for one. Electron's own capture marks the page as
   * watched, and a clipped capture with repaints makes the frame arrive.
   */
  async capture(tab, wc, rect) {
    const onScreen = this.isShown() && this.activeTabId === tab.state.id && !this.windowHidden();
    let shot = null;
    if (onScreen) {
      shot = tab.cdp.screenshot(rect);
      const png = await within(shot, SHOT_TRY_MS);
      if (png) return png;
    }
    let clip = rect;
    if (!clip) {
      shot = null;
      const at = await input.context(tab.cdp).exec(wc.mainFrame, "({ x: scrollX, y: scrollY, width: innerWidth, height: innerHeight })");
      clip = { ...at, width: Math.max(1, at.width), height: Math.max(1, at.height) };
    }
    // One request, however long it takes: overlapping clipped captures leave the page stuck at the clip's size.
    shot = shot || tab.cdp.screenshot(clip);
    const nudge = setInterval(() => {
      if (wc.isDestroyed()) return;
      wc.capturePage(undefined, { stayHidden: false, stayAwake: true }).catch(() => {});
      wc.invalidate();
    }, SHOT_NUDGE_MS);
    try {
      const png = await within(shot, SHOT_HIDDEN_MS);
      if (png) return png;
    } finally {
      clearInterval(nudge);
    }
    throw this.windowHidden() ? shotHiddenError() : new BridgeError("timeout", "No picture was taken: the page is not drawing. Wait for it to settle, or open it again.");
  }

  async takePicture(tab, wc, clip, maxWidth, allowedOrigins) {
    const ctx = input.context(tab.cdp);
    let rect = null;
    let cut = false;
    if (clip) {
      const frame = input.frameFor(wc, clip.frameId);
      if (frame !== wc.mainFrame && unapprovedTopFrames(wc, allowedOrigins).some((f) => f === frame || isInside(frame, f))) {
        const origin = frameOriginOf(frame) || frame.url;
        throw new BridgeError("off_scope", `That element is in a frame from ${origin}, which this call was not approved to show.`, { origin });
      }
      const box = await input.elementBox(ctx, frame, clip.selector);
      // The clip is in page coordinates: the box is in the viewport, so add how far the page scrolled.
      const scrolled = await ctx.exec(wc.mainFrame, "({ x: scrollX, y: scrollY })");
      rect = { ...box, x: box.x + scrolled.x, y: box.y + scrolled.y, width: Math.min(box.width, MAX_SHOT_SIDE), height: Math.min(box.height, MAX_SHOT_SIDE) };
      cut = box.width > MAX_SHOT_SIDE || box.height > MAX_SHOT_SIDE;
    }
    // A picture shows every frame on screen, so none may be from a site the user hasn't approved,
    // before the capture or after it (a frame can appear while it is taken).
    const frameGen = tab.frameGen;
    await this.requireNoShownFrames(tab, allowedOrigins);
    let image;
    try {
      const capture = () => this.capture(tab, wc, rect);
      const png = tab.cursor ? await tab.cursor.withHidden(capture) : await capture();
      image = nativeImage.createFromBuffer(png);
      if (!image.getSize().width) throw new Error("the page has nothing to show at this size");
    } catch (err) {
      if (err instanceof BridgeError) throw err;
      throw new BridgeError("internal", `Could not take a picture of the page: ${err.message}`);
    }
    await this.requireNoShownFrames(tab, allowedOrigins);
    if (tab.frameGen !== frameGen) {
      throw new BridgeError("off_scope", "No picture was taken: the page's frames changed while it was being taken. Try again.");
    }
    const full = image.getSize();
    const scale = Math.min(1, maxWidth / full.width, MAX_SHOT_SIDE / full.height);
    if (scale < 1) image = image.resize({ width: Math.max(1, Math.round(full.width * scale)) });
    const size = image.getSize();
    this.requirePage(tab, allowedOrigins);
    return { png: image.toPNG().toString("base64"), width: size.width, height: size.height, url: wc.getURL(), cut };
  }

  /** Refuse a picture while the page shows a frame from a site this call wasn't approved for. */
  async requireNoShownFrames(tab, allowedOrigins) {
    let sites;
    try {
      sites = await tab.cdp.shownUnapprovedSites(allowedOrigins);
    } catch (err) {
      throw new BridgeError("internal", `No picture was taken: GAIA could not check the page's frames (${err.message}).`);
    }
    if (sites.length === 0) return;
    const named = [...new Set(sites.map((s) => s || "a frame with no site of its own"))];
    throw new BridgeError(
      "off_scope",
      `No picture was taken: the page shows frames from ${named.join(", ")}, which the user has not approved. ` +
        "Call browser_snapshot to ask the user about those sites, then take the picture.",
      { origin: named[0], origins: named }
    );
  }

  async agentLogs(sessionId, id, query, allowedOrigins) {
    const tab = this.agentTab(sessionId, id);
    const wc = this.requirePage(tab, allowedOrigins);
    return this.withAgent(tab, allowedOrigins, async () => ({ ...tab.cdp.logs(query), url: wc.getURL() }));
  }

  /**
   * The only way the agent changes a page: a click, typing, or a key, as
   * trusted input (input.cjs). Refused in a tab the user paused; yields briefly
   * to recent user input. Waits for a navigation the action starts. A popup
   * opens behind this tab. Fails only when the page was sent nothing; whatever
   * goes wrong later comes back in the reply's `after`.
   *
   * @param {string} sessionId
   * @param {TabId | null} id
   * @param {import("./contract").ActAction} action
   * @param {import("./contract").ActTarget | null} target
   * @param {string[]} allowedOrigins
   */
  async agentAct(sessionId, id, action, target, allowedOrigins) {
    const tab = this.agentTab(sessionId, id);
    this.requireAgentInput(tab);
    if (this.missedWhileHidden && POINTER_ACTIONS.has(action.kind)) throw input.windowHiddenError();
    if (tab.userInputAt > 0 && Date.now() - tab.userInputAt < USER_PAUSE_MS) {
      await this.yieldToUserInput(tab);
    }
    const wc = this.requirePage(tab, allowedOrigins);
    this.requireNoDialog(tab, allowedOrigins);
    const frame = target ? input.frameFor(wc, target.frameId) : null;
    // Input in a frame lands on that frame's site, which needs approval like a page on it.
    if (frame && frame !== wc.mainFrame && isUnapprovedFrame(frame, allowedOrigins)) {
      const origin = frameOriginOf(frame) || "a frame with no site of its own";
      throw new BridgeError("off_scope", `That element is in a frame from ${origin}, which this call was not approved to use.`, { origin });
    }
    this.deps.onShowRequest(sessionId);
    return this.withAgent(
      tab,
      allowedOrigins,
      async () => {
        const pressIn = frame || wc.focusedFrame || wc.mainFrame;
        // The step itself refuses a key in an unapproved frame, so nothing there is read.
        const readable = pressIn === wc.mainFrame || !isUnapprovedFrame(pressIn, allowedOrigins);
        let press = null;
        if (readable) {
          const looking = this.presses.check(sessionId, pressIn, target && target.selector, action);
          const looked = await this.raceDialog(tab, looking);
          // The user can switch chats or take the tab back while the page answers.
          this.requireSession(sessionId);
          if (this.agentTab(sessionId, id) !== tab || this.requirePage(tab, allowedOrigins) !== wc) {
            throw new BridgeError("not_actionable", "Nothing was pressed: the browser tab changed while reading the page.");
          }
          this.requireAgentInput(tab);
          if (looked.dialog) throw this.dialogError(looked.dialog, allowedOrigins);
          press = looked.value;
        }
        const stop = { reason: null };
        const baseCtx = input.context(tab.cdp, stop);
        const { sent } = baseCtx;
        tab.dispatching = true;
        this.noteGesture(tab);
        tab.agentGestureAt = Date.now();
        let done;
        let trouble = null;
        try {
          const ctx = {
            ...baseCtx,
            send: (method, params, sessionId) => {
              if (method === "Input.dispatchMouseEvent" && params && params.type === "mousePressed") {
                this.recordAgentEcho(tab, { type: "mouseDown", x: Math.round(params.x), y: Math.round(params.y) });
              } else if (
                method === "Input.dispatchKeyEvent" &&
                params &&
                (params.type === "keyDown" || params.type === "rawKeyDown")
              ) {
                this.recordAgentEcho(tab, { type: params.type });
              }
              return baseCtx.send(method, params, sessionId);
            },
            // Checked in the browser, not by the page's scripts: where a click lands and where keys go.
            landing: (x, y) => tab.cdp.landingOrigin(x, y),
            frameSite: (f) => (f === wc.mainFrame ? originOf(wc.getURL()) : input.frameOrigin(f)),
            focusedFrame: () => wc.focusedFrame || wc.mainFrame,
            allowed: allowedOrigins,
            mainFrame: wc.mainFrame,
            windowHidden: () => this.windowHidden(),
            cursor: tab.cursor
              ? {
                  moveTo: (x, y, opts) => tab.cursor.moveTo(x, y, opts),
                  pulse: (x, y) => tab.cursor.pulse(x, y),
                  hide: (opts) => tab.cursor.hide(opts),
                }
              : null,
          };
          if (press) this.presses.start(tab.cdp, press);
          const acting = input.perform({ ctx, action, frame, selector: target && target.selector });
          done = await this.raceDialog(tab, withTimeout(acting, ACT_TIMEOUT_MS, "Acting on the page"));
          // The page waits on the box, so the rest of this action must never land after it is answered.
          // Keep tab.dispatching true through settle() so delayed CDP input-event echoes from heavy
          // pages (e.g. modals/re-renders taking >100ms) are not mistaken for user input.
          if (done.dialog) {
            stop.reason = STOPPED_FOR_DIALOG;
            if (!sent.did) throw this.dialogError(done.dialog, allowedOrigins);
          } else {
            await this.settle(wc);
            if (press && tab.scope.opened.length) this.presses.opened(press, tab.scope.opened.map(({ url }) => url));
            if (press) await this.raceDialog(tab, this.presses.settled(press));
            if (tab.cursor && tab.state.control === "shared") {
              tab.cursor.setStatus(cursorLabels(this.deps.locale).thinking, { thinking: true, eyes: "think" }).catch(() => {});
            }
          }
        } catch (err) {
          // Whatever is still running must not reach the page once the caller has its answer.
          if (!stop.reason) stop.reason = STOPPED_WAITING;
          if (!sent.did) {
            if (err instanceof BridgeError) {
              if (err.code === "window_hidden") this.missedWhileHidden = true;
              throw err;
            }
            throw new BridgeError("internal", `Could not act on the page: ${err.message}`);
          }
          console.warn(`[browser-pane] After GAIA's ${action.kind} was sent: ${err.message}`);
          trouble = err;
        } finally {
          tab.dispatching = false;
          if (!done || done.dialog) tab.agentEchoUntil = Date.now() + AGENT_ECHO_MS;
        }
        const reply = this.actedReply(tab, wc, trouble);
        const pressed = this.presses.lines(sessionId, reply.url);
        if (pressed.length) reply.pressed = pressed;
        if (press && !this.presses.failed(press) && (this.presses.waiting(press) || press.unchanged)) {
          (reply.after ||= []).push(`${this.presses.line([press])} Read the page again before deciding that it failed; don't press it again.`);
        }
        if (!sent.whole) reply.did = sent.did;
        // Input was sent, but Chromium did not acknowledge it. A failed
        // settle after perform resolved is different: the action finished.
        else if (trouble && !done) reply.uncertain = true;
        return reply;
      },
      { acting: true }
    );
  }

  /**
   * The answer to a step the page already got. Nothing here throws: a failure
   * would make the model do the step again. `after` says what happened next,
   * in GAIA's words, naming a site the user hasn't approved but nothing on it.
   *
   * @param {any} tab
   * @param {Electron.WebContents} wc
   * @param {Error | null} trouble
   */
  actedReply(tab, wc, trouble) {
    const { allowed, opened, blocked, refused, endedFrozen } = tab.scope;
    tab.scope.blocked = null;
    tab.scope.refused = null;
    const site = (url) => originOf(url) || "a page that is not a web address";
    const after = [];
    if (endedFrozen) after.push(ENDED_FROZEN);
    let stranger = null;
    for (const { id, url } of opened) {
      const popup = this.tabs.get(id);
      const popupWc = popup && popup.view && popup.view.webContents;
      const shown = popupWc && !popupWc.isDestroyed() ? popupWc.getURL() : "";
      const now = originOf(shown) ? shown : url;
      stranger = [now, url].find((u) => !inScope(u, allowed));
      after.push(
        stranger
          ? `It opened a new tab (${id}) on ${site(stranger)}, which the user hasn't approved, so nothing on it was read. GAIA is still on the tab it was using. To read the new one, call browser_tabs with switch_to="${id}", then browser_snapshot, which asks the user first. Don't open the site's address instead: that is a different page.`
          : `It opened a new tab (${id}) on ${site(now)}. GAIA is still on the tab it was using; switch to the new one to read it.`
      );
    }
    if (blocked) after.push(`The page then tried to go to ${site(blocked)}, which the user hasn't approved, so GAIA stopped it there.`);
    if (refused) after.push(`The page then tried to go to an address the browser pane doesn't open, so it stayed where it was. ${refused.message}`);
    const gone = wc.isDestroyed() || !this.tabs.has(tab.state.id);
    const crashed = !gone && wc.isCrashed();
    const url = gone ? tab.state.url || "" : wc.getURL();
    const readable = inScope(url, allowed);
    if (gone) after.push("The tab closed.");
    else if (crashed) after.push("The page stopped working; it needs a reload.");
    else if (!readable) after.push(`The page is now on ${site(url)}, which the user hasn't approved, so nothing on it was read. To read it, call browser_snapshot, which asks the user first.`);
    else if (trouble && trouble.code === "timeout") after.push("The page was still busy when GAIA stopped waiting for it.");
    else if (trouble instanceof BridgeError && !["blocked_navigation", "dialog_open"].includes(trouble.code)) after.push(trouble.message);
    else if (trouble) after.push("GAIA could not check the page afterwards.");
    const reply = { tabId: tab.state.id, url: readable ? url : originOf(url) || "", title: readable && !gone ? wc.getTitle() : "" };
    if (after.length) reply.after = after;
    if (blocked) reply.blockedUrl = blocked;
    if (stranger) reply.openedUnapproved = true;
    const { dialog } = tab.state;
    if (dialog) reply.dialog = this.scopedDialog(dialog, allowed);
    return reply;
  }

  scopedDialog(dialog, allowed) {
    return inScope(dialog.url, allowed) ? dialog : { ...dialog, message: "", defaultText: "", url: originOf(dialog.url) || "" };
  }

  /**
   * Run the model's JavaScript expression in the page's main world and
   * return its value as JSON. Only on a page on this computer, and only in a
   * tab the agent may act in; anything else is refused, never asked about.
   *
   * @param {string} sessionId
   * @param {TabId | null} id
   * @param {string} expression
   * @param {string[]} allowedOrigins
   */
  async agentScript(sessionId, id, expression, allowedOrigins) {
    const tab = this.agentTab(sessionId, id);
    this.requireAgentInput(tab);
    const wc = tab.view && tab.view.webContents;
    const url = (wc && wc.getURL()) || tab.state.url;
    if (!wc || url === null) {
      throw new BridgeError("no_page", "The browser pane shows a new tab page with no web page in it. Open one with browser_open(url).");
    }
    if (!isLoopbackUrl(url)) {
      throw new BridgeError(
        "unsupported",
        `browser_eval runs only on the user's own app on this computer (localhost), and this page is on ${originOf(url) || url}. Read it with browser_snapshot instead.`
      );
    }
    this.requirePage(tab, allowedOrigins);
    this.requireNoDialog(tab, allowedOrigins);
    return this.withAgent(
      tab,
      allowedOrigins,
      async () => {
        const answer = (result) => {
          const { title: _title, ...reply } = this.actedReply(tab, wc, null);
          return { ...reply, ...result };
        };
        tab.agentGestureAt = Date.now();
        let ran;
        try {
          ran = await this.raceDialog(tab, withTimeout(wc.mainFrame.executeJavaScript(scriptSource(expression), false), SCRIPT_TIMEOUT_MS, "The script"));
        } catch (err) {
          return answer({ ok: false, error: err.code === "timeout" ? `${err.message} It had started, so part of it may have run.` : err.message });
        }
        if (ran.dialog) return answer({ ok: false, error: STOPPED_FOR_DIALOG });
        // The page runs the wrapper too, so its shape and size are checked here, not trusted.
        const value = ran.value && typeof ran.value === "object" ? ran.value : { text: String(ran.value) };
        if (value.error !== undefined) return answer({ ok: false, error: String(value.error).slice(0, MAX_SCRIPT_RESULT) });
        const text = typeof value.text === "string" ? value.text : String(value.text);
        return answer({ ok: true, json: text.slice(0, MAX_SCRIPT_RESULT), truncated: value.truncated === true || text.length > MAX_SCRIPT_RESULT });
      },
      { acting: true }
    );
  }

  // ── Page boxes (alert, confirm, prompt, "leave this page?") ───────────
  //
  // One box at most per tab, held in tab.state.dialog until someone answers
  // it. The user answers in the pane; the agent answers with browser_dialog.
  // A box the agent's own action opened is dismissed when its turn ends, so
  // the page is never left waiting on nobody.

  requireNoDialog(tab, allowedOrigins) {
    if (tab.state.dialog) throw this.dialogError(tab.state.dialog, allowedOrigins);
  }

  dialogError(raw, allowedOrigins) {
    const dialog = this.scopedDialog(raw, allowedOrigins);
    return new BridgeError("dialog_open", `Nothing was done: the page is showing a ${dialog.type} box ("${dialog.message}"). Answer it first.`, { dialog });
  }

  /** Waits on `work`, or on a box opening in `tab`, whichever comes first. */
  async raceDialog(tab, work) {
    let opened;
    const shown = new Promise((resolve) => {
      opened = resolve;
    });
    tab.dialogWaiters.add(opened);
    try {
      const first = await Promise.race([work.then((value) => ({ value, dialog: null })), shown.then((dialog) => ({ value: undefined, dialog }))]);
      // The page is waiting on the box, so `work` finishes only once it is answered.
      if (first.dialog) work.catch(() => {});
      return first;
    } finally {
      tab.dialogWaiters.delete(opened);
    }
  }

  /**
   * @param {any} tab
   * @param {Omit<import("./contract").PageDialog, "openedBy">} dialog
   * @param {((accept: boolean, text: string) => void) | { leave: (() => Promise<unknown>) | null }} answer
   */
  openDialog(tab, dialog, answer) {
    const openedBy = tab.busy > 0 ? "agent" : "page";
    tab.state.dialog = { ...dialog, openedBy };
    tab.dialogAnswer = answer;
    for (const notify of tab.dialogWaiters) notify(tab.state.dialog);
    this.publish();
  }

  /** Forget the box: Chromium closed it (the page navigated or closed). */
  dropDialog(tab) {
    if (!tab.state.dialog) return;
    tab.state.dialog = null;
    tab.dialogAnswer = null;
    this.publish();
  }

  /**
   * Answer the tab's box. For "leave this page?", accepting repeats the
   * navigation that was stopped, when the pane started it.
   *
   * @returns {{ dialog: import("./contract").PageDialog, leaving: Promise<unknown> | null }}
   */
  answerDialog(tab, accept, text) {
    const dialog = tab.state.dialog;
    if (!dialog) {
      throw new BridgeError("not_actionable", "There is no box open on the page in the browser pane. Call browser_snapshot() to see the page.");
    }
    const answer = tab.dialogAnswer;
    this.dropDialog(tab);
    if (dialog.type !== "beforeunload") {
      answer(accept, dialog.type === "prompt" && accept ? (text === null ? dialog.defaultText : text) : "");
      return { dialog, leaving: null };
    }
    if (!accept) return { dialog, leaving: null };
    tab.leaveOnceUntil = Date.now() + LEAVE_ONCE_MS;
    return { dialog, leaving: answer.leave ? answer.leave() : null };
  }

  /** The user's answer from the pane: any of the shown chat's tabs, any box. */
  userAnswerDialog(id, accept, text) {
    const { leaving } = this.answerDialog(this.userTab(id), accept, text);
    if (leaving) leaving.catch((err) => console.warn(`[browser-pane] Leaving the page did not finish: ${err.message}`));
  }

  /** Python's site gate reads the box before an answer, to decide whether to ask the user. */
  agentDialog(sessionId, id) {
    const tab = this.agentTab(sessionId, id);
    return { tabId: tab.state.id, dialog: tab.state.dialog };
  }

  /**
   * The agent answers the box. Dismissing is always allowed; accepting a
   * confirm, prompt or "leave this page?" needs the page's site approved.
   *
   * @param {string} sessionId
   * @param {TabId | null} id
   * @param {boolean} accept
   * @param {string | null} text
   * @param {string[]} allowedOrigins
   */
  async agentAnswerDialog(sessionId, id, accept, text, allowedOrigins) {
    const tab = this.agentTab(sessionId, id);
    this.requireAgentInput(tab);
    const pending = tab.state.dialog;
    if (pending && accept && pending.type !== "alert" && !inScope(pending.url, allowedOrigins)) {
      const origin = originOf(pending.url) || pending.url;
      throw new BridgeError("off_scope", `The box is from ${origin}, which this call was not approved to answer.`, { origin });
    }
    return this.withAgent(
      tab,
      allowedOrigins,
      async () => {
        tab.agentGestureAt = Date.now();
        const { dialog, leaving } = this.answerDialog(tab, accept, text);
        const wc = tab.view.webContents;
        let trouble = null;
        try {
          const left = leaving && (await this.raceDialog(tab, withTimeout(leaving, LOAD_TIMEOUT_MS, "Leaving the page")));
          // A page often opens a second box right after the first.
          if (!left || !left.dialog) await this.settle(wc);
        } catch (err) {
          console.warn(`[browser-pane] After GAIA answered a box: ${err.message}`);
          trouble = err;
        }
        return { dialog: null, ...this.actedReply(tab, wc, trouble), answered: this.scopedDialog(dialog, allowedOrigins) };
      },
      { acting: true }
    );
  }

  /** Dismiss the boxes this chat's agent opened and left, in its tabs still shared with it. */
  releaseDialogs(sessionId) {
    let dismissed = 0;
    for (const tab of this.chatTabs(sessionId)) {
      if (tab.cursor) tab.cursor.hide().catch(() => {});
      const d = tab.state.dialog;
      if (!d || d.openedBy !== "agent" || tab.state.control !== "shared") continue;
      this.answerDialog(tab, false, null);
      dismissed += 1;
    }
    return { dismissed };
  }

  /** The chat's agent finished its turn: what it pressed no longer stops a press the user asks for next. */
  endTurn(sessionId) {
    this.presses.endTurn(sessionId);
    if (sessionId !== this.shown || this.gone.has(sessionId)) return { dismissed: 0 };
    return this.releaseDialogs(sessionId);
  }

  /** Called by Electron when a page's beforeunload asks to stay; it must decide now. */
  onPreventUnload(tab, event) {
    const leave = tab.leaving;
    tab.leaving = null;
    if (Date.now() < tab.leaveOnceUntil) {
      tab.leaveOnceUntil = 0;
      event.preventDefault();
      return;
    }
    // getURL() already names the page it would go to.
    const url = tab.view.webContents.mainFrame.url;
    tab.state.url = url;
    this.openDialog(tab, { type: "beforeunload", message: LEAVE_MESSAGE, defaultText: "", url }, { leave });
  }

  /**
   * Emulate a screen size and color scheme for the agent. The user's own
   * Responsive choice wins: then nothing changes and applied is false.
   *
   * @param {string} sessionId
   * @param {TabId | null} id
   * @param {import("./contract").ViewportChoice} choice
   */
  async agentViewport(sessionId, id, choice) {
    const tab = this.agentTab(sessionId, id);
    this.requireAgentInput(tab);
    if (!tab.view) throw new BridgeError("no_page", "This tab has no page yet. Open one with browser_open(url) first.");
    const current = tab.state.viewport;
    if (current && current.source === "user") return { tabId: tab.state.id, applied: false, viewport: current };
    tab.state.viewport = choice.size || choice.colorScheme ? { ...choice, source: "agent" } : null;
    this.deps.onShowRequest(sessionId);
    this.publish();
    await this.applyViewport(tab);
    return { tabId: tab.state.id, applied: true, viewport: tab.state.viewport };
  }

  async applyViewport(tab) {
    if (!tab.cdp) return;
    const v = tab.state.viewport;
    if (v && v.size) {
      const { width, height, mobile } = v.size;
      await tab.cdp.send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 0, mobile });
    } else {
      await tab.cdp.send("Emulation.clearDeviceMetricsOverride");
    }
    await tab.cdp.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: (v && v.colorScheme) || "" }] });
  }

  /** A click or keystroke, the user's or the agent's: the page may open one popup soon after. */
  noteGesture(tab) {
    tab.gestureAt = Date.now();
    tab.popups = 1;
  }

  /** Remember a CDP input event GAIA just dispatched so its Chromium echo is never mistaken for user input. */
  recordAgentEcho(tab, entry) {
    if (!tab.pendingAgentEchoes) tab.pendingAgentEchoes = [];
    tab.pendingAgentEchoes.push({ ...entry, expiresAt: Date.now() + 3000 });
  }

  /** Consume a matching pending agent input echo; returns true if the event came from GAIA itself. */
  consumeAgentEcho(tab, event) {
    const list = tab.pendingAgentEchoes;
    if (!list || list.length === 0) return false;
    const now = Date.now();
    for (let i = list.length - 1; i >= 0; i -= 1) {
      if (list[i].expiresAt < now) list.splice(i, 1);
    }
    const idx = list.findIndex((e) => {
      if (event.type === "mouseDown") {
        if (e.type !== "mouseDown") return false;
        if (typeof event.x === "number" && typeof event.y === "number" && typeof e.x === "number" && typeof e.y === "number") {
          return Math.abs(event.x - e.x) <= 4 && Math.abs(event.y - e.y) <= 4;
        }
        return true;
      }
      if (event.type === "keyDown" || event.type === "rawKeyDown") {
        return e.type === "keyDown" || e.type === "rawKeyDown";
      }
      return false;
    });
    if (idx < 0) return false;
    list.splice(idx, 1);
    return true;
  }

  /** True for bare modifier keys or OS/window shortcuts (Cmd+Tab, Cmd+Shift+4, etc.) that do not mean taking over the page. */
  isPassiveKeyEvent(tab, event) {
    if (event.type !== "rawKeyDown" && event.type !== "keyDown") return false;
    if (Array.isArray(event.modifiers) && event.modifiers.some((m) => PASSIVE_MODIFIERS.has(String(m).toLowerCase()))) {
      return true;
    }
    if (tab.lastBeforeKey && Date.now() - tab.lastBeforeKey.at < 150) {
      if (MODIFIER_KEYS.has(tab.lastBeforeKey.key)) return true;
      if (tab.lastBeforeKey.meta || tab.lastBeforeKey.control) return true;
    }
    return false;
  }

  /** Record user input for brief yielding and evaluate reporting, hiding the agent cursor while active. */
  noteUserInput(tab) {
    tab.userInputAt = Date.now();
    tab.userTouchedSinceEval = true;
    if (tab.state.agentActing && tab.cursor) {
      tab.cursor.hide({ immediate: true }).catch(() => {});
    }
  }

  flushSignedInSitesChanged() {
    clearTimeout(this._cookieDebounceTimer);
    this._cookieDebounceTimer = null;
    this.notifySignedInSitesChanged();
  }

  forEachLiveHttpTab(fn) {
    for (const tab of this.tabs.values()) {
      if (!tab.view) continue;
      const wc = tab.view.webContents;
      if (typeof wc.isDestroyed === "function" && wc.isDestroyed()) continue;
      const currentUrl = wc.getURL() || tab.state.url;
      if (!currentUrl) continue;
      let parsed;
      try {
        parsed = new URL(currentUrl);
      } catch {
        continue;
      }
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") continue;
      fn(tab, wc, parsed, normalizeCookieDomain(parsed.hostname));
    }
  }

  notifySignedInSitesChanged() {
    if (this.disposed || this.window.isDestroyed()) return;
    if (typeof this.deps.onSignedInSitesChanged === "function") {
      this.deps.onSignedInSitesChanged();
    }
  }

  dispose() {
    this.stopPicking();
    this.disposed = true;
    this.window.removeListener("show", this._onWindowOpened);
    this.window.removeListener("restore", this._onWindowOpened);
    clearTimeout(this._cookieDebounceTimer);
    this._cookieDebounceTimer = null;
    const cookiesApi = this.deps.session && this.deps.session.cookies;
    if (cookiesApi && typeof this._onCookieChanged === "function") {
      if (typeof cookiesApi.off === "function") cookiesApi.off("changed", this._onCookieChanged);
      else if (typeof cookiesApi.removeListener === "function") cookiesApi.removeListener("changed", this._onCookieChanged);
    }
    for (const tab of this.tabs.values()) {
      if (tab.cursor) {
        tab.cursor.dispose().catch(() => {});
        tab.cursor = null;
      }
      this.destroyView(tab.view);
    }
    this.tabs.clear();
  }

  // ── Internals ─────────────────────────────────────────────────────────

  /**
   * @param {TabOwner} chat
   * @returns {TabId}
   */
  addTab(chat) {
    const id = /** @type {TabId} */ (`tab-${this.nextId++}`);
    this.tabs.set(id, {
      chat,
      view: null,
      authNavInFlight: false,
      /** Set while the page is discarded: its history, to load again when its chat shows. */
      saved: null,
      state: {
        id,
        url: null,
        title: "New tab",
        loading: false,
        canGoBack: false,
        canGoForward: false,
        devToolsOpen: false,
        notice: null,
        openedBy: null,
        agentBusy: false,
        agentActing: false,
        control: "shared",
        pauseReason: null,
        loginReason: null,
        viewport: null,
        dialog: null,
      },
      cdp: null,
      cursor: null,
      busy: 0,
      busyTimer: null,
      actTimer: null,
      scope: null,
      userInputAt: 0,
      userTouchedSinceEval: false,
      userGestureAt: 0,
      agentGestureAt: 0,
      gestureAt: 0,
      popups: 0,
      dispatching: false,
      agentEchoUntil: 0,
      dialogAnswer: null,
      dialogWaiters: new Set(),
      leaving: null,
      leaveOnceUntil: 0,
      // The page last ended because it froze, until a read works again.
      endedUrl: null,
    });
    return id;
  }

  /** @param {TabOwner} chat The chat's tabs, in the order they opened. */
  chatTabs(chat) {
    return [...this.tabs.values()].filter((t) => t.chat === chat);
  }

  /** The tab the user sees, or null while the shown chat has none. */
  shownTab() {
    const id = this.activeTabId;
    return id === null ? null : this.requireTab(id);
  }

  /** @param {TabId} id */
  requireTab(id) {
    const tab = this.tabs.get(id);
    if (!tab) throw new Error(`No browser pane tab "${id}"; it may have been closed.`);
    return tab;
  }

  /** A tab the user acts on from the pane: only the shown chat's tabs are on screen. */
  userTab(id) {
    const tab = this.requireTab(id);
    if (tab.chat !== this.shown) throw new Error(`Browser pane tab "${id}" belongs to another chat than the one showing.`);
    return tab;
  }

  /** Close a tab's page and forget the tab. The caller picks the chat's next active tab. */
  dropTab(tab) {
    if (this.picker && this.picker.tabId === tab.state.id) this.stopPicking();
    if (tab.cursor) {
      tab.cursor.dispose().catch(() => {});
      tab.cursor = null;
    }
    this.destroyView(tab.view);
    this.tabs.delete(tab.state.id);
  }

  /**
   * Past LIVE_VIEW_CAP live pages, close whole chats' pages, least recently
   * shown first. Never the shown chat's, `keep`'s, or a chat whose page is
   * busy with the agent or waiting on a box.
   *
   * @param {TabOwner} keep
   */
  trimViews(keep) {
    let live = [...this.tabs.values()].filter((t) => t.view).length;
    if (live <= LIVE_VIEW_CAP) return;
    const owners = new Set([...this.tabs.values()].map((t) => t.chat));
    const oldestFirst = [...owners].filter((c) => !this.recency.includes(c)).concat([...this.recency].reverse());
    for (const chat of oldestFirst) {
      if (live <= LIVE_VIEW_CAP) break;
      if (chat === this.shown || chat === keep) continue;
      const pages = this.chatTabs(chat).filter((t) => t.view);
      if (pages.length === 0 || pages.some((t) => t.busy > 0 || t.state.dialog)) continue;
      for (const tab of pages) this.discard(tab);
      live -= pages.length;
    }
  }

  /**
   * Close a hidden tab's page but keep its history, which carries each
   * entry's last saved scroll position and form values, to load it again.
   */
  discard(tab) {
    const nav = tab.view.webContents.navigationHistory;
    const entries = nav.getAllEntries();
    // A page that never finished its first load has no entry yet; its address is all there is.
    tab.saved = entries.length > 0 ? { entries, index: nav.getActiveIndex() } : { entries: [{ url: tab.state.url, title: "" }], index: 0 };
    if (tab.cursor) {
      tab.cursor.dispose().catch(() => {});
      tab.cursor = null;
    }
    this.destroyView(tab.view);
    tab.view = null;
    tab.cdp = null;
    tab.authNavInFlight = false;
    tab.state.loading = false;
    tab.state.devToolsOpen = false;
  }

  /** Load a discarded tab's page again where it was. */
  restoreView(tab) {
    const { saved } = tab;
    tab.saved = null;
    const wc = this.ensureView(tab, tab.state.url).webContents;
    // did-fail-load puts a failure on the tab; this only keeps the rejection handled.
    wc.navigationHistory.restore(saved).catch((err) => console.warn(`[browser-pane] Reloading ${tab.state.url} did not finish: ${err.message}`));
    if (tab.state.viewport) {
      this.applyViewport(tab).catch((err) => console.error(`[browser-pane] Could not apply the tab's screen size again: ${err.message}`));
    }
  }

  isShown() {
    return this.visible && !this.occluded && this.bounds !== null;
  }

  syncViews() {
    if (this.disposed) return;
    const shown = this.isShown();
    for (const [id, tab] of this.tabs) {
      if (!tab.view) continue;
      if (this.bounds) tab.view.setBounds(this.bounds);
      tab.view.setVisible(shown && id === this.activeTabId);
    }
  }

  publish() {
    if (this.disposed || this.window.isDestroyed()) return;
    this.deps.publish(this.state());
  }

  ensureView(tab, initialUrl = null) {
    if (tab.view) return tab.view;
    const view = new WebContentsView({
      webPreferences: {
        partition: PANE_PARTITION,
        sandbox: true,
        contextIsolation: true,
        nodeIntegration: false,
      },
    });
    view.setVisible(false);
    if (!this.bounds) view.setBounds(HIDDEN_BOUNDS);
    tab.view = view;
    const suspendedForAuth = Boolean(initialUrl && isAuthHostUrl(initialUrl));
    tab.cdp = (this.deps.createCdp || ((wc, opts) => new TabCdp(wc, console, opts)))(view.webContents, { suspendedForAuth });
    this.presses.watch(tab.cdp);
    tab.cursor = (this.deps.createCursor || ((cdp) => new AgentCursor(cdp)))(tab.cdp);
    this.watch(tab);
    // Each navigation can swap the page's renderer, and the new one starts asleep.
    const stayAwake = () => {
      if (tab.awake && tab.view === view) this.setAwake(tab, true);
    };
    view.webContents.on("did-navigate", stayAwake);
    stayAwake();
    this.window.contentView.addChildView(view);
    this.trimViews(tab.chat);
    this.syncViews();
    return view;
  }

  destroyView(view) {
    if (!view) return;
    if (!this.window.isDestroyed()) this.window.contentView.removeChildView(view);
    // Undefined once the page has closed itself.
    const wc = view.webContents;
    if (wc && !wc.isDestroyed()) wc.close();
  }

  readNavigation(tab) {
    const wc = tab.view.webContents;
    tab.state.canGoBack = wc.navigationHistory.canGoBack();
    tab.state.canGoForward = wc.navigationHistory.canGoForward();
  }

  watch(tab) {
    const wc = tab.view.webContents;
    const s = tab.state;
    // A discarded or closed page can still send late events; only the tab's current page counts.
    const live = () => !this.disposed && this.tabs.has(s.id) && tab.view !== null && tab.view.webContents === wc;
    const update = (fn) => (...args) => {
      if (!live()) return;
      fn(...args);
      this.publish();
    };

    attachTabPolicy(wc, {
      blockedPorts: this.deps.blockedPorts,
      openTab: (url) => {
        // GAIA stays on its tab; only a click of the person's own brings a popup forward.
        const behind = tab.agentGestureAt >= tab.userGestureAt && Date.now() - tab.agentGestureAt <= POPUP_GESTURE_MS;
        const id = this.openTabIn(tab.chat, url, { behind });
        if (tab.scope && behind) tab.scope.opened.push({ id, url });
      },
      allowPopup: () => {
        if (tab.popups < 1 || Date.now() - tab.gestureAt > POPUP_GESTURE_MS) return false;
        tab.popups -= 1;
        return true;
      },
      allowAuthPopup: () => !tab.scope && Date.now() - tab.userGestureAt <= POPUP_GESTURE_MS,
      authPopupOptions: {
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
      onBlocked: update((url, message, source) => {
        s.notice = { kind: "blocked", url, message };
        // A refused pop-up must not invite a retry of a click that already ran.
        if (source === "navigation" && tab.scope?.acting) tab.scope.refused = new BridgeError("blocked_url", message, { url });
      }),
      // While an agent op runs, the page may not wander to a site the user didn't approve.
      stopsAgent: (url) => {
        if (!tab.scope || inScope(url, tab.scope.allowed)) return false;
        tab.scope.blocked = url;
        return true;
      },
    });

    wc.on("did-create-window", (childWin) => {
      const childWc = childWin && childWin.webContents;
      if (!childWc) return;
      if (typeof childWc.setWindowOpenHandler === "function") {
        childWc.setWindowOpenHandler(() => ({ action: "deny" }));
      }
      const guardChild = (event, url) => {
        const target = url || (event && event.url) || "";
        const verdict = classifyNavigation(target, { blockedPorts: this.deps.blockedPorts() });
        if (!verdict.allowed) event.preventDefault();
      };
      childWc.on("will-navigate", (event, url) => guardChild(event, url));
      childWc.on("will-redirect", (event, url) => guardChild(event, url));
    });

    wc.removeAllListeners(RUN_DIALOG);
    wc.on(RUN_DIALOG, (info, callback) => {
      if (!live()) return callback(false, "");
      // Chromium shows one box per page at a time; a second can only come from a frame racing the first.
      if (s.dialog) return callback(false, "");
      const url = (info.frame && info.frame.url) || wc.getURL();
      this.openDialog(tab, { type: info.dialogType, message: String(info.messageText || ""), defaultText: String(info.defaultPromptText || ""), url }, callback);
    });
    wc.on(CANCEL_DIALOGS, () => {
      if (s.dialog && s.dialog.type !== "beforeunload") this.dropDialog(tab);
    });
    wc.on("will-prevent-unload", (event) => {
      if (live()) this.onPreventUnload(tab, event);
    });
    // Unhandled, Electron picks the first device it finds; the pane offers none.
    wc.on("select-bluetooth-device", (event, _devices, callback) => {
      event.preventDefault();
      callback("");
    });
    wc.on("did-start-loading", update(() => { s.loading = true; }));
    wc.on("did-stop-loading", update(() => {
      s.loading = false;
      tab.authNavInFlight = false;
      const cur = typeof wc.getURL === "function" ? wc.getURL() : "";
      if (cur) this.reconcileAuthCdp(tab, cur);
      this.readNavigation(tab);
    }));
    const isMainFrameNav = (event, arg4) => {
      if (event && typeof event.isMainFrame === "boolean") return event.isMainFrame;
      if (typeof arg4 === "boolean") return arg4;
      return true;
    };
    const suspendIfAuth = (event, url, _isInPlace, isMainFrame) => {
      if (event && event.defaultPrevented) return;
      if (!isMainFrameNav(event, isMainFrame)) return;
      const targetUrl = url || (event && event.url) || "";
      if (!live() || !isAuthHostUrl(targetUrl)) return;
      this.suspendAuthCdp(tab, { inFlight: true });
    };
    wc.on("will-navigate", suspendIfAuth);
    wc.on("will-redirect", suspendIfAuth);

    wc.on("did-start-navigation", update((details) => {
      if (!details.isMainFrame || details.isSameDocument) return;
      // Started, so beforeunload already let it go: nothing left to repeat, and no box to keep.
      tab.leaving = null;
      if (s.dialog && s.dialog.type === "beforeunload") this.dropDialog(tab);
      if (this.picker && this.picker.tabId === s.id) this.stopPicking();
      s.notice = null;
      if (isAuthHostUrl(details.url || "")) this.suspendAuthCdp(tab, { inFlight: true });
      tab.cdp.onNavigationStarted();
      if (tab.cursor) tab.cursor.onNavigationStarted();
    }));
    // Counts frames appearing or moving, so a picture can tell the frame tree changed while it was taken.
    tab.frameGen = 0;
    wc.on("frame-created", () => {
      tab.frameGen += 1;
    });
    wc.on("did-frame-navigate", () => {
      tab.frameGen += 1;
    });
    wc.on("did-navigate", update((_event, url) => {
      tab.leaveCheck = null;
      tab.authNavInFlight = false;
      s.url = url;
      this.reconcileAuthCdp(tab, url);
      if (isGoogleSigninRejectedUrl(url)) {
        s.notice = { kind: "auth-blocked", url };
      }
      this.readNavigation(tab);
      this.remember(tab.chat, url, wc.getTitle());
    }));
    wc.on("did-navigate-in-page", update((_event, url, isMainFrame) => {
      if (!isMainFrame) return;
      s.url = url;
      this.reconcileAuthCdp(tab, url);
      if (isGoogleSigninRejectedUrl(url)) {
        s.notice = { kind: "auth-blocked", url };
      } else if (s.notice && s.notice.kind === "auth-blocked") {
        s.notice = null;
      }
      this.readNavigation(tab);
    }));
    wc.on("page-title-updated", update((_event, title) => {
      s.title = title;
      if (s.url) this.remember(tab.chat, s.url, title);
    }));
    wc.on("did-fail-load", update((_event, code, description, url, isMainFrame) => {
      if (!isMainFrame) return;
      tab.authNavInFlight = false;
      if (code === ERR_ABORTED) return;
      s.notice = { kind: "load-failed", url, message: `${description} (${code})` };
    }));
    const { view } = tab;
    wc.on("destroyed", () => {
      // The page closed itself: a tab without a page can neither show nor open anything.
      if (this.disposed || this.window.isDestroyed()) return;
      if (this.tabs.get(s.id) === tab && tab.view === view) this.removeTab(tab);
    });
    wc.on("render-process-gone", update((_event, details) => {
      s.loading = false;
      tab.authNavInFlight = false;
      this.dropDialog(tab);
      s.notice = {
        kind: "load-failed",
        url: s.url || "",
        message: `The page stopped working (${details.reason}). Reload to try again.`,
      };
    }));
    // Chromium refuses file: links from web pages before will-navigate fires; its console line is the only sign.
    wc.on("console-message", (event) => {
      const refused = /^Not allowed to load local resource: (\S+)/.exec(event.message || "");
      if (!refused) return;
      update(() => {
        s.notice = { kind: "blocked", url: refused[1], message: classifyNavigation(refused[1], { blockedPorts: [] }).message };
      })();
    });
    wc.on("devtools-opened", update(() => { s.devToolsOpen = true; }));
    wc.on("devtools-closed", update(() => { s.devToolsOpen = false; }));
    wc.on("input-event", (_event, event) => {
      if (!USER_INPUT.has(event.type)) return;
      if (this.isPassiveKeyEvent(tab, event)) return;
      this.noteGesture(tab);
      if (this.consumeAgentEcho(tab, event) || tab.dispatching || Date.now() < tab.agentEchoUntil) {
        tab.agentGestureAt = Date.now();
        return;
      }
      if (event.type === "mouseDown" || event.type === "keyDown" || event.type === "rawKeyDown") {
        tab.userGestureAt = Date.now();
      }
      if (live()) {
        if (process.env.GAIA_BROWSER_DEBUG === "1") {
          console.error(
            `[browser-pane] noteUserInput: ${JSON.stringify(event)} beforeKey=${JSON.stringify(tab.lastBeforeKey || null)} acting=${tab.state.agentActing}`
          );
        }
        this.noteUserInput(tab);
      }
    });
    wc.on("before-input-event", (event, input) => {
      if (input && input.type === "keyDown") {
        tab.lastBeforeKey = {
          at: Date.now(),
          key: input.key,
          code: input.code,
          meta: !!input.meta,
          control: !!input.control,
          alt: !!input.alt,
          shift: !!input.shift,
        };
      }
      if (isToggleShortcut(input)) {
        event.preventDefault();
        this.deps.onToggleRequest();
      } else if (isPickShortcut(input)) {
        event.preventDefault();
        this.togglePicking().catch((err) => console.error(`[browser-pane] ${err.message}`));
      }
    });
  }

  /** Put a visited page at the top of its chat's new tab page list. */
  remember(chat, url, title) {
    if (!isWebUrl(url)) return;
    const rest = (this.recent.get(chat) ?? []).filter((p) => p.url !== url);
    this.recent.delete(chat);
    this.recent.set(chat, [{ url, title: title || url }, ...rest].slice(0, RECENT_LIMIT));
    for (const old of [...this.recent.keys()].slice(0, -RECENT_CHATS)) this.recent.delete(old);
    this.saveRecent();
  }

  /** Called by the policy when a page asked for a permission it was refused. */
  notePermissionDenied(webContents, permission, origin) {
    for (const tab of this.tabs.values()) {
      if (tab.view && tab.view.webContents === webContents) {
        tab.state.notice = { kind: "permission-denied", permission, origin };
        this.publish();
        return;
      }
    }
  }
}

module.exports = {
  ACT_LINGER_MS,
  LIVE_VIEW_CAP,
  BridgeError,
  CANCEL_DIALOGS,
  LEAVE_MESSAGE,
  RUN_DIALOG,
  DEVTOOLS_MODE,
  PANE_PARTITION,
  PaneHost,
  USER_PAUSE_MS,
  USER_YIELD_MAX_MS,
  groupSignedInSites,
  inScope,
  isLoopbackUrl,
  isPickShortcut,
  isToggleShortcut,
  toViewBounds,
};
