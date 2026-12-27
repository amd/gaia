// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Zustand store for notification management.
 *
 * Handles permission requests, security alerts, status changes, and general
 * notifications from OS agents. Notifications are persisted in memory and
 * cleared on dismiss or on session end.
 */

import { create } from 'zustand';
import type { GaiaNotification, NotificationType } from '../types/agent';
import { confirmTool } from '../services/api';
import { markDelivery, type AutomationDelivery } from '../services/automationsApi';
import { log } from '../utils/logger';
import { useChatStore } from './chatStore';
import { offeredScope, requiresFreshConsent } from '../utils/permissionPrompts.core';
import {
  ALERT_SETTINGS_KEY,
  DEFAULT_ALERT_SETTINGS,
  parseAlertSettings,
  type AlertEvent,
  type AlertMode,
  type AlertSettings,
} from '../utils/alertSettings.core';

export {
  PATH_ACCESS_TOOL,
  PROJECT_TRUST_TOOL,
  alwaysCommandScopeRef,
  alwaysScopeRef,
  alwaysScopeText,
  isPathAccessFollowUp,
  pathAccessQuestion,
  pathAccessTitle,
  permissionPromptText,
  repeatedAllowCount,
  requiresFreshConsent,
} from '../utils/permissionPrompts.core';

// ── Constants ────────────────────────────────────────────────────────────

/** Maximum notifications kept in the center to prevent unbounded growth. */
const MAX_NOTIFICATIONS = 500;

/**
 * Legacy localStorage key for a client-side "always allow" list. Grants now
 * live on the backend, scoped to one call in one chat
 * (`GET /api/chat/permissions`); this drops any list an older build persisted.
 */
export const LEGACY_ALWAYS_ALLOW_TOOLS_KEY = 'gaia_always_allow_tools';

export function purgeLegacyAlwaysAllow(): void {
    try {
        if (localStorage.getItem(LEGACY_ALWAYS_ALLOW_TOOLS_KEY) !== null) {
            localStorage.removeItem(LEGACY_ALWAYS_ALLOW_TOOLS_KEY);
            console.warn(
                '[notificationStore] Discarded a persisted "always allow" tool list from an ' +
                'earlier version. Grants now cover one call in one chat and are listed in ' +
                'Settings → Safety and privacy.'
            );
        }
    } catch (err) {
        console.error('[notificationStore] Could not clear the legacy always-allow list:', err);
    }
}

/** How the user answered a permission prompt. */
/** `_everywhere` keeps the grant for every chat, across restarts; `_changes` is the wider grant a card also offers. */
export type PermissionDecision = 'allow' | 'always' | 'always_everywhere' | 'always_changes' | 'always_changes_everywhere' | 'deny';


// ── State Interface ──────────────────────────────────────────────────────

interface NotificationState {
  /** All notifications (newest first). */
  notifications: GaiaNotification[];
  /** Whether the notification panel is open. */
  showPanel: boolean;
  /** Active type filter for the notification center (null = all). */
  typeFilter: NotificationType | null;

  // ── Actions ─────────────────────────────────────────────────────────
  addNotification: (notification: GaiaNotification) => void;
  dismiss: (id: string) => void;
  markRead: (id: string) => void;
  markAllRead: () => void;
  clearAll: () => void;
  setShowPanel: (show: boolean) => void;
  setTypeFilter: (type: NotificationType | null) => void;

  /**
   * Answer a permission request. Rejects when the answer did not reach the
   * agent, so the prompt stays answerable and the caller can say why.
   */
  respondToPermission: (id: string, decision: PermissionDecision) => Promise<void>;

  /** Drop chat `sessionId`'s unanswered prompts once its run has ended. */
  dismissSessionPrompts: (sessionId: string) => void;

  /**
   * Drop the prompts nobody can answer any more: raised before `askedAt`, when GAIA was asked
   * which chats wait on the user, in a chat that no longer `waits`. A chat out of view has no
   * stream to say its prompt timed out.
   */
  dropDeadPrompts: (waits: (sessionId: string) => boolean, askedAt: number) => void;

  /** Match the automation entries to the server's list, which outlives a restart. */
  syncAutomations: (rows: AutomationDelivery[]) => void;
}

