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
import { useChatStore } from './chatStore';
import { isMessageKey, ref, type MessageKey, type MessageRef, type Say } from '../i18n/registry';
import { tEn, type Translate } from '../i18n/useT';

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
                'Settings → Permissions.'
            );
        }
    } catch (err) {
        console.error('[notificationStore] Could not clear the legacy always-allow list:', err);
    }
}

/** How the user answered a permission prompt. */
/** `always_everywhere` keeps the grant for every chat, across restarts. */
export type PermissionDecision = 'allow' | 'always' | 'always_everywhere' | 'deny';

/** These decisions apply to one displayed snapshot or code scope, never a tool name. */
/** The prompt raised when a tool reaches outside the chat's files (security.py). */
export const PATH_ACCESS_TOOL = 'allow_path_access';

/** The prompt asking whether to read a folder's CLAUDE.md, AGENTS.md and skills. Answered per folder, never "always". */
export const PROJECT_TRUST_TOOL = 'trust_project_folder';

function pathAccessArgs(args: unknown): { target: string | null; kind: unknown; removed: boolean } {
  const { path, kind, removed } = (args ?? {}) as { path?: unknown; kind?: unknown; removed?: unknown };
  return { target: typeof path === 'string' && path.trim() ? path : null, kind, removed: removed === true };
}

/**
 * The question a path-access prompt asks. `kind` is the agent's: it omits it only
 * when nothing exists at the path yet, so a prompt that names no path at all
 * says nothing about whether it exists. `followUp` means it backs a call just allowed.
 */
export function pathAccessQuestion(
  args: unknown,
  followUp = false,
  t: Translate = tEn,
  mark: (path: string) => string = (p) => p,
): string {
  const { target, kind, removed } = pathAccessArgs(args);
  // The user took this file off the chat; say so, so an Allow is a choice to bring it back.
  if (target && removed && !followUp) {
    return t('prompt.path.askRemoved', { path: mark(target.split(/[\\/]/).pop() || target) });
  }
  const what = !target
    ? ref('prompt.path.what.unknown')
    : ref(kind === 'folder' ? 'prompt.path.what.folder' : kind === 'file' ? 'prompt.path.what.file' : 'prompt.path.what.new', {
      path: mark(target),
    });
  return t(followUp ? 'prompt.path.askAlso' : 'prompt.path.ask', { what });
}

/** The path-access prompt's heading, in the user's terms rather than the tool's name. */
export function pathAccessTitle(args: unknown, followUp = false, t: Translate = tEn): string {
  const { kind } = pathAccessArgs(args);
  const noun = kind === 'folder' ? 'folder' : kind === 'file' ? 'file' : 'location';
  return t(`prompt.path.${followUp ? 'titleAlso' : 'title'}.${noun}`);
}

/**
 * A permission prompt's heading and question, worded from the call in the UI
 * language rather than from its stored English title and message.
 */
/** Calls asked about in the user's words, not as "Allow running python?". */
const PLAIN_TITLES: Record<string, MessageKey> = {
  run_python: 'prompt.title.python',
  execute_python_file: 'prompt.title.pythonFile',
  run_shell_command: 'prompt.title.command',
};

export function permissionPromptText(
  n: GaiaNotification,
  t: Translate = tEn,
  mark: (text: string) => string = (s) => s,
): { heading: string; question: string } {
  const args = n.toolArgs ?? {};
  if (n.tool === PATH_ACCESS_TOOL) {
    return {
      heading: pathAccessTitle(args, n.pathFollowUp, t),
      question: pathAccessQuestion(args, n.pathFollowUp, t, mark),
    };
  }
  if (n.tool === PROJECT_TRUST_TOOL) {
    return { heading: t('prompt.trust.title'), question: t('prompt.trust.ask') };
  }
  const plain = PLAIN_TITLES[n.tool ?? ''];
  const actionKey = toolActionKey(n);
  if (actionKey) {
    if (actionKey.isAction) {
      const tool = ref(actionKey.key);
      return {
        heading: plain ? t(plain) : t('prompt.title.tool', { tool }),
        question: t('prompt.needsOk', { tool }),
      };
    }
    const lowerActive = (say: Say) => {
      const label = say(actionKey.key);
      return label.charAt(0).toLowerCase() + label.slice(1);
    };
    return {
      heading: plain ? t(plain) : t.compose((say) => say('prompt.title.tool', { tool: lowerActive(say) })),
      question: t.compose((say) => say('prompt.needsOk', { tool: lowerActive(say) })),
    };
  }
  const tool = mark(n.toolLabel ?? n.tool ?? '');
  return {
    heading: plain ? t(plain) : t(n.toolLabel ? 'prompt.title.tool' : 'prompt.title.toolId', { tool }),
    question: t('prompt.needsOk', { tool }),
  };
}

