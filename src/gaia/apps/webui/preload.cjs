// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * GAIA Agent UI — Preload script (contextBridge)
 *
 * Exposes IPC channels to the renderer process via `window.gaiaAPI`.
 * Required because main.cjs uses `contextIsolation: true`.
 *
 * Channels:
 *   tray:*           — Tray icon/config (T1)
 *   notification:*   — Desktop notifications & permission prompts (T5)
 *   install:*        — Backend install status, retry and log (Phase A)
 *   gaia:update:*    — Auto-update status & manual check (Phase F)
 *   power:*          — Keep the PC awake while a chat turn runs (#5226)
 *   dialog:*         — The OS folder picker
 *   backend:*        — Backend restarts after a crash (services/backend-supervisor.cjs)
 *   terminal:*       — The terminal panel's shells (services/terminal-manager.cjs)
 */

const { contextBridge, ipcRenderer } = require("electron");

let dockGeneration = 0;
async function setDesktopDock(active, beside) {
  const generation = ++dockGeneration;
  const result = await ipcRenderer.invoke("computer-use:dock", active, beside);
  // Windows can restore the frame but leave Chromium painting a 360x128
  // viewport. Check once after layout, never poll or disturb a new dock.
  if (!active && process.platform === "win32") {
    setTimeout(() => {
      if (generation !== dockGeneration || window.innerWidth > 460 || window.innerHeight > 200) return;
      ipcRenderer.invoke("computer-use:dock", false, false, true)
        .catch(err => console.error("Unable to restore desktop chat layout", err));
    }, 250);
  }
  return result;
}

// Helper: subscribe to an IPC event and return an unsubscribe function
function onEvent(channel, callback) {
  const handler = (_event, data) => callback(data);
  ipcRenderer.on(channel, handler);
  return () => ipcRenderer.removeListener(channel, handler);
}

contextBridge.exposeInMainWorld("gaiaAPI", {
  // ── Tray configuration (T1) ───────────────────────────────────────────
  tray: {
    getConfig: () => ipcRenderer.invoke("tray:get-config"),
    setConfig: (cfg) => ipcRenderer.invoke("tray:set-config", cfg),
    // What GAIA is doing, for the tray icon, tooltip and menu.
    setActivity: (activity) => ipcRenderer.invoke("tray:set-activity", activity),
    // Tray menu actions: open-chat, new-chat, open-settings, refresh-status.
    onCommand: (cb) => onEvent("tray:command", cb),
    onNavigate: (cb) => onEvent("tray:navigate", cb),
  },

  // ── Notifications & permission prompts (T5) ───────────────────────────
  notification: {
    onPermissionRequest: (cb) =>
      onEvent("notification:permission-request", cb),
    respondPermission: (id, action, remember) =>
      ipcRenderer.invoke("notification:respond", id, action, remember),
    onNotification: (cb) => onEvent("notification:new", cb),
    // Chat alerts (#5226)
    show: (payload) => ipcRenderer.invoke("notification:show", payload),
    flash: () => ipcRenderer.invoke("notification:flash"),
    setAttentionCount: (count) =>
      ipcRenderer.invoke("notification:attention", count),
  },

  // ── Keep the PC awake while GAIA works (#5226) ────────────────────────
  power: {
    setKeepAwake: (on) => ipcRenderer.invoke("power:keep-awake", on),
  },

  // ── OS folder picker; resolves the chosen path, or null on cancel ─────
  dialog: {
    pickFolder: (defaultPath) => ipcRenderer.invoke("dialog:pick-folder", defaultPath),
  },

  // ── Turning computer use on: asked in a native dialog, saved by the app ──
  computerUse: {
    dock: setDesktopDock,
    raise: (level) => ipcRenderer.invoke("computer-use:raise", level),
  },

  // ── GAIA's backend process: restarts after a crash, and its new port ──
  backend: {
    getState: () => ipcRenderer.invoke("backend:get-state"),
    restart: () => ipcRenderer.invoke("backend:restart"),
    // Sets the damaged file keeping GAIA from starting aside: { kind, keptAt, chats, messages }.
    repairDamaged: () => ipcRenderer.invoke("backend:repair-damaged"),
    onState: (cb) => onEvent("backend:state", cb),
  },
});

// ── Terminal panel (services/terminal-manager.cjs) ──────────────────────
// Desktop only: the web build has no preload, so a browser tab never gets a shell.
contextBridge.exposeInMainWorld("gaiaTerminal", {
  /** Start a shell. Resolves { id, shellName, cwd, integrated }. */
  open: (options) => ipcRenderer.invoke("terminal:open", options),
  write: (id, data) => ipcRenderer.send("terminal:write", { id, data }),
  resize: (id, cols, rows) => ipcRenderer.send("terminal:resize", { id, cols, rows }),
  close: (id) => ipcRenderer.invoke("terminal:close", id),
  onData: (cb) => onEvent("terminal:data", cb),
  onExit: (cb) => onEvent("terminal:exit", cb),
  /**
   * Say whether GAIA may run its own commands here, and get the ones already
   * running (after a reload): [{ id, sessionId, display, running, exitCode, stopped, screen }].
   */
  agentRuns: (enabled) => ipcRenderer.invoke("terminal:agent-runs", enabled),
  /** GAIA's commands: { kind: "start"|"end"|"reveal", id, ... }. */
  onAgent: (cb) => onEvent("terminal:agent", cb),
});

// ── Window frame ─────────────────────────────────────────────────────────
// Says whether the app draws its own top row and where the native controls sit in it.
contextBridge.exposeInMainWorld("gaiaWindow", {
  /**
   * "mac": traffic lights at the top left; "overlay": controls at the top right;
   * "native": the system frame. Must match titleBarKind in services/window-frame.cjs
   * (a sandboxed preload can't require it).
   */
  titleBar: { darwin: "mac", win32: "overlay" }[process.platform] || "native",
  /** Match the native window controls to the app: { color, symbolColor } as #rrggbb. */
  setColors: (colors) => ipcRenderer.invoke("window:set-titlebar-colors", colors),
  /** Quit GAIA, asking first when work would be lost. */
  quit: () => ipcRenderer.invoke("app:quit"),
});

// ── Browser pane ─────────────────────────────────────────────────────────
// Channel names match CHANNELS in services/browser-pane/ipc.cjs (a sandboxed
// preload can't require it). Types: services/browser-pane/contract.d.ts.
contextBridge.exposeInMainWorld("gaiaBrowserPane", {
  getState: () => ipcRenderer.invoke("pane:get-state"),
  onState: (cb) => onEvent("pane:state", cb),
  onCommand: (cb) => onEvent("pane:command", cb),
  setBounds: (rect) => ipcRenderer.send("pane:set-bounds", rect),
  setView: (chat, visible, paused) => ipcRenderer.send("pane:set-view", chat, visible, paused),
  claimDraft: (claim) => ipcRenderer.send("pane:claim-draft", claim),
  forgetChat: (sessionId) => ipcRenderer.send("pane:forget-chat", sessionId),
  setOccluded: (occluded) => ipcRenderer.invoke("pane:set-occluded", occluded),
  openTab: (url) => ipcRenderer.invoke("pane:open-tab", url),
  closeTab: (tabId) => ipcRenderer.invoke("pane:close-tab", tabId),
  selectTab: (tabId) => ipcRenderer.invoke("pane:select-tab", tabId),
  navigate: (tabId, url) => ipcRenderer.invoke("pane:navigate", tabId, url),
  history: (tabId, action) => ipcRenderer.invoke("pane:history", tabId, action),
  toggleDevTools: (tabId) => ipcRenderer.invoke("pane:toggle-devtools", tabId),
  clearBrowsingData: () => ipcRenderer.invoke("pane:clear-data"),
  listSignedInSites: () => ipcRenderer.invoke("pane:list-signed-in-sites"),
  signOutSite: (site) => ipcRenderer.invoke("pane:sign-out-site", site),
  onSignedInSitesChanged: (cb) => onEvent("pane:signed-in-sites-changed", cb),
  previewChromeLogins: (profileDir) => ipcRenderer.invoke("pane:preview-chrome-logins", profileDir),
  importChromeLogins: (sites, profileDir, options) => ipcRenderer.invoke("pane:import-chrome-logins", sites, profileDir, options),
  getImportStatus: () => ipcRenderer.invoke("pane:get-import-status"),
  searchHistory: (query, limit) => ipcRenderer.invoke("pane:search-history", query, limit),
  openExternal: (tabId) => ipcRenderer.invoke("pane:open-external", tabId),
  setControl: (tabId, control) => ipcRenderer.invoke("pane:set-control", tabId, control),
  setViewport: (tabId, choice) => ipcRenderer.invoke("pane:set-viewport", tabId, choice),
  togglePicking: () => ipcRenderer.invoke("pane:toggle-picking"),
  onPicked: (cb) => onEvent("pane:picked", cb),
  stopDevServer: (key) => ipcRenderer.invoke("pane:stop-dev-server", key),
  answerDialog: (tabId, accept, text) => ipcRenderer.invoke("pane:answer-dialog", tabId, accept, text),
});

// ── Backend install (Phase A) ───────────────────────────────────────────
// EngineInstallScreen runs with no backend, so this stands apart from gaiaAPI.
contextBridge.exposeInMainWorld("gaiaInstall", {
  // Subscribe to status updates. Returns an unsubscribe function.
  onProgress: (cb) => onEvent("install:progress", cb),

  // The current status: { phase, stage, percent, message, error, logPath }.
  status: () => ipcRenderer.invoke("install:status"),

  // After a failure, install again. Resolves false when none is waiting.
  retry: () => ipcRenderer.invoke("install:retry"),

  // Goes on past a failed agent update; the next launch tries it again.
  continueWithoutAgentUpdate: () => ipcRenderer.invoke("install:continue"),

  // After a failed update, go back to the version before it; the app restarts into it.
  revert: () => ipcRenderer.invoke("install:revert"),

  // After a 'locked' failure held only by GAIA processes: ends those and installs again.
  closeLockingPrograms: () => ipcRenderer.invoke("install:close-lockers"),

  // Open the log file in the OS's default viewer.
  openLogFile: () => ipcRenderer.invoke("install:open-log-file"),
});

// ── Auto-update (Phase F) ───────────────────────────────────────────────
// Exposed as a separate global so the renderer can show a small "update
// available" chip without pulling in the full gaiaAPI surface. Mirrors
// the naming convention (gaiaInstall, gaiaUpdater, gaiaAPI).
contextBridge.exposeInMainWorld("gaiaUpdater", {
  /** Get the current update state (status, version, progress, error, currentVersion, pinnedVersion). */
  getStatus: () => ipcRenderer.invoke("gaia:update:get-status"),

  /** Manually trigger a check. Resolves with the post-check state. */
  check: () => ipcRenderer.invoke("gaia:update:check"),

  /**
   * Subscribe to status changes. The callback is invoked with the full
   * state object on every state transition. Returns an unsubscribe fn.
   */
  onStatusChange: (callback) => {
    const handler = (_event, state) => callback(state);
    ipcRenderer.on("gaia:update:status", handler);
    return () => ipcRenderer.removeListener("gaia:update:status", handler);
  },

  /**
   * Fetch available GitHub releases for this platform. Resolves with an
   * array of ReleaseInfo objects (newest first) or { error: string } when
   * the network call fails.
   */
  listReleases: () => ipcRenderer.invoke("gaia:update:list-releases"),

  /**
   * Download and install a specific tagged release, then prompt restart.
   * Persists a version pin so auto-update stays paused (AC2).
   *
   * @param {string} tag  e.g. "v0.20.0"
   */
  installVersion: (tag) => ipcRenderer.invoke("gaia:update:install-version", tag),

  /** Go back to the version before the last update, and pin it. */
  revertUpdate: () => ipcRenderer.invoke("gaia:update:revert"),

  /** Setup finished on this version: remember it as the one to come back to. */
  markSetupWorked: () => ipcRenderer.invoke("gaia:update:setup-worked"),

  /** Go back to the last version setup finished on, and pin it. */
  revertToLastWorking: () => ipcRenderer.invoke("gaia:update:revert-to-working"),

  /**
   * Resume normal auto-updates — clears the version pin set by installVersion.
   * Resolves with the updated state.
   */
  resumeUpdates: () => ipcRenderer.invoke("gaia:update:resume"),

  /** Save the update mode: "ask" (the default), "auto" or "manual". Resolves with the state. */
  setUpdateMode: (mode) => ipcRenderer.invoke("gaia:update:set-mode", mode),

  /** "Not now": stop the chip asking about the offered version. Settings still offers it. */
  skipUpdate: () => ipcRenderer.invoke("gaia:update:skip"),

  /** Offer release candidates as updates (independent of auto-update). Resolves with the state. */
  setIncludePrereleases: (enabled) =>
    ipcRenderer.invoke("gaia:update:set-include-prereleases", enabled),

  /** "Update now": download the offered update; the restart prompt follows. */
  downloadUpdate: () => ipcRenderer.invoke("gaia:update:download"),

  /** Restart into a downloaded update. */
  restart: () => ipcRenderer.invoke("gaia:update:restart"),
});
