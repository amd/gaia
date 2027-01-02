// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The browser pane service: one pane session with its policy, one PaneHost per
 * app window, and the IPC channels the window's toolbar calls. preload.cjs
 * exposes the same channel names as window.gaiaBrowserPane.
 */

"use strict";

const fs = require("fs");
const path = require("path");
const { PaneHost, PANE_PARTITION } = require("./pane-host.cjs");
const { installSessionPolicy } = require("./navigation-policy.cjs");

/** @typedef {import("./contract").RecentPage} RecentPage */
/** @typedef {import("./contract").HistoryEntry} HistoryEntry */
/** @typedef {import("./contract").BrowserImportStatus} BrowserImportStatus */
/** @typedef {import("./contract").ChatKey} ChatKey */

const CHANNELS = Object.freeze({
  getState: "pane:get-state",
  state: "pane:state",
  command: "pane:command",
  setBounds: "pane:set-bounds",
  setView: "pane:set-view",
  claimDraft: "pane:claim-draft",
  forgetChat: "pane:forget-chat",
  setOccluded: "pane:set-occluded",
  openTab: "pane:open-tab",
  closeTab: "pane:close-tab",
  selectTab: "pane:select-tab",
  navigate: "pane:navigate",
  history: "pane:history",
  toggleDevTools: "pane:toggle-devtools",
  clearData: "pane:clear-data",
  listSignedInSites: "pane:list-signed-in-sites",
  signOutSite: "pane:sign-out-site",
  signedInSitesChanged: "pane:signed-in-sites-changed",
  previewChromeLogins: "pane:preview-chrome-logins",
  importChromeLogins: "pane:import-chrome-logins",
  getImportStatus: "pane:get-import-status",
  searchHistory: "pane:search-history",
  openExternal: "pane:open-external",
  setControl: "pane:set-control",
  setViewport: "pane:set-viewport",
  togglePicking: "pane:toggle-picking",
  picked: "pane:picked",
  stopDevServer: "pane:stop-dev-server",
  answerDialog: "pane:answer-dialog",
});

const HISTORY_ACTIONS = new Set(["back", "forward", "reload", "stop"]);
const HISTORY_STORE_LIMIT = 500;

// The new-chat screen's pages, under a key no chat id can be.
const DRAFT_KEY = "";

/** Each chat's recent pages, kept as a small JSON file so the new tab page survives a restart. */
function fileRecentStore(filePath) {
  return {
    /** @returns {Map<ChatKey, RecentPage[]>} */
    load() {
      let raw;
      try {
        raw = fs.readFileSync(filePath, "utf8");
      } catch (err) {
        if (err.code === "ENOENT") return new Map();
        console.error(`[browser-pane] Could not read recent pages from ${filePath}: ${err.message}`);
        return new Map();
      }
      try {
        const byChat = JSON.parse(raw);
        if (byChat === null || typeof byChat !== "object" || Array.isArray(byChat)) {
          throw new Error("expected recent pages keyed by chat (an older version kept one shared list)");
        }
        const pages = new Map();
        for (const [key, list] of Object.entries(byChat)) {
          if (!Array.isArray(list)) continue;
          const valid = list.filter((p) => p && typeof p.url === "string" && typeof p.title === "string");
          if (valid.length) pages.set(key === DRAFT_KEY ? null : key, valid);
        }
        return pages;
      } catch (err) {
        console.error(`[browser-pane] Ignoring unreadable recent pages in ${filePath}: ${err.message}`);
        return new Map();
      }
    },
    /** @param {Map<ChatKey, RecentPage[]>} pages */
    save(pages) {
      const byChat = Object.fromEntries([...pages].map(([chat, list]) => [chat ?? DRAFT_KEY, list]));
      const tmp = `${filePath}.tmp`;
      try {
        fs.writeFileSync(tmp, JSON.stringify(byChat));
        fs.renameSync(tmp, filePath);
      } catch (err) {
        console.error(`[browser-pane] Could not save recent pages to ${filePath}: ${err.message}`);
      }
    },
  };
}