function toolActionKey(n: GaiaNotification): { key: MessageKey; isAction: boolean } | null {
  if (!n.toolLabel || !n.tool) return null;
  const actionKey = `tool.${n.tool}.action`;
  if (isMessageKey(actionKey)) return { key: actionKey, isAction: true };
  const activeKey = `tool.${n.tool}.active`;
  if (isMessageKey(activeKey)) return { key: activeKey, isAction: false };
  return null;
}

/** The call in the UI language ("writing file"), preferring infinitive `.action` over `.active`. */
function toolAction(n: GaiaNotification, t: Translate): string | null {
  const found = toolActionKey(n);
  if (!found) return null;
  const label = t.bare(found.key);
  return found.isAction ? label : label.charAt(0).toLowerCase() + label.slice(1);
}

/** The scope of a folder grant shared by writes, edits and renames. */
const FILE_CHANGE_SCOPE = 'changes to files in ';
const BASH_EXACT_SCOPE = 'bash_execute:exact:';
const BASH_CMD_SCOPE = 'bash_execute:cmd:';

/**
 * Localized message ref for a gaiacpp shell grant (`bash_execute:exact:` / `bash_execute:cmd:`),
 * so both the UI language and any bracketed English gloss translate without raw backticks.
 */
export function alwaysCommandScopeRef(
  alwaysScope: string | undefined,
  formatCommand: (cmd: string) => string = (s) => s,
): MessageRef | null {
  if (alwaysScope?.startsWith(BASH_EXACT_SCOPE)) {
    const command = alwaysScope.slice(BASH_EXACT_SCOPE.length);
    if (command) return ref('prompt.always.command', { command: formatCommand(command) });
  }
  if (alwaysScope?.startsWith(BASH_CMD_SCOPE)) {
    const command = alwaysScope.slice(BASH_CMD_SCOPE.length);
    if (command) return ref('prompt.always.commands', { command: formatCommand(command) });
  }
  return null;
}

/**
 * Localized message ref for a translated "always allow" scope (`changes to files in ...`,
 * `<tool> on ...`, `bash_execute:exact:...`, `bash_execute:cmd:...`), so both the UI
 * language and any bracketed English gloss translate without leaking UI words into English.
 */
export function alwaysScopeRef(
  n: GaiaNotification,
  formatName: (value: string) => string = (s) => s,
): MessageRef | null {
  const bashRef = alwaysCommandScopeRef(n.alwaysScope, formatName);
  if (bashRef) return bashRef;
  if (n.alwaysScope?.startsWith(FILE_CHANGE_SCOPE)) {
    return ref('prompt.always.changes', { folder: formatName(n.alwaysScope.slice(FILE_CHANGE_SCOPE.length)) });
  }
  const found = toolActionKey(n);
  const prefix = `${n.tool} `;
  if (!found?.isAction || !n.alwaysScope?.startsWith(prefix)) return null;
  const rest = n.alwaysScope.slice(prefix.length);
  if (rest.startsWith('on files in ')) {
    return ref('prompt.always.folder', {
      action: ref(found.key),
      folder: formatName(rest.slice('on files in '.length)),
    });
  }
  return ref('prompt.always.file', {
    action: ref(found.key),
    name: formatName(rest.startsWith('on ') ? rest.slice(3) : rest),
  });
}

