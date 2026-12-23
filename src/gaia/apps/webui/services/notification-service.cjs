// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * GAIA Agent UI — Notification Service (T5-service)
 *
 * The OS surfaces a chat alert can't reach from the renderer: desktop banners,
 * the taskbar flash and the badge count.
 */

const { Notification, ipcMain } = require("electron");
const { notificationIconPath } = require("./app-icon.cjs");
const path = require("path");
const fs = require("fs");
const os = require("os");

// ── Constants ────────────────────────────────────────────────────────────

const GAIA_DIR = path.join(os.homedir(), ".gaia");
const NOTIFICATIONS_PATH = path.join(GAIA_DIR, "notifications.json");

/** Max persisted notifications */
const MAX_PERSISTED = 200;

// ── NotificationService ──────────────────────────────────────────────────

class NotificationService {
  /**
   * @param {Electron.BrowserWindow} mainWindow
   * @param {import('./tray-manager')} trayManager
   */
  constructor(mainWindow, trayManager) {
    /** @type {Electron.BrowserWindow} */
    this.mainWindow = mainWindow;

    /** @type {import('./tray-manager')} */
    this.trayManager = trayManager;

    /**
     * All notifications (in-memory, most recent last).
     * @type {Array<{
     *   id: string,
     *   type: string,
     *   agentId: string,
     *   title: string,
     *   message: string,
     *   tool?: string,
     *   toolArgs?: object,
     *   actions?: string[],
     *   timeoutSeconds?: number,
     *   timestamp: number,
     *   read: boolean,
     *   responded: boolean,
     *   response?: { action: string, remember: boolean },
     * }>}
     */
    this.notifications = this._loadNotifications();

    this._registerIpcHandlers();
  }

  // ── Chat alerts ──────────────────────────────────────────────────────

  /**
   * Show an OS banner. Clicking it focuses the window and opens its chat, or
   * the notifications when it names none. Silent: the renderer plays the
   * user's chosen sound.
   *
   * @param {{title: string, body: string, sessionId?: string}} payload
   * @returns {boolean} false when the OS has no notification support.
   */
  showChatBanner(payload) {
    if (!payload || typeof payload.title !== "string" || !["string", "undefined"].includes(typeof payload.sessionId)) {
      throw new TypeError("notification:show expects {title, body, sessionId?}");
    }
    if (!Notification.isSupported()) {
      console.warn("[notif] OS notifications not supported on this platform");
      return false;
    }
    const osNotif = new Notification({
      title: payload.title,
      body: typeof payload.body === "string" ? payload.body : "",
      icon: notificationIconPath(),
      silent: true,
    });
    osNotif.on("click", () => {
      if (!this.mainWindow || this.mainWindow.isDestroyed()) return;
      if (this.mainWindow.isMinimized()) this.mainWindow.restore();
      this.mainWindow.show();
      this.mainWindow.focus();
      this._sendToRenderer("tray:navigate", payload.sessionId ? `session:${payload.sessionId}` : "notifications");
    });
    osNotif.show();
    return true;
  }

  /**
   * Flash the taskbar button until the window is focused. A no-op while
   * it already has focus.
   * @returns {boolean} whether it flashed.
   */
  flashWindow() {
    const win = this.mainWindow;
    if (!win || win.isDestroyed() || win.isFocused()) return false;
    win.flashFrame(true);
    win.once("focus", () => {
      if (!win.isDestroyed()) win.flashFrame(false);
    });
    return true;
  }

  // ── Private: Persistence ─────────────────────────────────────────────

  _loadNotifications() {
    try {
      if (fs.existsSync(NOTIFICATIONS_PATH)) {
        const raw = fs.readFileSync(NOTIFICATIONS_PATH, "utf8");
        return JSON.parse(raw);
      }
    } catch (err) {
      console.warn("[notif] Could not load notifications:", err.message);
    }
    return [];
  }

  _saveNotifications() {
    try {
      if (!fs.existsSync(GAIA_DIR)) {
        fs.mkdirSync(GAIA_DIR, { recursive: true });
      }

      // Only persist the last MAX_PERSISTED entries
      const toSave = this.notifications.slice(-MAX_PERSISTED);
      fs.writeFileSync(
        NOTIFICATIONS_PATH,
        JSON.stringify(toSave, null, 2),
        "utf8"
      );
    } catch (err) {
      console.warn("[notif] Could not save notifications:", err.message);
    }
  }

  // ── Private: IPC handlers ────────────────────────────────────────────

  _registerIpcHandlers() {
    // Chat alerts (#5226): the renderer decides what fires per the user's
    // settings; main owns the OS surfaces it can't reach.
    ipcMain.handle("notification:show", (_event, payload) =>
      this.showChatBanner(payload)
    );
    ipcMain.handle("notification:flash", () => this.flashWindow());
    ipcMain.handle("notification:attention", (_event, count) => {
      if (!this.trayManager) {
        throw new Error("No tray to badge: the tray manager was not created");
      }
      this.trayManager.setAttentionCount(count);
    });
  }

  // ── Private: Helpers ─────────────────────────────────────────────────

  _sendToRenderer(channel, data) {
    try {
      if (this.mainWindow && !this.mainWindow.isDestroyed()) {
        this.mainWindow.webContents.send(channel, data);
      }
    } catch (err) {
      console.warn("[notif] Could not send to renderer:", err.message);
    }
  }
}

module.exports = NotificationService;