/** Validate and normalize parsed browsing history entries. */
function validateHistoryEntries(parsed) {
  if (!Array.isArray(parsed)) {
    throw new Error("expected browsing history array");
  }
  const valid = [];
  for (const entry of parsed) {
    if (
      entry &&
      typeof entry === "object" &&
      typeof entry.url === "string" &&
      entry.url.length > 0 &&
      typeof entry.title === "string" &&
      typeof entry.visitCount === "number" &&
      Number.isFinite(entry.visitCount) &&
      entry.visitCount >= 0 &&
      typeof entry.lastVisitedAt === "number" &&
      Number.isFinite(entry.lastVisitedAt) &&
      entry.lastVisitedAt >= 0
    ) {
      valid.push({
        url: entry.url,
        title: entry.title,
        visitCount: entry.visitCount,
        lastVisitedAt: entry.lastVisitedAt,
      });
    }
  }
  return valid.slice(0, HISTORY_STORE_LIMIT);
}

/**
 * Imported browsing history entries, encrypted at rest with Electron's
 * safeStorage (OS keychain / DPAPI / libsecret) and owner-only file permissions.
 * Refuses to write plaintext history to disk when OS encryption is unavailable.
 */
function fileHistoryStore(filePath, safeStorage = null) {
  const canEncrypt = () =>
    Boolean(
      safeStorage &&
        typeof safeStorage.isEncryptionAvailable === "function" &&
        typeof safeStorage.encryptString === "function" &&
        typeof safeStorage.decryptString === "function" &&
        safeStorage.isEncryptionAvailable()
    );

  const writeEncrypted = (capped) => {
    const cipherBuf = safeStorage.encryptString(JSON.stringify(capped));
    const envelope = JSON.stringify({
      v: 1,
      enc: "safeStorage",
      data: Buffer.from(cipherBuf).toString("base64"),
    });
    const tmp = `${filePath}.tmp`;
    fs.writeFileSync(tmp, envelope, { mode: 0o600 });
    fs.chmodSync(tmp, 0o600);
    fs.renameSync(tmp, filePath);
  };

  return {
    /** @returns {HistoryEntry[]} */
    load() {
      let raw;
      try {
        raw = fs.readFileSync(filePath, "utf8");
      } catch (err) {
        if (err.code === "ENOENT") return [];
        console.error(`[browser-pane] Could not read browsing history from ${filePath}: ${err.message}`);
        return [];
      }
      try {
        const parsed = JSON.parse(raw);
        if (
          parsed &&
          typeof parsed === "object" &&
          !Array.isArray(parsed) &&
          parsed.v === 1 &&
          parsed.enc === "safeStorage" &&
          typeof parsed.data === "string"
        ) {
          if (!canEncrypt()) {
            console.error(
              `[browser-pane] Cannot decrypt browsing history in ${filePath}: OS encryption is unavailable`
            );
            return [];
          }
          const decrypted = safeStorage.decryptString(Buffer.from(parsed.data, "base64"));
          return validateHistoryEntries(JSON.parse(decrypted));
        }
        if (Array.isArray(parsed)) {
          // Legacy unencrypted file from before encryption: migrate on load when available.
          const valid = validateHistoryEntries(parsed);
          if (canEncrypt()) {
            try {
              if (valid.length === 0) fs.rmSync(filePath, { force: true });
              else writeEncrypted(valid);
            } catch (err) {
              console.error(`[browser-pane] Could not migrate browsing history to encrypted format: ${err.message}`);
            }
          }
          return valid;
        }
        throw new Error("expected encrypted browsing history envelope");
      } catch (err) {
        console.error(`[browser-pane] Ignoring unreadable browsing history in ${filePath}: ${err.message}`);
        return [];
      }
    },
    /** @param {HistoryEntry[]} entries */
    save(entries) {
      const capped = Array.isArray(entries) ? entries.slice(0, HISTORY_STORE_LIMIT) : [];
      if (capped.length === 0) {
        try {
          fs.rmSync(filePath, { force: true });
        } catch (err) {
          console.error(`[browser-pane] Could not clear browsing history file ${filePath}: ${err.message}`);
        }
        return;
      }
      if (!canEncrypt()) {
        console.error(
          `[browser-pane] Refusing to save unencrypted browsing history to ${filePath}: OS encryption is unavailable`
        );
        return;
      }
      try {
        writeEncrypted(capped);
      } catch (err) {
        console.error(`[browser-pane] Could not save encrypted browsing history to ${filePath}: ${err.message}`);
      }
    },
  };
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

/** @param {unknown} raw @returns {BrowserImportStatus} */
function normalizeImportStatus(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return defaultImportStatus();
  }
  return {
    lastImportedAt:
      typeof raw.lastImportedAt === "number" && Number.isFinite(raw.lastImportedAt) && raw.lastImportedAt >= 0
        ? raw.lastImportedAt
        : null,
    profileDir: typeof raw.profileDir === "string" && raw.profileDir.length > 0 ? raw.profileDir : null,
    profileName: typeof raw.profileName === "string" && raw.profileName.length > 0 ? raw.profileName : null,
    importedSiteCount:
      typeof raw.importedSiteCount === "number" && Number.isInteger(raw.importedSiteCount) && raw.importedSiteCount >= 0
        ? raw.importedSiteCount
        : 0,
    historyImportedCount:
      typeof raw.historyImportedCount === "number" && Number.isInteger(raw.historyImportedCount) && raw.historyImportedCount >= 0
        ? raw.historyImportedCount
        : 0,
  };
}