/**
 * What an "always allow" answer covers, in the UI language. The backend words
 * its scope in English (`write_file on notes.txt`, `changes to files in /x`,
 * `bash_execute:exact:...`, `bash_execute:cmd:...`); null when the scope isn't
 * one of those, and the caller keeps the backend's text.
 */
export function alwaysScopeText(n: GaiaNotification, t: Translate): string | null {
  const scopeRef = alwaysScopeRef(n);
  if (scopeRef) return t.bare(scopeRef.ref, scopeRef.params);
  const action = toolAction(n, t);
  const prefix = `${n.tool} `;
  if (!action || !n.alwaysScope?.startsWith(prefix)) return null;
  const rest = n.alwaysScope.slice(prefix.length);
  if (rest.startsWith('on files in ')) return t.bare('prompt.always.folder', { action, folder: rest.slice('on files in '.length) });
  return t.bare('prompt.always.file', { action, name: rest.startsWith('on ') ? rest.slice(3) : rest });
}

/** `C:\A\b.txt` and `c:/a/b.txt/` compare equal. Picks card wording only; too loose for an access check. */
function normalizePath(p: string): string {
  return p.trim().replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
}

/** The path a gated tool call acts on, if its arguments name one. */
function toolTargetPath(args: Record<string, unknown> | undefined): string | null {
  const value = ['file_path', 'path', 'directory', 'dir_path', 'destination']
    .map((k) => args?.[k])
    .find((v) => typeof v === 'string' && v.trim());
  return typeof value === 'string' ? value : null;
}

/**
 * Whether a path-access request backs the call this chat just allowed — the same
 * path, or a folder holding it. Only then may the prompt read as a follow-up.
 */
export function isPathAccessFollowUp(
  notifications: GaiaNotification[],
  sessionId: string,
  args: unknown,
): boolean {
  const previous = notifications.find((n) => n.type === 'permission_request' && n.sessionId === sessionId);
  if (!previous || previous.response !== 'allow' || previous.tool === PATH_ACCESS_TOOL) return false;
  const acted = toolTargetPath(previous.toolArgs);
  const { path } = (args ?? {}) as { path?: unknown };
  if (!acted || typeof path !== 'string' || !path.trim()) return false;
  const a = normalizePath(acted);
  const p = normalizePath(path);
  if (a === p || a.startsWith(`${p}/`)) return true;
  // A relative argument resolves against a directory the prompt doesn't show.
  const relative = !/^([a-z]:)?\//.test(a) && !a.startsWith('~');
  return relative && p.endsWith(`/${a.replace(/^\.\//, '')}`);
}

export function requiresFreshConsent(tool: string | undefined): boolean {
  return tool === 'share_engineering_context'
    || tool === 'append_engineering_context'
    || tool === 'approve_engineering_code'
    || tool === PATH_ACCESS_TOOL
    || tool === PROJECT_TRUST_TOOL;
}

/**
 * How many earlier prompts in this chat asked the same thing and were allowed:
 * same tool, same "always" scope, same risk. Only counts when "always" is on
 * offer, so the prompt can point at it instead of asking a tenth time.
 */