/** Record on the server that the user read or dismissed *entries*; only automation entries live there. */
function markOnServer(entries: GaiaNotification[], mark: 'read' | 'dismiss'): void {
  for (const { automation } of entries) {
    if (!automation) continue;
    markDelivery(automation.id, mark)
      .catch((err) => log.system.error(`Could not ${mark} the notification from "${automation.name}"; it comes back on the next check`, err));
  }
}

/** A chat's permission prompt still waiting for an answer. */
const isOpenPrompt = (n: GaiaNotification): boolean =>
  n.type === 'permission_request' && !!n.sessionId && !n.response && !n.dismissed;

// ── Store Implementation ─────────────────────────────────────────────────

export const useNotificationStore = create<NotificationState>((set, get) => ({
  notifications: [],
  showPanel: false,
  typeFilter: null,

  addNotification: (notification) =>
    set((state) => {
      const existing = state.notifications.find((n) => n.id === notification.id);
      if (!existing) {
        return { notifications: [notification, ...state.notifications].slice(0, MAX_NOTIFICATIONS) };
      }
      // A re-attached run replays its prompt with the same id: keep one entry, and any answer.
      if (existing.response) return state;
      return {
        notifications: state.notifications.map((n) =>
          n.id === notification.id ? { ...notification, read: existing.read } : n
        ),
      };
    }),

  dismiss: (id) => {
    markOnServer(get().notifications.filter((n) => n.id === id), 'dismiss');
    set((state) => ({
      notifications: state.notifications.map((n) =>
        n.id === id ? { ...n, dismissed: true } : n
      ),
    }));
  },

  markRead: (id) => {
    markOnServer(get().notifications.filter((n) => n.id === id && !n.read), 'read');
    set((state) => ({
      notifications: state.notifications.map((n) =>
        n.id === id ? { ...n, read: true } : n
      ),
    }));
  },

  markAllRead: () => {
    markOnServer(get().notifications.filter((n) => !n.read && !n.dismissed), 'read');
    set((state) => ({
      notifications: state.notifications.map((n) => ({ ...n, read: true })),
    }));
  },

  clearAll: () => {
    markOnServer(get().notifications.filter((n) => !n.dismissed), 'dismiss');
    set({ notifications: [] });
  },

  syncAutomations: (rows) =>
    set((state) => {
      const known = new Map(state.notifications.filter((n) => n.automation).map((n) => [n.id, n]));
      const entries = rows.map((row): GaiaNotification => {
        const id = `automation-${row.id}`;
        const seen = known.get(id);
        return {
          id,
          type: 'automation',
          agentId: 'automations',
          agentName: 'GAIA',
          title: row.name,
          message: row.text,
          timestamp: row.delivered_at * 1000,
          read: row.read || !!seen?.read,
          dismissed: false,
          priority: 'medium',
          automation: row,
        };
      });
      const same = entries.length === known.size
        && entries.every((e) => { const k = known.get(e.id); return !!k && k.read === e.read && !k.dismissed; });
      if (same) return state;
      return {
        notifications: [...entries, ...state.notifications.filter((n) => !n.automation)]
          .sort((a, b) => b.timestamp - a.timestamp)
          .slice(0, MAX_NOTIFICATIONS),
      };
    }),

  setShowPanel: (show) => set({ showPanel: show }),

  setTypeFilter: (type) => set({ typeFilter: type }),

  dismissSessionPrompts: (sessionId) =>
    set((state) => ({
      notifications: state.notifications.map((n) =>
        n.type === 'permission_request' && n.sessionId === sessionId && !n.response
          ? { ...n, dismissed: true }
          : n
      ),
    })),

  dropDeadPrompts: (waits, askedAt) =>
    set((state) => {
      const isDead = (n: GaiaNotification) => isOpenPrompt(n) && n.timestamp < askedAt && !waits(n.sessionId!);
      if (!state.notifications.some(isDead)) return state;
      return { notifications: state.notifications.map((n) => (isDead(n) ? { ...n, dismissed: true } : n)) };
    }),

  respondToPermission: async (id, decision) => {
    const notification = get().notifications.find((n) => n.id === id);
    if (!notification) throw new Error('That permission request is no longer pending.');
    const allow = decision !== 'deny';
    const always = decision.startsWith('always') && (!requiresFreshConsent(notification.tool) || !!offeredScope(notification));
    const everywhere = always && decision.endsWith('_everywhere');
    const changes = always && decision.startsWith('always_changes');
    const electronApi = window.gaiaAPI;
    if (notification.sessionId) {
      await confirmTool(notification.sessionId, allow, { always, confirmId: notification.confirmId, ...(everywhere ? { everywhere } : {}), ...(changes ? { changes } : {}) });
    } else if (everywhere) {
      throw new Error("This prompt can't be allowed in every chat. Allow it for this chat or once.");
    } else if (electronApi?.notification?.respondPermission) {
      await electronApi.notification.respondPermission(id, allow ? 'allow' : 'deny', always);
    } else {
      throw new Error('No agent is waiting for this answer any more.');
    }
    set((state) => ({
      notifications: state.notifications.map((n) =>
        n.id === id
          ? { ...n, response: allow ? 'allow' : 'deny', respondedAt: Date.now(), read: true }
          : n
      ),
    }));
    // The run goes on, often silently (a long tool), so the answer itself ends the wait.
    const chat = useChatStore.getState();
    if (notification.sessionId && notification.sessionId === chat.currentSessionId && chat.awaitingUser) {
      chat.setAwaitingUser(false);
    }
  },
}));