/** Last browser import summary, kept as an owner-only JSON file so Settings survives restarts. */
function fileImportStatusStore(filePath) {
  return {
    /** @returns {BrowserImportStatus} */
    load() {
      let raw;
      try {
        raw = fs.readFileSync(filePath, "utf8");
      } catch (err) {
        if (err.code === "ENOENT") return defaultImportStatus();
        console.error(`[browser-pane] Could not read import status from ${filePath}: ${err.message}`);
        return defaultImportStatus();
      }
      try {
        const parsed = JSON.parse(raw);
        if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
          throw new Error("expected import status object");
        }
        return normalizeImportStatus(parsed);
      } catch (err) {
        console.error(`[browser-pane] Ignoring unreadable import status in ${filePath}: ${err.message}`);
        return defaultImportStatus();
      }
    },
    /** @param {BrowserImportStatus} status */
    save(status) {
      const safe = normalizeImportStatus(status);
      const tmp = `${filePath}.tmp`;
      try {
        fs.writeFileSync(tmp, JSON.stringify(safe), { mode: 0o600 });
        fs.chmodSync(tmp, 0o600);
        fs.renameSync(tmp, filePath);
      } catch (err) {
        console.error(`[browser-pane] Could not save import status to ${filePath}: ${err.message}`);
      }
    },
  };
}

const isSessionId = (v) => typeof v === "string" && v !== "" && v.length <= 200;
const isDraftClaim = (v) => isSessionId(v) || (
  v !== null && typeof v === "object" && Number.isSafeInteger(v.ticket) && v.ticket > 0 &&
  (v.action === "hold" || v.action === "discard" ||
    (v.action === "claim" && (v.sessionId === null || isSessionId(v.sessionId))))
);

function requireString(value, what) {
  if (typeof value !== "string" || value === "") {
    throw new Error(`Browser pane: ${what} must be a non-empty string, got ${JSON.stringify(value)}`);
  }
  return value;
}

function optionalString(value, what) {
  return value === undefined || value === null ? undefined : requireString(value, what);
}

function parseRect(rect) {
  const ok =
    rect &&
    ["x", "y", "width", "height"].every((k) => typeof rect[k] === "number" && Number.isFinite(rect[k]));
  return ok ? { x: rect.x, y: rect.y, width: rect.width, height: rect.height } : null;
}

const VIEWPORT_LIMITS = { min: 200, max: 4000 };

/** The Responsive control's choice, or null; anything else is a bug in the renderer. */
function parseViewportChoice(choice) {
  if (choice === null) return null;
  const size = choice && choice.size;
  const scheme = choice && choice.colorScheme;
  const dim = (n) => Number.isInteger(n) && n >= VIEWPORT_LIMITS.min && n <= VIEWPORT_LIMITS.max;
  const sizeOk = size === null || (size && dim(size.width) && dim(size.height) && typeof size.mobile === "boolean");
  if (!choice || !sizeOk || (scheme !== null && scheme !== "light" && scheme !== "dark")) {
    throw new Error(`Browser pane: bad viewport ${JSON.stringify(choice)}`);
  }
  return { size: size && { width: size.width, height: size.height, mobile: size.mobile }, colorScheme: scheme };
}

/**
 * @param {{
 *   ipcMain: Electron.IpcMain,
 *   session: Electron.Session,
 *   shell: Electron.Shell,
 *   safeStorage?: Electron.SafeStorage,
 *   isPackaged?: boolean,
 *   userDataDir: string,
 *   savePathFor: (filename: string) => string,
 *   locale?: string,
 *   blockedPorts: () => number[],
 *   devServers: import("./dev-servers.cjs").DevServerSupervisor,
 * }} deps
 */
