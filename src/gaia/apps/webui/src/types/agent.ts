// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Notification types, and the slice of the Electron preload API the UI uses. */

import type { SkillCard } from './skillCard';
import type { GaiaBrowserPaneAPI } from '../../services/browser-pane/contract';

import type { AutomationDelivery } from '../services/automationsApi';

// ── Notification Types ───────────────────────────────────────────────────

export type NotificationType =
  | 'permission_request'
  | 'policy_alert'
  | 'security_alert'
  | 'status_change'
  | 'info'
  | 'error'
  | 'automation';
export type NotificationPriority = 'low' | 'medium' | 'high' | 'critical';

export interface GaiaNotification {
  id: string;
  type: NotificationType;
  agentId: string;
  agentName: string;
  title: string;
  message: string;
  timestamp: number;
  read: boolean;
  dismissed: boolean;
  priority: NotificationPriority;
  /** For permission_request type. */
  tool?: string;
  toolArgs?: Record<string, unknown>;
  /** Chat session that raised the request; "always allow" grants are scoped to it. */
  sessionId?: string;
  /** Echoed back on the answer so a late click cannot answer a newer prompt. */
  confirmId?: string;
  /** What "always allow" would grant, e.g. `gh issue list`; absent means it is not offered. */
  alwaysScope?: string;
  /** `alwaysScope` in plain words, e.g. "editing notes.txt". */
  alwaysLabel?: string;
  /** The wider "changes to files in <folder>" the same card also offers. */
  changesScope?: string;
  /** The added skill whose command this is, or whose sign-in was lost. */
  skill?: SkillCard;
  /** What the command does, in the skill's reviewed words or the model's own. */
  inWords?: { text: string; by: 'review' | 'model'; showCommand: boolean };
  /** The tool in plain words, e.g. "writing file". */
  toolLabel?: string;
  /** The connector an MCP call reaches: its raw id, display label and the server's tool name. */
  mcpServer?: string;
  mcpServerLabel?: string;
  mcpTool?: string;
  /** What the call does (read / write / execute / destructive), from the backend's call_risk. */
  risk?: string;
  /** The agent's own one-line description of the call, shown when no args came with it. */
  summary?: string;
  /** A path-access prompt backing the call just allowed, so it reads as a follow-up. */
  pathFollowUp?: boolean;
  /** A re-run of a call the user declined: what the card says, in place of its usual question. */
  rerunQuestion?: string;
  /** Why Auto mode asked about this call instead of running it. */
  autoReason?: string;
  /** Which kind of reason, so a fixed one is shown in the user's language. */
  autoReasonCode?: string;
  /** For a check that couldn't run, what went wrong. */
  autoReasonDetail?: string;
  /** For policy_alert type. */
  decision?: string;
  reason?: string;
  ruleIds?: string[];
  policyVersion?: string;
  receiptId?: string;
  /** For automation type: the delivery it shows. */
  automation?: AutomationDelivery;
  /** For a device pairing notice: the paired device the Review and Deny actions act on. */
  deviceId?: string;
  actions?: string[];
  timeoutSeconds?: number;
  /** When the prompt times out, in ms since the epoch. */
  expiresAt?: number;
  /** Response (after user action). */
  response?: 'allow' | 'deny';
  respondedAt?: number;
}

// ── Electron Preload API ─────────────────────────────────────────────────

/** Desktop-app settings saved by the tray (services/tray-manager.cjs). */
export interface TraySettings {
  /** Closing the window hides it; GAIA keeps running in the tray. */
  minimizeToTray: boolean;
  /** Every launch starts with the window hidden. */
  startMinimized: boolean;
  /** GAIA starts when the user signs in. */
  startOnLogin: boolean;
}

/** Whether this desktop shows tray icons (stock GNOME doesn't); checked once at startup. */
export interface TrayHost {
  available: boolean;
  reason: null | 'checking' | 'no-host' | 'check-failed';
}

export interface TrayConfig {
  tray: TraySettings;
  host: TrayHost;
}

export interface TrayChatRef {
  id: string;
  title: string;
}