// ── Selectors ────────────────────────────────────────────────────────────

/** Get unread count (excluding dismissed). */
export const selectUnreadCount = (state: NotificationState): number =>
  state.notifications.filter((n) => !n.read && !n.dismissed).length;

/** Get visible (non-dismissed) notifications, optionally filtered by type. */
export const selectVisibleNotifications = (state: NotificationState): GaiaNotification[] => {
  const visible = state.notifications.filter((n) => !n.dismissed);
  if (state.typeFilter) {
    return visible.filter((n) => n.type === state.typeFilter);
  }
  return visible;
};

/** The kinds of notification in the list, for the panel's filter tabs. */
export const selectPresentTypes = (state: NotificationState): NotificationType[] => [
  ...new Set(state.notifications.filter((n) => !n.dismissed).map((n) => n.type)),
];

/** The newest unanswered permission request of chat `sessionId` — the one the agent waits on. */
export const selectSessionPermissionPrompt = (sessionId: string) =>
  (state: NotificationState): GaiaNotification | null =>
    state.notifications.find(
      (n) => n.type === 'permission_request' && n.sessionId === sessionId && !n.response && !n.dismissed
    ) ?? null;

/** Chats with an unanswered permission prompt, sorted; feeds the chat list's Needs you group. */
export const selectPromptingSessionIds = (state: NotificationState): string[] =>
  [...new Set(
    state.notifications
      .filter(isOpenPrompt)
      .map((n) => n.sessionId as string)
  )].sort();

// ── Chat alert settings (#5226) ──────────────────────────────────────────

export {
  ALERT_SETTINGS_KEY,
  DEFAULT_ALERT_SETTINGS,
  type AlertEvent,
  type AlertMode,
  type AlertSettings,
} from '../utils/alertSettings.core';

/** Saved settings over the defaults; an unreadable or invalid value is reported and replaced. */
export function loadAlertSettings(): AlertSettings {
  let raw: string | null = null;
  try {
    raw = localStorage.getItem(ALERT_SETTINGS_KEY);
  } catch (err) {
    console.warn('[alerts] Notification settings unreadable (site data blocked); using defaults.', err);
    return DEFAULT_ALERT_SETTINGS;
  }
  return parseAlertSettings(raw);
}

interface AlertSettingsState extends AlertSettings {
  setMode: (event: AlertEvent, mode: AlertMode) => void;
  update: (patch: Partial<Omit<AlertSettings, 'modes'>>) => void;
}

function saveAlertSettings(s: AlertSettings): void {
  try {
    localStorage.setItem(ALERT_SETTINGS_KEY, JSON.stringify(s));
  } catch (err) {
    console.warn('[alerts] Notification settings not saved; they will reset on reload.', err);
  }
}

const pickSettings = (s: AlertSettings): AlertSettings => ({
  modes: s.modes, sound: s.sound, flash: s.flash, keepAwake: s.keepAwake, batteryFloor: s.batteryFloor,
});

export const useAlertSettings = create<AlertSettingsState>((set, get) => ({
  ...loadAlertSettings(),
  setMode: (event, mode) => {
    set({ modes: { ...get().modes, [event]: mode } });
    saveAlertSettings(pickSettings(get()));
  },
  update: (patch) => {
    set(patch);
    saveAlertSettings(pickSettings(get()));
  },
}));