function createBrowserPaneService({
  ipcMain,
  session,
  shell,
  safeStorage = null,
  isPackaged = true,
  userDataDir,
  savePathFor,
  locale,
  blockedPorts,
  devServers,
}) {
  /** @type {PaneHost | null} */
  let host = null;
  /** The dev servers are app-wide, not the window's, so they join the state here. */
  const withServers = (state) => ({ ...state, devServers: devServers.list() });
  /** Deleted chats, for every window this run: a window made later must refuse them too. */
  const goneChats = new Set();
  const recentStore = fileRecentStore(path.join(userDataDir, "browser-pane-recent.json"));
  const historyStore = fileHistoryStore(path.join(userDataDir, "browser-pane-history.json"), safeStorage);
  const importStatusStore = fileImportStatusStore(path.join(userDataDir, "browser-pane-import-status.json"));

  installSessionPolicy(session, {
    blockedPorts,
    savePathFor,
    onPermissionDenied: (webContents, permission, origin) => {
      console.log(`[browser-pane] Denied ${permission} for ${origin || "a pane page"}`);
      if (host) host.notePermissionDenied(webContents, permission, origin);
    },
  });

  function requireHost(event) {
    if (!host) throw new Error("The browser pane is not ready: the GAIA window has not opened yet.");
    if (event.sender !== host.window.webContents) {
      throw new Error("Only the GAIA window can drive the browser pane.");
    }
    return host;
  }

  const handle = (channel, fn) => {
    ipcMain.handle(channel, (event, ...args) => fn(requireHost(event), ...args));
  };

  handle(CHANNELS.getState, (h) => withServers(h.state()));
  handle(CHANNELS.setOccluded, (h, occluded) => h.setOccluded(occluded === true));
  handle(CHANNELS.openTab, (h, url) => h.openTab(url === null ? null : requireString(url, "url")));
  handle(CHANNELS.closeTab, (h, id) => h.closeTab(requireString(id, "tab id")));
  handle(CHANNELS.selectTab, (h, id) => h.selectTab(requireString(id, "tab id")));
  handle(CHANNELS.navigate, (h, id, url) => h.navigate(requireString(id, "tab id"), requireString(url, "url")));
  handle(CHANNELS.history, (h, id, action) => {
    if (!HISTORY_ACTIONS.has(action)) {
      throw new Error(`Browser pane: unknown history action ${JSON.stringify(action)}`);
    }
    h.history(requireString(id, "tab id"), action);
  });
  handle(CHANNELS.toggleDevTools, (h, id) => h.toggleDevTools(requireString(id, "tab id")));
  handle(CHANNELS.clearData, (h) => h.clearBrowsingData());
  handle(CHANNELS.listSignedInSites, (h) => h.listSignedInSites());
  handle(CHANNELS.signOutSite, (h, site) => h.signOutSite(requireString(site, "site")));
  handle(CHANNELS.previewChromeLogins, (h, profileDir) =>
    h.previewChromeLogins(optionalString(profileDir, "profileDir"))
  );
  handle(CHANNELS.importChromeLogins, (h, sites, profileDir, options) => {
    const parsedOptions =
      options && typeof options === "object" && !Array.isArray(options)
        ? { includeHistory: Boolean(options.includeHistory) }
        : undefined;
    const allowEmptySites = Boolean(parsedOptions && parsedOptions.includeHistory === true);
    if (
      !Array.isArray(sites) ||
      (!allowEmptySites && sites.length === 0) ||
      !sites.every((s) => typeof s === "string" && s.length > 0)
    ) {
      throw new Error(
        allowEmptySites
          ? "Browser pane: sites must be an array of non-empty strings."
          : "Browser pane: sites must be a non-empty array of strings."
      );
    }
    if (sites.length > 0 && !isPackaged) {
      throw new Error(
        "Browser pane: importing logins requires a packaged GAIA app so cookies are stored encrypted."
      );
    }
    return h.importChromeLogins(sites, optionalString(profileDir, "profileDir"), parsedOptions);
  });
  handle(CHANNELS.getImportStatus, (h) => h.getImportStatus());
  handle(CHANNELS.searchHistory, (h, query, limit) => {
    let parsedQuery = "";
    if (query !== undefined && query !== null) {
      if (typeof query !== "string") {
        throw new Error(`Browser pane: query must be a string, got ${JSON.stringify(query)}`);
      }
      parsedQuery = query;
    }
    let parsedLimit = 8;
    if (limit !== undefined && limit !== null) {
      if (typeof limit !== "number" || !Number.isInteger(limit) || limit <= 0) {
        throw new Error(`Browser pane: limit must be a positive integer, got ${JSON.stringify(limit)}`);
      }
      parsedLimit = limit;
    }
    return h.searchHistory(parsedQuery, parsedLimit);
  });
  handle(CHANNELS.openExternal, (h, id) => h.openExternal(requireString(id, "tab id")));
  handle(CHANNELS.setControl, (h, id, control) => h.setControl(requireString(id, "tab id"), control));
  handle(CHANNELS.togglePicking, (h) => h.togglePicking());
  handle(CHANNELS.answerDialog, (h, id, accept, text) => {
    if (typeof accept !== "boolean") throw new Error("accept must be true or false.");
    if (text !== null && typeof text !== "string") throw new Error("text must be a string or null.");
    h.userAnswerDialog(requireString(id, "tab id"), accept, text);
  });
  handle(CHANNELS.setViewport, (h, id, choice) => h.setUserViewport(requireString(id, "tab id"), parseViewportChoice(choice)));
  handle(CHANNELS.stopDevServer, async (_h, key) => {
    await devServers.stop(requireString(key, "dev server key"));
  });

  // Sent on every resize, so it is fire-and-forget; a throw here would reach the crash handler.
  ipcMain.on(CHANNELS.setBounds, (event, rect) => {
    const parsed = parseRect(rect);
    if (!host || event.sender !== host.window.webContents || !parsed) {
      console.error(`[browser-pane] Ignored bounds ${JSON.stringify(rect)} from an unexpected sender or shape`);
      return;
    }
    host.setBounds(parsed);
  });

  // The three below are fire-and-forget like bounds, so they reach main in the order the renderer sent them.
  const on = (channel, what, valid, fn) => {
    ipcMain.on(channel, (event, ...args) => {
      if (!host || event.sender !== host.window.webContents || !valid(...args)) {
        console.error(`[browser-pane] Ignored ${what} ${JSON.stringify(args)} from an unexpected sender or shape`);
        return;
      }
      try {
        fn(host, ...args);
      } catch (err) {
        console.error(`[browser-pane] ${what} failed: ${err.message}`);
      }
    });
  };

  on(CHANNELS.setView, "pane view", (chat, visible, paused) =>
    (chat === null || isSessionId(chat)) && typeof visible === "boolean" && (paused === undefined || typeof paused === "boolean"),
    (h, chat, visible, paused) => h.setView(chat, visible, paused)
  );
  on(CHANNELS.claimDraft, "new chat's tabs", isDraftClaim, (h, claim) => h.claimDraft(claim));
  // Deleting a chat closes its tabs and stops the dev servers only it was using.
  on(CHANNELS.forgetChat, "deleted chat", isSessionId, (h, sessionId) => {
    h.forgetChat(sessionId);
    devServers.forgetChat(sessionId).catch((err) => console.error(`[browser-pane] Stopping the dev servers of deleted chat ${sessionId} failed: ${err.message}`));
  });

  return {
    /** The window's PaneHost, for the bridge; null while no window is open. */
    getHost: () => host,
    /** Push the state again, e.g. when a dev server starts or stops. */
    publish: () => {
      if (host) host.publish();
    },
    /** Give the pane to a (re)created app window. Tabs of a closed window close with it. */
    attach(window) {
      if (host) host.dispose();
      const send = (channel, payload) => {
        if (!window.isDestroyed()) window.webContents.send(channel, payload);
      };
      const created = new PaneHost({
        window,
        session,
        recentStore,
        historyStore,
        importStatusStore,
        blockedPorts,
        goneChats,
        locale,
        publish: (state) => send(CHANNELS.state, withServers(state)),
        onToggleRequest: () => send(CHANNELS.command, { kind: "toggle" }),
        onShowRequest: (chat) => send(CHANNELS.command, { kind: "show", chat }),
        onPicked: (event) => send(CHANNELS.picked, event),
        onSignedInSitesChanged: () => send(CHANNELS.signedInSitesChanged),
        openExternal: (url) => {
          shell.openExternal(url).catch((err) =>
            console.error(`[browser-pane] Could not open ${url} in the system browser: ${err.message}`)
          );
        },
      });
      host = created;
      window.on("closed", () => {
        created.dispose();
        if (host === created) host = null;
      });
      return created;
    },
  };
}

module.exports = {
  CHANNELS,
  PANE_PARTITION,
  createBrowserPaneService,
  fileHistoryStore,
  fileImportStatusStore,
  fileRecentStore,
};