/** What GAIA is doing, sent to the tray (validated by services/tray-state.cjs). */
export interface TrayActivity {
  backendConnected: boolean;
  /** null until the first status read answers. */
  modelServerRunning: boolean | null;
  /** The loaded chat model; `where` is GPU/NPU/CPU, or "cloud" for a hosted model. */
  model: { name: string; where: string | null } | null;
  /** What the model is doing while the answer waits on it, e.g. "Loading X into memory". */
  waitingOnModel: string | null;
  running: TrayChatRef[];
  needsYou: Array<TrayChatRef & { reason: 'approval' | 'answer' }>;
  recent: TrayChatRef[];
  /** The window shows setup: chats and Settings can't open until it's done. */
  setupRunning: boolean;
}

/** A tray menu action for the window to carry out. */
export type TrayCommand =
  | { type: 'open-chat'; sessionId: string }
  | { type: 'new-chat' }
  | { type: 'open-settings'; section: 'general' }
  | { type: 'refresh-status' };

/** services/backend-supervisor.cjs state, plus the API base for its port. */
export interface BackendLifecycle {
  status: 'running' | 'restarting' | 'stopped';
  port: number | null;
  /** When this outage began (ms epoch), or null while running. */
  since: number | null;
  attempt: number;
  maxRestarts: number;
  /** When the next try starts, or null while one is starting. */
  nextAttemptAt: number | null;
  lastExit: { code: number | null; signal: string | null } | null;
  lastError: string | null;
  /** The damaged file keeping GAIA from starting; a retry can't help, a repair can. */
  damagedFile?: DamagedFile | null;
  apiBase: string | null;
}

/** services/damaged-file.cjs: a damaged file in the GAIA home. */
export interface DamagedFile {
  kind: 'chats' | 'settings';
  path: string;
  /** The parser's own words, in English. */
  reason: string;
}

/** What setting a damaged file aside did. */
export interface DamagedFileRepair {
  kind: DamagedFile['kind'];
  /** Where the damaged file is now; null when it was not damaged after all. */
  keptAt: string | null;
  /** How many chats and messages came back. */
  chats: number;
  messages: number;
}

/** The part of window.gaiaAPI (preload.cjs) the UI calls. Present only in Electron. */
export interface GaiaElectronAPI {
  notification: {
    /** Each `on*` returns its unsubscribe. */
    onPermissionRequest: (cb: (data: GaiaNotification) => void) => () => void;
    respondPermission: (id: string, action: 'allow' | 'deny', remember: boolean) => Promise<void>;
    onNotification: (cb: (data: GaiaNotification) => void) => () => void;
    /** OS banner; a click opens its chat, or the notifications without one. Resolves false when the OS has no notifications. */
    show: (payload: { title: string; body: string; sessionId?: string }) => Promise<boolean>;
    /** Flash the taskbar button until the window is focused. */
    flash: () => Promise<boolean>;
    /** Chats needing the user, shown on the tray / dock badge. */
    setAttentionCount: (count: number) => Promise<void>;
  };
  power: {
    setKeepAwake: (on: boolean) => Promise<boolean>;
  };
  dialog: {
    /** The OS folder picker. Resolves the chosen absolute path, or null when cancelled. */
    pickFolder: (defaultPath?: string) => Promise<string | null>;
  };
  feedback?: {
    /** A picture of GAIA's own window, without browser pane pages, as a JPEG data URL. */
    captureWindow: () => Promise<string>;
  };
  /** GAIA's backend process, as services/backend-supervisor.cjs sees it. */
  backend: {
    getState: () => Promise<BackendLifecycle>;
    /** Restart GAIA: start the backend now, with a fresh restart budget. */
    restart: () => Promise<BackendLifecycle>;
    /** Set the damaged file aside, recovering the chats it still holds. */
    repairDamaged: () => Promise<DamagedFileRepair>;
    /** Returns an unsubscribe function. */
    onState: (cb: (state: BackendLifecycle) => void) => () => void;
  };
  tray: {
    getConfig: () => Promise<TrayConfig>;
    /** Resolves with the saved config; rejects with why it couldn't be saved. */
    setConfig: (cfg: { tray: Partial<TraySettings> }) => Promise<TrayConfig>;
    setActivity: (activity: TrayActivity) => Promise<void>;
    /** Returns an unsubscribe function. */
    onCommand: (cb: (command: TrayCommand) => void) => () => void;
    /** `session:<id>` when an OS banner for that chat is clicked. */
    onNavigate: (cb: (target: string) => void) => () => void;
  };
}