export function repeatedAllowCount(notifications: GaiaNotification[], prompt: GaiaNotification): number {
  if (!prompt.alwaysScope || !prompt.sessionId || requiresFreshConsent(prompt.tool)) return 0;
  if (prompt.risk === 'destructive') return 0;
  return notifications.filter((n) =>
    n.id !== prompt.id
    && n.type === 'permission_request'
    && n.sessionId === prompt.sessionId
    && n.response === 'allow'
    && n.tool === prompt.tool
    && n.alwaysScope === prompt.alwaysScope
    && n.risk === prompt.risk
  ).length;
}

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
}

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

  dismiss: (id) =>
    set((state) => ({
      notifications: state.notifications.map((n) =>
        n.id === id ? { ...n, dismissed: true } : n
      ),
    })),

  markRead: (id) =>
    set((state) => ({
      notifications: state.notifications.map((n) =>
        n.id === id ? { ...n, read: true } : n
      ),
    })),

  markAllRead: () =>
    set((state) => ({
      notifications: state.notifications.map((n) => ({ ...n, read: true })),
    })),

  clearAll: () => set({ notifications: [] }),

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

  respondToPermission: async (id, decision) => {
    const notification = get().notifications.find((n) => n.id === id);
    if (!notification) throw new Error('That permission request is no longer pending.');
    const allow = decision !== 'deny';
    const always = (decision === 'always' || decision === 'always_everywhere') && !requiresFreshConsent(notification.tool);
    const everywhere = always && decision === 'always_everywhere';
    const electronApi = window.gaiaAPI;
    if (notification.sessionId) {
      await confirmTool(notification.sessionId, allow, { always, confirmId: notification.confirmId, ...(everywhere ? { everywhere } : {}) });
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
      .filter((n) => n.type === 'permission_request' && n.sessionId && !n.response && !n.dismissed)
      .map((n) => n.sessionId as string)
  )].sort();

// ── Chat alert settings (#5226) ──────────────────────────────────────────

/** The chat events that can alert the user. */
export type AlertEvent = 'needs_approval' | 'question' | 'finished';
/** banner: OS notification plus badge; badge: counted on the tray/dock badge only. */
export type AlertMode = 'banner' | 'badge' | 'off';

export interface AlertSettings {
  modes: Record<AlertEvent, AlertMode>;
  /** A short chime with each alert. */
  sound: boolean;
  /** Flash the taskbar button when an alert fires and GAIA isn't focused. */
  flash: boolean;
  /** Hold off idle sleep while a chat turn runs (desktop app). */
  keepAwake: boolean;
  /** On battery, stop holding off sleep below this percent; 0 never stops. */
  batteryFloor: number;
}

export const ALERT_SETTINGS_KEY = 'gaia_alert_settings';

export const DEFAULT_ALERT_SETTINGS: AlertSettings = {
  modes: { needs_approval: 'banner', question: 'banner', finished: 'banner' },
  sound: false,
  flash: true,
  keepAwake: true,
  batteryFloor: 20,
};

const ALERT_MODES: readonly AlertMode[] = ['banner', 'badge', 'off'];

/** Saved settings over the defaults; an unreadable or invalid value is reported and replaced. */
export function loadAlertSettings(): AlertSettings {
  let raw: string | null = null;
  try {
    raw = localStorage.getItem(ALERT_SETTINGS_KEY);
  } catch (err) {
    console.warn('[alerts] Notification settings unreadable (site data blocked); using defaults.', err);
    return DEFAULT_ALERT_SETTINGS;
  }
  if (!raw) return DEFAULT_ALERT_SETTINGS;
  let saved: Partial<AlertSettings>;
  try {
    saved = JSON.parse(raw);
  } catch (err) {
    console.warn('[alerts] Saved notification settings are corrupt; using defaults.', err);
    return DEFAULT_ALERT_SETTINGS;
  }
  const modes = { ...DEFAULT_ALERT_SETTINGS.modes };
  for (const event of Object.keys(modes) as AlertEvent[]) {
    const m = saved.modes?.[event];
    if (m !== undefined && ALERT_MODES.includes(m)) modes[event] = m;
    else if (m !== undefined) console.warn(`[alerts] Ignored unknown mode ${String(m)} for ${event}.`);
  }
  const bool = (v: unknown, d: boolean) => (typeof v === 'boolean' ? v : d);
  const floor = saved.batteryFloor;
  return {
    modes,
    sound: bool(saved.sound, DEFAULT_ALERT_SETTINGS.sound),
    flash: bool(saved.flash, DEFAULT_ALERT_SETTINGS.flash),
    keepAwake: bool(saved.keepAwake, DEFAULT_ALERT_SETTINGS.keepAwake),
    batteryFloor: typeof floor === 'number' && floor >= 0 && floor <= 100
      ? floor : DEFAULT_ALERT_SETTINGS.batteryFloor,
  };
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