// Augment Window to include gaiaAPI when running in Electron
/** window.gaiaWindow (preload.cjs): how the desktop app's window frame is drawn. */
export interface GaiaWindowFrame {
  titleBar: 'mac' | 'overlay' | 'native';
  setColors: (colors: { color: string; symbolColor: string }) => Promise<boolean>;
  /** Missing in a desktop app older than this page. */
  quit?: () => Promise<void>;
  /** Missing in a desktop app older than this page. */
  draftsChanged?: () => void;
}

/** FAILURE_REASONS in services/backend-installer.cjs. */
export type EngineInstallReason = 'disk' | 'network' | 'tls' | 'locked' | 'daemon';

export interface EngineInstallError {
  stage: string | null;
  reason: EngineInstallReason | null;
  /** The installer's own first line, in English. */
  message: string;
  logTail: string[];
  /** After a failed update: the version GAIA can go back to. */
  previousVersion?: string | null;
  /** After a 'locked' failure on Windows: the programs holding GAIA's files, or null when unknown. */
  lockedBy?: EngineLockHolder[] | null;
  /** The damaged settings file that stopped the agent update. */
  damagedFile?: DamagedFile | null;
}

/** services/lock-holders.cjs summarizeHolders(): one program holding GAIA's files open. */
export interface EngineLockHolder {
  pid: number;
  /** Executable name, e.g. "gaia.exe". */
  name: string | null;
  /** Executable path; null when Windows won't say (another user's or an elevated process). */
  path: string | null;
  /** The folder holding its `.gaia`, else its own folder. */
  folder: string | null;
  /** A GAIA process outside this app, which the app may close when asked. */
  isGaia: boolean;
}

/** services/engine-install.cjs: where the backend install has got to. */
export interface EngineInstallStatus {
  phase: 'running' | 'failed';
  stage: string | null;
  /** 0-100, or null for a stage with no percent to report. */
  percent: number | null;
  message: string;
  error: EngineInstallError | null;
}

/** window.gaiaInstall (preload.cjs). */
export interface GaiaInstallBridge {
  onProgress: (cb: (status: EngineInstallStatus) => void) => () => void;
  status: () => Promise<EngineInstallStatus>;
  /** Resolves false when no failed install is waiting. */
  retry: () => Promise<boolean>;
  /** Past a failed agent update only; resolves false for any other failure. */
  continueWithoutAgentUpdate: () => Promise<boolean>;
  /** Installs the version before a failed update; the app restarts into it. */
  revert: () => Promise<boolean>;
  /** Ends the GAIA processes in error.lockedBy and installs again; false when that isn't on offer. */
  closeLockingPrograms: () => Promise<boolean>;
  openLogFile: () => Promise<{ ok: boolean; message: string | null }>;
}

/** The terminal panel's shells, run by the desktop app (services/terminal-manager.cjs). */
export interface GaiaTerminalBridge {
  open: (options: { cwd?: string; cols: number; rows: number }) => Promise<{
    id: string;
    shellName: string;
    cwd: string;
    /** False when the shell can't report when a command ends. */
    integrated: boolean;
  }>;
  write: (id: string, data: string) => void;
  resize: (id: string, cols: number, rows: number) => void;
  close: (id: string) => Promise<void>;
  onData: (cb: (event: { id: string; data: string }) => void) => () => void;
  onExit: (cb: (event: { id: string; exitCode: number }) => void) => () => void;
  /** Say whether GAIA may run its commands here; resolves the ones it already has. */
  agentRuns: (enabled: boolean) => Promise<AgentTerminalRun[]>;
  onAgent: (cb: (event: AgentTerminalEvent) => void) => () => void;
}

/** One of GAIA's commands that the desktop app is running or has just run. */
export interface AgentTerminalRun {
  id: string;
  sessionId: string;
  display: string;
  running: boolean;
  exitCode: number | null;
  stopped: boolean;
  /** Its screen so far, for a reloaded window to show again. */
  screen: string;
}

export type AgentTerminalEvent =
  | { kind: 'start'; id: string; sessionId: string; display: string }
  | { kind: 'end'; id: string; exitCode: number | null; stopped: boolean }
  | { kind: 'reveal'; id: string | null; sessionId?: string };

declare global {
  interface Window {
    gaiaTerminal?: GaiaTerminalBridge;
    gaiaAPI?: GaiaElectronAPI;
    gaiaWindow?: GaiaWindowFrame;
    gaiaBrowserPane?: GaiaBrowserPaneAPI;
    gaiaInstall?: GaiaInstallBridge;
  }
}
