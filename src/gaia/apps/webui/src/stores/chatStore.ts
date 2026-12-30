// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Zustand store for GAIA Agent UI state. */

import type { HeldPane } from './browserPaneStore';
import { interruptedDrafts, type Interrupted } from '../utils/interruptedDrafts';
import type { ElementChipState } from './pickedElementsStore';
import { isResearchMessage } from '../utils/research';
import { nextActivity } from '../utils/runActivity';
import { create } from 'zustand';
import * as api from '../services/api';
import type { ActiveRuns, AwaitingUser, RunActivity, Session, Message, Document, AgentStep, SystemStatus, AgentInfo, RenderCardData, PermissionMode, ProviderId, FoundItem } from '../types';
import { applyTheme, resolveTheme, syncTitleBar, type ThemePreference } from '../utils/theme';
import { DEFAULT_CUSTOM, PALETTE_IDS, applyPalette, isHexColor, type CustomColors, type PaletteId } from '../utils/palette';
import { log } from '../utils/logger';
import { MOBILE_MAX_PX } from '../utils/constants';
import { asEyesMood, type EyesMood } from '../utils/gaiaEyes';
import { addCard } from '../utils/connectCards';
import { DEFAULT_LOCALE, applyLocale, isLocaleCode, matchLocale } from '../i18n/registry';
import { restore as restoreQueues, type QueuedMessage } from '../utils/messageQueue';
import { chatDraftKey, clearSavedDraft } from '../utils/savedDraft';

/** Settings sections, in the order the settings nav shows them. */
export type SettingsSection =
    | 'general'
    | 'setup'
    | 'agent'
    | 'model'
    | 'features'
    | 'images'
    | 'permissions'
    | 'skills'
    | 'connectors'
    | 'messaging'
    | 'devices'
    | 'automations'
    | 'memory'
    | 'browser'
    | 'privacy'
    | 'notifications'
    | 'voice'
    | 'advanced'
    | 'developer'
    | 'about';

export interface SettingsJump {
    section: SettingsSection;
    /** CSS selector for the setting inside that section. */
    target: string;
    /** The tab that sent the user here, offered as the way back; none from outside Settings. */
    from?: SettingsSection;
    /** Name of the provider the add-provider form should start on. */
    addProvider?: string;
}

/**
 * Read a UI preference, saying so when the store is unreadable.
 *
 * Storage throws in private-browsing and sandboxed-iframe contexts; the
 * preference is cosmetic, so the default stands in rather than failing the
 * whole store's construction -- but never without a trace.
 */
function sameIds(a: readonly string[], b: readonly string[]): boolean {
    return a.length === b.length && a.every((id) => b.includes(id));
}

/** `runs` without the chats whose turn is over; the same object when there are none. */
function withoutEnded(runs: ActiveRuns, ended: (id: string) => boolean): ActiveRuns {
    if (!runs.session_ids.some(ended)) return runs;
    const keep = <T,>(map: Record<string, T>) => Object.fromEntries(Object.entries(map).filter(([id]) => !ended(id)));
    return {
        session_ids: runs.session_ids.filter((id) => !ended(id)),
        queued: runs.queued.filter((id) => !ended(id)),
        awaiting_user: keep(runs.awaiting_user),
        activity: keep(runs.activity ?? {}),
    };
}

export function readPref(key: string, fallback: string): string {
    if (typeof window === 'undefined') return fallback;
    try {
        return localStorage.getItem(key) || fallback;
    } catch (err) {
        log.system.warn(
            `Preference "${key}" unreadable, using "${fallback}". ` +
                'localStorage is blocked -- check private-browsing or site-data settings.',
            err,
        );
        return fallback;
    }
}

/** The stored appearance; nothing saved, or anything unrecognised, follows the OS. */
function readThemePreference(): ThemePreference {
    const v = readPref('gaia-chat-theme', 'system');
    return v === 'light' || v === 'dark' ? v : 'system';
}

/** The saved palette; anything unrecognised reads as the default look. */
export function readPalette(): PaletteId {
    const v = readPref('gaia-chat-palette', 'default');
    return (PALETTE_IDS.has(v) ? v : 'default') as PaletteId;
}

/** The saved custom colors, or the starting pair when none or a broken value is saved. */
export function readCustomColors(): CustomColors {
    try {
        const saved = JSON.parse(readPref('gaia-chat-custom-colors', 'null')) as Partial<CustomColors> | null;
        if (saved && isHexColor(saved.accent) && isHexColor(saved.base)) return { accent: saved.accent, base: saved.base };
    } catch (err) {
        log.system.warn('Saved custom colors unreadable; starting from the default pair.', err);
    }
    return DEFAULT_CUSTOM;
}

const LOCALE_KEY = 'gaia-chat-locale';

/**
 * The saved interface language; anything unregistered reads as English. With
 * nothing saved (a first run), the PC's own language when GAIA has it.
 */
export function readLocale(): string {
    const v = readPref(LOCALE_KEY, '');
    if (v) {
        if (isLocaleCode(v)) return v;
        log.system.warn(`Saved interface language "${v}" is not a registered locale; using English.`);
        return DEFAULT_LOCALE;
    }
    const system = typeof navigator === 'undefined' ? [] : (navigator.languages?.length ? navigator.languages : [navigator.language]);
    for (const tag of system) {
        const code = matchLocale(tag ?? '');
        if (code) return code;
    }
    return DEFAULT_LOCALE;
}

/** Persist a UI preference. Never throws: a zustand setter must still update state. */
export function writePref(key: string, value: string): boolean {
    try {
        localStorage.setItem(key, value);
        return true;
    } catch (err) {
        log.system.warn(
            `Preference "${key}" not saved -- it will reset on reload. ` +
                'localStorage is blocked -- check private-browsing or site-data settings.',
            err,
        );
        return false;
    }
}

const QUEUES_KEY = 'gaia-chat-message-queues';
const QUEUES_RETURNING_KEY = 'gaia-chat-queues-returning-to-draft';
// If saving Stop fails, don't put that chat's sendable queue back on disk.
const memoryOnlyQueues = new Set<string>();
// Whether each chat seen so far is private. Remembered, as a later list can miss one.
const chatPrivacy = new Map<string, boolean>();
// Messages read from disk, which stay there until their chat is known.
const savedMessageIds = new Set<number>();

function learnPrivacy(sessions: Session[]): void {
    for (const s of sessions) chatPrivacy.set(s.id, !!s.private);
}

/** Save the queues of all but private chats. A chat not listed yet keeps only what was already saved. */
function writeQueues(queues: Record<string, QueuedMessage[]>, sessions: Session[]): void {
    learnPrivacy(sessions);
    const saved: Record<string, QueuedMessage[]> = {};
    for (const [id, queue] of Object.entries(queues)) {
        if (memoryOnlyQueues.has(id) || chatPrivacy.get(id)) continue;
        const kept = chatPrivacy.has(id) ? queue : queue.filter((m) => savedMessageIds.has(m.id));
        if (kept.length) saved[id] = kept;
    }
    writePref(QUEUES_KEY, JSON.stringify(saved));
}

/** Save again when a chat with a waiting queue is first listed, turns private, or stops being private. */
function savePrivacy(queues: Record<string, QueuedMessage[]>, sessions: Session[]): void {
    const changed = sessions.some((s) => queues[s.id] && chatPrivacy.get(s.id) !== !!s.private);
    learnPrivacy(sessions);
    if (changed) writeQueues(queues, sessions);
}

function readQueuesReturningToDraft(): string[] {
    try {
        const saved: unknown = JSON.parse(readPref(QUEUES_RETURNING_KEY, '[]'));
        if (Array.isArray(saved) && saved.every((id) => typeof id === 'string')) return saved;
        log.system.warn('Saved queue stop requests are not a list of chat IDs.');
    } catch (err) {
        log.system.warn('Could not read saved queue stop requests.', err);
    }
    return [];
}

/** Queued messages saved before a reload; unreadable ones are reported, not guessed at. */
function readQueues(): Record<string, QueuedMessage[]> {
    try {
        const queues = restoreQueues(JSON.parse(readPref(QUEUES_KEY, '{}')));
        for (const m of Object.values(queues).flat()) savedMessageIds.add(m.id);
        return queues;
    } catch (err) {
        log.system.warn('Saved queued messages unreadable; starting with none.', err);
        return {};
    }
}

export interface DraftChoices {
    draftPermissionMode: PermissionMode;
    draftPermissionModeChosen: boolean;
    draftFolder: string | null;
    draftDocumentIds: string[];
    draftInternet: boolean;
    researchOn: boolean;
}

export function draftChoices(): DraftChoices {
    const s = useChatStore.getState();
    return {
        draftPermissionMode: s.draftPermissionMode,
        draftPermissionModeChosen: s.draftPermissionModeChosen,
        draftFolder: s.draftFolder,
        draftDocumentIds: s.draftDocumentIds,
        draftInternet: s.draftInternet,
        researchOn: researchOn(s, null),
    };
}

/** Strictest first. */
const MODE_ORDER: PermissionMode[] = ['ask', 'auto', 'workspace', 'full_access'];

/** Restore the original request and its restrictions in one store update, under any choices made since. */
export function restoreDraftChoices(choices: DraftChoices, privateChat: boolean) {
    useChatStore.setState((s) => {
        const draftFolder = s.draftFolder ?? choices.draftFolder;
        // Only a mode the user picked may be looser than the current one: never than a newer pick, nor on another folder.
        const keep = choices.draftPermissionModeChosen && !s.draftPermissionModeChosen && draftFolder === choices.draftFolder;
        const mode = keep || MODE_ORDER.indexOf(choices.draftPermissionMode) < MODE_ORDER.indexOf(s.draftPermissionMode)
            ? choices.draftPermissionMode : s.draftPermissionMode;
        return {
            draftPermissionMode: mode,
            draftPermissionModeChosen: s.draftPermissionModeChosen || choices.draftPermissionModeChosen || mode !== s.defaultPermissionMode,
            draftFolder,
            draftDocumentIds: s.draftDocumentIds.length ? s.draftDocumentIds : choices.draftDocumentIds,
            draftUploadNames: s.draftDocumentIds.length ? s.draftUploadNames : new Map(),
            draftInternet: s.draftInternet && choices.draftInternet,
            draftPrivate: privateChat || s.draftPrivate,
            research: choices.researchOn ? { ...s.research, [NEW_CHAT_RESEARCH]: true } : s.research,
        };
    });
}

export interface DraftBrowser {
    pane?: HeldPane;
    elements?: ElementChipState[];
}

export interface PendingPrompt {
    sessionId: string;
    memoryOnly?: boolean;
    text: string;
    /** Desktop pages can only be used while the chat is visible. */
    browser?: boolean;
    /** Browser follow-ups can enter the text queue only once the page request has started. */
    followUps?: string[];
    /** Its chat has scheduled the send; New chat can still take it back until then. */
    sending?: boolean;
}

/** A question the agent is blocked on; `expiresAt` is when the backend stops waiting (ms), or null. */
export interface QuestionOption {
    value: string;
    label: string;
}

export interface LiveQuestion {
    sessionId: string;
    /** When this window was told of it (ms). */
    openedAt: number;
    expiresAt: number | null;
    /** Lets the message box answer it: the choices, and whether any text will do. */
    options?: QuestionOption[];
    allowFreeText?: boolean;
    sensitive?: boolean;
}

/** One stage of a recording: 0 running, 1 done, 2 skipped. */
export interface RecordingStage {
    state: number;
    percent?: number;
    etaSeconds?: number;
}

/** One section of a recording, read while the rest are still being read. */
export interface RecordingSection {
    section: number;
    sections: number;
    start: string;
    end: string;
    summary: string;
    items: FoundItem[];
}

interface ChatState {
    /** Registered agents; Settings → Connectors grants scopes to them. */
    agents: AgentInfo[];
    setAgents: (agents: AgentInfo[]) => void;

    // Sessions
    sessions: Session[];
    currentSessionId: string | null;
    /** IDs of sessions whose backend delete is in flight; polls must not resurrect them. */
    pendingDeleteIds: string[];
    setSessions: (sessions: Session[], read?: number) => void;
    setCurrentSession: (id: string | null) => void;
    addSession: (session: Session) => void;
    removeSession: (id: string) => void;
    /** A chat the server no longer has (deleted from another window, the TUI, the API or retention): drop it, and leave it when it is open. */
    closeDeletedSession: (id: string) => void;
    updateSessionInList: (id: string, updates: Partial<Session>) => void;
    addPendingDelete: (id: string) => void;
    removePendingDelete: (id: string) => void;
    /** Session IDs with a chat turn still running server-side (#1580).
     *  Backend-truth (polled from /api/chat/active), so it survives
     *  navigating away, refresh, and revisit — drives the sidebar's
     *  "still running" spinner on backgrounded sessions. */
    runningSessionIds: string[];
    setRunningSessions: (ids: string[]) => void;
    /** Chats waiting in line for the model, first to run next first (#5226). */
    queuedSessionIds: string[];
    /** Chats whose running turn is paused on a permission prompt or a question (#5221). */
    awaitingBySession: Record<string, AwaitingUser>;
    /** What each running chat is doing (#5221's poll carries it). An entry keeps its identity until it changes. */
    activityBySession: Record<string, RunActivity>;
    /** When the last applied GET /api/chat/active was sent (ms); 0 before the first, or while GAIA is unreachable. */
    activeRunsAt: number;
    /** Apply one GET /api/chat/active poll, sent at `requestedAt` and answered at `answeredAt`. */
    setActiveRuns: (runs: ActiveRuns, requestedAt: number, answeredAt?: number) => void;
    /** When this window saw each chat's last turn end; a poll sent before that can't bring the turn back. */
    turnEnds: Record<string, number>;
    /** The chat's turn ended: it stops counting as running now, not at the next poll. */
    endRun: (sessionId: string) => void;
    /** GAIA is unreachable: show no chat running, and treat none as idle until a poll lands. */
    loseActiveRuns: () => void;
    /** Messages typed while a chat answered, by chat. Each goes out when that
     *  chat's turn ends, open or not, and survives a reload. */
    messageQueues: Record<string, QueuedMessage[]>;
    updateQueue: (sessionId: string, fn: (items: QueuedMessage[]) => QueuedMessage[]) => void;
    /** Chats whose queued message found the chat busy, waiting a moment before trying again. */
    queueHolds: Record<string, boolean>;
    setQueueHold: (sessionId: string, hold: boolean) => void;
    /** Stop returns these chats' pending messages to the composer instead of sending them. */
    queuesReturningToDraft: string[];
    setQueueReturningToDraft: (sessionId: string, returning: boolean) => boolean;

    // Messages (for current session)
    messages: Message[];
    setMessages: (messages: Message[]) => void;
    addMessage: (message: Message) => void;
    removeMessage: (id: number) => void;
    removeMessagesFrom: (id: number) => void;

    // Streaming state
    isStreaming: boolean;
    streamingContent: string;
    setStreaming: (streaming: boolean) => void;
    setStreamContent: (content: string) => void;
    clearStreamContent: () => void;
    /** Atomically clear all streaming state (streaming flag, content, steps).
     *  Used when switching sessions so the incoming view never mirrors the
     *  previous session's in-flight stream (issue #1580). */
    resetStreaming: () => void;
    /** When each chat's running turn began, so its clock survives leaving the chat and the replay on return. */
    turnStarts: Record<string, number>;
    setTurnStart: (sessionId: string, at: number) => void;

    // Agent activity (steps during current response)
    agentSteps: AgentStep[];
    addAgentStep: (step: AgentStep) => void;
    updateLastAgentStep: (updates: Partial<AgentStep>) => void;
    /** Atomically append content to the last thinking step's detail.
     *  Reads + writes inside a single set() to avoid stale-read races. */
    appendThinkingContent: (content: string) => void;
    /** Update the last tool step (not the absolute last step). */
    updateLastToolStep: (updates: Partial<AgentStep>) => void;
    /** Note a skill_use event; with a step, add it before the running tool call that brought the skill in. */
    addSkillStep: (step: AgentStep | null) => void;
    /** Add a finished step before the running tool call it happened inside, so steps stay in time order. */
    addStepBeforeRunningCall: (step: AgentStep) => void;
    /** The running tool call's command printed these last lines; none is running, nothing changes. */
    setRunningToolOutput: (lines: string[]) => void;
    /** Counts skill_use events, so the session panel's Skills section re-reads mid-reply. */
    skillUses: number;
    clearAgentSteps: () => void;
    /** GAIA's reaction to her latest finished reply, and when it was set. It outlives the reply so a short one can't cut it off; the eyes play it only while fresh. */
    gaiaMood: { mood: EyesMood; at: number } | null;
    /** Note the reaction to a finished reply; null or a word the eyes can't draw is ignored. */
    setGaiaMood: (word: string | null | undefined) => void;
    /** What the model is doing right now, from the latest phase status event; null before one arrives. */
    liveStatus: string | null;
    /** The backend's phase for `liveStatus` (`loading_model`, `reasoning`, `tool`…); null when it sent none. */
    livePhase: string | null;
    setLiveStatus: (status: string | null, phase?: string | null) => void;
    /** Where the recording being worked on stands, by stage; null when there is none. */
    recordingStages: Record<number, RecordingStage> | null;
    setRecordingStage: (stage: number, report: RecordingStage) => void;
    /** Sections of the recording already read, by section number; null when none yet. */
    recordingSections: Record<number, RecordingSection> | null;
    addRecordingSection: (section: RecordingSection) => void;
    /** The run is blocked on the user's approval or answer, not on the model. */
    awaitingUser: boolean;
    setAwaitingUser: (awaiting: boolean) => void;
    /** Mid-run questions the agent is still blocked on, by request id. A card
     *  missing from here can no longer be answered. */
    liveQuestions: Record<string, LiveQuestion>;
    openQuestion: (
        requestId: string,
        sessionId: string,
        timeoutSeconds?: number | null,
        shape?: Pick<LiveQuestion, 'options' | 'allowFreeText' | 'sensitive'>,
    ) => void;
    closeQuestion: (requestId: string) => void;
    closeSessionQuestions: (sessionId: string) => void;
    /** What the user answered, by request id, so the card keeps it as a record; null hides a sensitive one. */
    questionAnswers: Record<string, string | null>;
    recordAnswer: (requestId: string, shown: string | null) => void;

    // Structured cards from tool_result.render events (issue #2108).
    // Accumulated during the stream, transferred onto the finalized
    // Message by ChatView (onDone/handleStop), then cleared — mirroring
    // the agentSteps lifecycle exactly.
    cards: RenderCardData[];
    appendCard: (card: RenderCardData) => void;
    clearCards: () => void;

    // Documents
    documents: Document[];
    /** False until the library first answers. An absent file isn't a deleted one before that. */
    documentsRead: boolean;
    setDocuments: (docs: Document[], read?: number) => boolean;

    // Connection / system status
    systemStatus: SystemStatus | null;
    backendConnected: boolean;
    setSystemStatus: (status: SystemStatus | null) => void;
    /** Forget a failed download on the server, then clear it from the status. */
    dismissDownloadFailure: (modelName: string) => Promise<void>;
    setBackendConnected: (connected: boolean) => void;
    /** A message got no start from GAIA in time; cleared once a status check answers. */
    backendStalled: boolean;
    /** No status yet: the window just opened, or GAIA answered without one, so it may still be starting. */
    awaitingStatus: boolean;
    setBackendStalled: (stalled: boolean) => void;

    // UI state
    /** What the user picked; `theme` is what is painted. */
    themePreference: ThemePreference;
    theme: 'light' | 'dark';
    showDocLibrary: boolean;
    showFileBrowser: boolean;
    /** The file browser was opened from the document library, so closing it goes back there. */
    fileBrowserFromLibrary: boolean;
    /** Open settings section, or null when settings is closed. */
    settingsSection: SettingsSection | null;
    /** Settings was opened without naming a section; a phone shows the section list first. */
    settingsList: boolean;
    /** Setup was asked to run again from Settings. */
    setupAgain: boolean;
    runSetupAgain: (on: boolean) => void;
    /** Provider tab Settings > Models > Model provider opens on; null follows the active model. */
    settingsProvider: ProviderId | null;
    /** The connector Settings › Connectors opens at, if one was asked for. */
    settingsConnector: string | null;
    /** A setting to scroll to in the open section, and the section that sent the user there. */
    settingsJump: SettingsJump | null;
    /** The section Settings was last closed on, so it reopens there this session. */
    lastSettingsSection: SettingsSection;
    showMemoryDashboard: boolean;
    showUsageDashboard: boolean;
    showSchedules: boolean;
    /** Permission mode picked on the new-chat screen, applied when the chat is created. */
    draftPermissionMode: PermissionMode;
    /** The user picked the draft mode on the chip; the configured default no longer moves it. */
    draftPermissionModeChosen: boolean;
    /** The mode a new chat starts in: `full_access` in config, else `ask_mode`, else auto. */
    defaultPermissionMode: PermissionMode;
    /** The backend has answered with the configured default; until then it is a guess. */
    defaultPermissionModeKnown: boolean;
    /** Library documents picked with no chat open; the next new chat starts with them. */
    draftDocumentIds: string[];
    /** Local names for uploads that the library hasn't confirmed yet. Never persisted in draft choices. */
    draftUploadNames: ReadonlyMap<string, string>;
    /** The next new chat is created private, so its first message is never remembered. */
    draftPrivate: boolean;
    /** First sends refused after their composer closed. */
    unsentDrafts: Interrupted[];
    /** The next new chat starts with the internet on; off keeps even its first turn offline. */
    draftInternet: boolean;
    /**
     * Research mode, per chat: while on, each message is sent as a `/research`
     * turn. The new-chat screen's choice is kept under `NEW_CHAT_RESEARCH`.
     */
    research: Record<string, boolean>;
    /** A folder the next new chat may read and write from its first message. */
    draftFolder: string | null;
    sidebarOpen: boolean;
    sidebarCollapsed: boolean;
    isLoadingMessages: boolean;
    /** A message queued for one chat; only that chat's view sends it. */
    pendingPrompt: PendingPrompt | null;
    setThemePreference: (pref: ThemePreference) => void;
    /** Interface language, a code registered in src/i18n/registry.ts. */
    locale: string;
    setLocale: (code: string) => void;
    /** Color palette; `default` is the built-in look. */
    palette: PaletteId;
    /** Whether chats show the icon GAIA picked; one the user chose always shows. */
    chatIcons: boolean;
    setChatIcons: (on: boolean) => void;
    customColors: CustomColors;
    setPalette: (palette: PaletteId) => void;
    setCustomColors: (colors: CustomColors) => void;
    /** Re-resolve a `system` preference after the OS appearance changed. */
    syncSystemTheme: () => void;
    setShowDocLibrary: (show: boolean) => void;
    /** Closing returns to the document library when that is where it was opened from. */
    setShowFileBrowser: (show: boolean) => void;
    /** Swap the document library for the file browser, to come back to on close. */
    openFileBrowserFromLibrary: () => void;
    /** Close the file browser without going back to the library, e.g. to start a chat. */
    leaveFileBrowser: () => void;
    openSettings: (section?: SettingsSection, provider?: ProviderId) => void;
    /** Open Settings › Connectors with *connectorId*'s tile open. */
    openConnectorSettings: (connectorId: string) => void;
    jumpToSetting: (jump: SettingsJump, provider?: ProviderId) => void;
    /** Phone: go back from the open section to the list. */
    showSettingsList: () => void;
    closeSettings: () => void;
    setShowMemoryDashboard: (show: boolean) => void;
    setShowUsageDashboard: (show: boolean) => void;
    setShowSchedules: (show: boolean) => void;
    /** The user's pick on the new-chat chip. */
    setDraftPermissionMode: (mode: PermissionMode) => void;
    /** Adopt the configured default; an untouched draft follows it. */
    setDefaultPermissionMode: (mode: PermissionMode) => void;
    /** After a chat is created: the next draft starts from the default again. */
    resetDraftPermissionMode: () => void;
    /** Another composer is taking over while its predecessor is still opening. */
    releaseDraftChoices: (keepPrivate?: boolean) => void;
    setDraftPrivate: (on: boolean) => void;
    setDraftInternet: (on: boolean) => void;
    /** `sessionId` null is the new-chat screen. */
    setResearch: (sessionId: string | null, on: boolean) => void;
    /**
     * A chat just started with *firstMessage*: it takes the new-chat screen's
     * Research choice only when that message went out as a research turn.
     */
    adoptDraftResearch: (sessionId: string, firstMessage: string) => void;
    setDraftFolder: (path: string | null) => void;
    addDraftDocuments: (ids: string[], uploaded?: { id: string; name: string }[]) => void;
    removeDraftDocument: (id: string) => void;
    clearDraftDocuments: () => void;
    setSidebarOpen: (open: boolean) => void;
    toggleSidebarCollapsed: () => void;
    setSidebarCollapsed: (collapsed: boolean) => void;
    setLoadingMessages: (loading: boolean) => void;
    setPendingPrompt: (prompt: PendingPrompt | null) => void;
}

const removedListeners = new Set<(id: string, chat?: Session) => void>();

/** Run `listener` with each chat's id, and what the list last said of it, when the user deletes it. Returns its unsubscribe. */
export function onSessionRemoved(listener: (id: string, chat?: Session) => void): () => void {
    removedListeners.add(listener);
    return () => removedListeners.delete(listener);
}

/** The sidebar's Memory, Usage, Scheduled tasks and Documents: opening one closes the others. */
const NO_DESTINATION = { showMemoryDashboard: false, showUsageDashboard: false, showSchedules: false, showDocLibrary: false };

/** The chat with the latest activity, where the view goes when the open one is deleted elsewhere. */
function mostRecentSession(sessions: Session[]): Session | null {
    let best: Session | null = null;
    for (const s of sessions) if (!best || s.updated_at > best.updated_at) best = s;
    return best;
}

/** The key in `research` for the new-chat screen, which has no session yet. */
export const NEW_CHAT_RESEARCH = '';

/** Whether research mode is on for *sessionId* (null: the new-chat screen). */
export function researchOn(state: Pick<ChatState, 'research'>, sessionId: string | null): boolean {
    return !!state.research[sessionId ?? NEW_CHAT_RESEARCH];
}

/** *steps* with *step* just before the last tool call if it is still running, else at the end. */
function beforeRunningCall(steps: AgentStep[], step: AgentStep): AgentStep[] {
    const next = [...steps];
    let at = next.length;
    for (let i = next.length - 1; i >= 0; i--) {
        if (next[i].type !== 'tool') continue;
        if (next[i].active) at = i;
        break;
    }
    next.splice(at, 0, step);
    return next;
}

// Reads from the chat, library and composer can complete in either order.
// A reply cannot replace a newer result or a local upload/removal. Starting
// a read alone does not invalidate an older one if the new request fails.
let documentRead = 0;
let appliedRead = 0;
export function startDocumentRead(): number {
    return ++documentRead;
}

// A poll and both model pickers read the same list. Even an unchanged
// poll confirms privacy, so an older reply must not restore a public row
// and cause savePrivacy to persist messages waiting in a private chat.
let sessionRead = 0;
let appliedSessionRead = 0;
export function startSessionRead(): number {
    return ++sessionRead;
}

/** Return the revision being replaced, or null if a newer read or a
 * local privacy change already took effect. A failed read changes nothing. */
export function acceptSessionRead(read: number): number | null {
    if (read < appliedSessionRead) return null;
    const previous = appliedSessionRead;
    appliedSessionRead = read;
    return previous;
}

export const useChatStore = create<ChatState>((set, get) => ({
    agents: [],
    setAgents: (agents) => set({ agents }),

    // Sessions
    sessions: [],
    currentSessionId: null,
    pendingDeleteIds: [],
    runningSessionIds: [],
    setRunningSessions: (ids) =>
        set((state) => {
            // Reference-stable update: skip the set() when the running set is
            // unchanged so the polled refresh doesn't re-render the sidebar.
            if (sameIds(state.runningSessionIds, ids)) return state;
            return { runningSessionIds: ids };
        }),
    queuedSessionIds: [],
    awaitingBySession: {},
    activityBySession: {},
    activeRunsAt: 0,
    turnEnds: {},
    endRun: (sessionId) =>
        set((state) => {
            const left = withoutEnded({
                session_ids: state.runningSessionIds, queued: state.queuedSessionIds, awaiting_user: state.awaitingBySession,
            }, (id) => id === sessionId);
            return {
                turnEnds: { ...state.turnEnds, [sessionId]: Date.now() },
                runningSessionIds: left.session_ids, queuedSessionIds: left.queued, awaitingBySession: left.awaiting_user,
            };
        }),
    setActiveRuns: (polled, requestedAt, answeredAt) =>
        set((state) => {
            const runs = withoutEnded(polled, (id) => requestedAt <= (state.turnEnds[id] ?? -1));
            const next: Partial<ChatState> = { activeRunsAt: requestedAt };
            if (!sameIds(state.runningSessionIds, runs.session_ids)) next.runningSessionIds = runs.session_ids;
            if (state.queuedSessionIds.join() !== runs.queued.join()) next.queuedSessionIds = runs.queued;
            if (JSON.stringify(state.awaitingBySession) !== JSON.stringify(runs.awaiting_user)) {
                next.awaitingBySession = runs.awaiting_user;
            }
            const activity = nextActivity(state.activityBySession, runs.activity ?? {}, requestedAt, answeredAt);
            if (activity !== state.activityBySession) next.activityBySession = activity;
            return next;
        }),
    loseActiveRuns: () =>
        set((state) => (state.runningSessionIds.length > 0
            ? { activeRunsAt: 0, runningSessionIds: [] }
            : { activeRunsAt: 0 })),
    messageQueues: readQueues(),
    updateQueue: (sessionId, fn) =>
        set((state) => {
            const before = state.messageQueues[sessionId] ?? [];
            const after = fn(before);
            if (after.length === before.length && after.every((m, i) => m === before[i])) return state;
            const messageQueues = { ...state.messageQueues };
            if (after.length) messageQueues[sessionId] = after;
            else delete messageQueues[sessionId];
            writeQueues(messageQueues, state.sessions);
            return { messageQueues };
        }),
    queueHolds: {},
    setQueueHold: (sessionId, hold) =>
        set((state) => {
            if (!!state.queueHolds[sessionId] === hold) return state;
            const queueHolds = { ...state.queueHolds };
            if (hold) queueHolds[sessionId] = true;
            else delete queueHolds[sessionId];
            return { queueHolds };
        }),
    queuesReturningToDraft: readQueuesReturningToDraft(),
    setQueueReturningToDraft: (sessionId, returning) => {
        const state = get();
        if (state.queuesReturningToDraft.includes(sessionId) === returning) return !memoryOnlyQueues.has(sessionId);
        const queuesReturningToDraft = returning
            ? [...state.queuesReturningToDraft, sessionId]
            : state.queuesReturningToDraft.filter((id) => id !== sessionId);
        const saved = writePref(QUEUES_RETURNING_KEY, JSON.stringify(queuesReturningToDraft));
        if (returning && !saved) {
            memoryOnlyQueues.add(sessionId);
            writeQueues(state.messageQueues, state.sessions);
        } else {
            memoryOnlyQueues.delete(sessionId);
        }
        set({ queuesReturningToDraft });
        return saved;
    },
    setSessions: (sessions, read = startSessionRead()) =>
        set((state) => {
            if (acceptSessionRead(read) === null) return state;
            savePrivacy(state.messageQueues, sessions);
            // Filter out any sessions that are pending backend deletion so poll
            // results don't resurrect sessions the user already deleted.
            return { sessions: sessions.filter((s) => !state.pendingDeleteIds.includes(s.id)) };
        }),
    // Opening a chat leaves Memory and closes Scheduled tasks.
    setCurrentSession: (id) => set(id
        ? { currentSessionId: id, showMemoryDashboard: false, showUsageDashboard: false, showSchedules: false }
        : { currentSessionId: id }),
    addSession: (session) =>
        set((state) => {
            savePrivacy(state.messageQueues, [session]);
            return { sessions: [session, ...state.sessions] };
        }),
    // Queued messages go with the chat when its pending delete commits; Undo keeps them queued.
    removeSession: (id) => {
        memoryOnlyQueues.delete(id);
        const chat = get().sessions.find((s) => s.id === id);
        set((state) => {
            const next: Partial<ChatState> = {
                sessions: state.sessions.filter((s) => s.id !== id),
                currentSessionId: state.currentSessionId === id ? null : state.currentSessionId,
                messages: state.currentSessionId === id ? [] : state.messages,
            };
            if (state.messageQueues[id]) {
                const messageQueues = { ...state.messageQueues };
                delete messageQueues[id];
                writeQueues(messageQueues, state.sessions);
                next.messageQueues = messageQueues;
            }
            if (state.queueHolds[id]) {
                const queueHolds = { ...state.queueHolds };
                delete queueHolds[id];
                next.queueHolds = queueHolds;
            }
            if (state.queuesReturningToDraft.includes(id)) {
                next.queuesReturningToDraft = state.queuesReturningToDraft.filter((sessionId) => sessionId !== id);
                writePref(QUEUES_RETURNING_KEY, JSON.stringify(next.queuesReturningToDraft));
            }
            return next;
        });
        for (const listener of removedListeners) listener(id, chat);
    },
    // A chat this window is deleting itself is left to that code and its Undo.
    closeDeletedSession: (id) => {
        const state = get();
        if (state.pendingDeleteIds.includes(id)) return;
        const known = state.sessions.some((s) => s.id === id);
        if (!known && state.currentSessionId !== id) return;
        const wasOpen = state.currentSessionId === id;
        const next = wasOpen ? mostRecentSession(state.sessions.filter((s) => s.id !== id && !state.pendingDeleteIds.includes(s.id))) : null;
        clearSavedDraft(chatDraftKey(id));
        state.removeSession(id);
        const patch: Partial<ChatState> = {};
        if (state.pendingPrompt?.sessionId === id) patch.pendingPrompt = null;
        if (next) patch.currentSessionId = next.id;
        if (Object.keys(patch).length) set(patch);
    },
    updateSessionInList: (id, updates) =>
        set((state) => {
            const sessions = state.sessions.map((s) => (s.id === id ? { ...s, ...updates } : s));
            if (updates.private !== undefined) {
                appliedSessionRead = startSessionRead();
                savePrivacy(state.messageQueues, sessions);
            }
            return { sessions };
        }),
    addPendingDelete: (id) =>
        set((state) => ({
            pendingDeleteIds: [...state.pendingDeleteIds, id],
        })),
    removePendingDelete: (id) =>
        set((state) => ({
            pendingDeleteIds: state.pendingDeleteIds.filter((pid) => pid !== id),
        })),

    // Messages
    messages: [],
    setMessages: (messages) => set({ messages }),
    addMessage: (message) =>
        set((state) => ({ messages: [...state.messages, message] })),
    removeMessage: (id) =>
        set((state) => ({ messages: state.messages.filter((m) => m.id !== id) })),
    removeMessagesFrom: (id) =>
        set((state) => {
            const idx = state.messages.findIndex((m) => m.id === id);
            if (idx === -1) return state;
            return { messages: state.messages.slice(0, idx) };
        }),

    // Streaming
    isStreaming: false,
    streamingContent: '',
    // A new turn starts without the last reply's mood, so its eyes react to the new message.
    setStreaming: (streaming) => set(streaming ? { isStreaming: true, gaiaMood: null } : { isStreaming: false }),
    setStreamContent: (content) => set({ streamingContent: content }),
    clearStreamContent: () => set({ streamingContent: '' }),
    turnStarts: {},
    setTurnStart: (sessionId, at) => set((state) => ({ turnStarts: { ...state.turnStarts, [sessionId]: at } })),
    resetStreaming: () => set({ isStreaming: false, streamingContent: '', agentSteps: [], cards: [], gaiaMood: null, liveStatus: null, livePhase: null, recordingStages: null, recordingSections: null, awaitingUser: false }),

    // Agent activity
    agentSteps: [],
    addAgentStep: (step) =>
        set((state) => ({
            agentSteps: [
                // A status or thought arriving mid-call doesn't end a running tool; its tool_end does.
                ...state.agentSteps.map((s) =>
                    s.active && s.type === 'tool' && step.type !== 'tool' && s.success == null && !s.result
                        ? s
                        : { ...s, active: false }),
                step,
            ],
        })),
    updateLastAgentStep: (updates) =>
        set((state) => {
            if (state.agentSteps.length === 0) return state;
            const steps = [...state.agentSteps];
            steps[steps.length - 1] = { ...steps[steps.length - 1], ...updates };
            return { agentSteps: steps };
        }),
    appendThinkingContent: (content) =>
        set((state) => {
            if (state.agentSteps.length === 0) return state;
            const steps = [...state.agentSteps];
            const last = steps[steps.length - 1];
            if (last.type !== 'thinking') return state;
            const prior = last.detail ?? '';
            // Streamed pieces carry their own spacing; a closed thought ends with a break, as in consolidateSteps.
            const gap = !last.active && last.latencyMs != null && /\S$/.test(prior) && /^\S/.test(content) ? '\n\n' : '';
            steps[steps.length - 1] = {
                ...last,
                detail: prior + gap + content,
                active: true,
                latencyMs: undefined,
            };
            return { agentSteps: steps };
        }),
    updateLastToolStep: (updates) =>
        set((state) => {
            if (state.agentSteps.length === 0) return state;
            const steps = [...state.agentSteps];
            // Find the last tool step (searching backwards)
            for (let i = steps.length - 1; i >= 0; i--) {
                if (steps[i].type === 'tool') {
                    steps[i] = { ...steps[i], ...updates };
                    return { agentSteps: steps };
                }
            }
            // No tool step found — don't corrupt non-tool steps
            return state;
        }),
    addSkillStep: (step) =>
        set((state) => {
            if (!step) return { skillUses: state.skillUses + 1 };
            return { agentSteps: beforeRunningCall(state.agentSteps, step), skillUses: state.skillUses + 1 };
        }),
    addStepBeforeRunningCall: (step) =>
        set((state) => ({ agentSteps: beforeRunningCall(state.agentSteps, step) })),
    setRunningToolOutput: (lines) =>
        set((state) => {
            for (let i = state.agentSteps.length - 1; i >= 0; i--) {
                const step = state.agentSteps[i];
                if (step.type !== 'tool') continue;
                if (!step.active) return state;
                const steps = [...state.agentSteps];
                steps[i] = { ...step, liveOutput: lines };
                return { agentSteps: steps };
            }
            return state;
        }),
    skillUses: 0,
    clearAgentSteps: () => set({ agentSteps: [], liveStatus: null, livePhase: null, recordingStages: null, recordingSections: null, awaitingUser: false }),
    gaiaMood: null,
    setGaiaMood: (word) => {
        const mood = asEyesMood(word);
        if (mood) set({ gaiaMood: { mood, at: Date.now() } });
    },
    liveStatus: null,
    livePhase: null,
    setLiveStatus: (status, phase = null) => set({ liveStatus: status, livePhase: phase }),
    recordingStages: null,
    setRecordingStage: (stage, report) => set((state) => {
        const next: Record<number, RecordingStage> = { ...state.recordingStages };
        // Reaching a stage means the earlier ones are behind it, reused or finished.
        for (let earlier = 1; earlier < stage; earlier++) {
            if (next[earlier]?.state !== 2) next[earlier] = { state: 1 };
        }
        next[stage] = report;
        return { recordingStages: next };
    }),
    recordingSections: null,
    addRecordingSection: (section) => set((state) => ({
        recordingSections: { ...state.recordingSections, [section.section]: section },
    })),
    awaitingUser: false,
    setAwaitingUser: (awaiting) => set({ awaitingUser: awaiting }),
    liveQuestions: {},
    openQuestion: (requestId, sessionId, timeoutSeconds, shape) =>
        set((state) => ({
            liveQuestions: {
                ...state.liveQuestions,
                [requestId]: {
                    sessionId,
                    openedAt: Date.now(),
                    expiresAt: timeoutSeconds != null && timeoutSeconds > 0 ? Date.now() + timeoutSeconds * 1000 : null,
                    ...shape,
                },
            },
        })),
    questionAnswers: {},
    recordAnswer: (requestId, shown) =>
        set((state) => ({ questionAnswers: { ...state.questionAnswers, [requestId]: shown } })),
    closeQuestion: (requestId) =>
        set((state) => {
            if (!(requestId in state.liveQuestions)) return state;
            const { [requestId]: _closed, ...rest } = state.liveQuestions;
            // The agent stops waiting once its question is answered or expires.
            return { liveQuestions: rest, awaitingUser: false };
        }),
    closeSessionQuestions: (sessionId) =>
        set((state) => {
            const rest = Object.fromEntries(
                Object.entries(state.liveQuestions).filter(([, q]) => q.sessionId !== sessionId),
            );
            return Object.keys(rest).length === Object.keys(state.liveQuestions).length ? state : { liveQuestions: rest };
        }),

    // Streaming cards (#2108)
    cards: [],
    appendCard: (card) =>
        set((state) => ({ cards: addCard(state.cards, card) })),
    clearCards: () => set({ cards: [] }),

    // Documents
    documents: [],
    documentsRead: false,
    setDocuments: (docs, read = startDocumentRead()) => {
        if (read <= appliedRead) return false;
        appliedRead = read;
        const names = get().draftUploadNames;
        if (!names.size) set({ documents: docs, documentsRead: true });
        else {
            const pending = new Map(names);
            for (const doc of docs) pending.delete(doc.id);
            set({ documents: docs, documentsRead: true, draftUploadNames: pending });
        }
        return true;
    },

    // Connection / system status
    systemStatus: null,
    backendConnected: true, // Assume connected until proven otherwise
    setSystemStatus: (status) => set({ systemStatus: status }),
    dismissDownloadFailure: async (modelName) => {
        await api.dismissDownloadFailure(modelName);
        set((state) => {
            const status = state.systemStatus;
            if (!status || status.download_progress?.state !== 'error') return state;
            return { systemStatus: { ...status, download_progress: null } };
        });
    },
    setBackendConnected: (connected) => set({ backendConnected: connected }),
    backendStalled: false,
    awaitingStatus: false,
    setBackendStalled: (stalled) => set({ backendStalled: stalled }),

    // UI
    themePreference: readThemePreference(),
    theme: resolveTheme(readThemePreference()),
    showDocLibrary: false,
    showFileBrowser: false,
    fileBrowserFromLibrary: false,
    settingsSection: null,
    settingsList: false,
    setupAgain: false,
    runSetupAgain: (on) => set({ setupAgain: on }),
    settingsProvider: null,
    settingsConnector: null,
    settingsJump: null,
    lastSettingsSection: 'general',
    showMemoryDashboard: false,
    showUsageDashboard: false,
    showSchedules: false,
    draftPermissionMode: 'auto',
    draftPermissionModeChosen: false,
    defaultPermissionMode: 'auto',
    defaultPermissionModeKnown: false,
    draftDocumentIds: [],
    draftUploadNames: new Map(),
    draftPrivate: false,
    unsentDrafts: interruptedDrafts(),
    draftInternet: true,
    research: {},
    draftFolder: null,
    setThemePreference: (pref) => {
        writePref('gaia-chat-theme', pref);
        const theme = resolveTheme(pref);
        applyTheme(theme);
        applyPalette(get().palette, get().customColors, theme);
        set({ themePreference: pref, theme });
    },
    syncSystemTheme: () => {
        if (get().themePreference !== 'system') return;
        const theme = resolveTheme('system');
        applyTheme(theme);
        applyPalette(get().palette, get().customColors, theme);
        set({ theme });
    },
    locale: readLocale(),
    setLocale: (code) => {
        applyLocale(code);
        syncTitleBar();
        writePref(LOCALE_KEY, code);
        set({ locale: code });
    },
    chatIcons: readPref('gaia-chat-icons', 'true') !== 'false',
    setChatIcons: (chatIcons) => {
        writePref('gaia-chat-icons', String(chatIcons));
        set({ chatIcons });
    },
    palette: readPalette(),
    customColors: readCustomColors(),
    setPalette: (palette) => {
        writePref('gaia-chat-palette', palette);
        applyPalette(palette, get().customColors, get().theme);
        set({ palette });
    },
    setCustomColors: (colors) => {
        writePref('gaia-chat-custom-colors', JSON.stringify(colors));
        applyPalette('custom', colors, get().theme);
        writePref('gaia-chat-palette', 'custom');
        set({ customColors: colors, palette: 'custom' });
    },
    sidebarOpen: typeof window !== 'undefined' ? window.innerWidth > MOBILE_MAX_PX : true,
    sidebarCollapsed: readPref('gaia-chat-sidebar-collapsed', 'false') === 'true',
    isLoadingMessages: false,
    pendingPrompt: null,
    setShowDocLibrary: (show) =>
        set(show ? { ...NO_DESTINATION, showDocLibrary: true } : { showDocLibrary: false }),
    setShowFileBrowser: (show) => {
        if (show) {
            set({ showFileBrowser: true });
            return;
        }
        const backToLibrary = get().fileBrowserFromLibrary;
        set({ showFileBrowser: false, fileBrowserFromLibrary: false });
        if (backToLibrary) get().setShowDocLibrary(true);
    },
    openFileBrowserFromLibrary: () => set({ showDocLibrary: false, showFileBrowser: true, fileBrowserFromLibrary: true }),
    leaveFileBrowser: () => set({ showFileBrowser: false, fileBrowserFromLibrary: false }),
    openSettings: (section, provider) => set((s) => ({
        settingsSection: section ?? s.lastSettingsSection,
        settingsList: section === undefined,
        settingsProvider: provider ?? null,
        settingsConnector: null,
        settingsJump: null,
    })),
    openConnectorSettings: (connectorId) => set({
        settingsSection: 'connectors',
        settingsList: false,
        settingsProvider: null,
        settingsConnector: connectorId,
        settingsJump: null,
    }),
    jumpToSetting: (jump, provider) => set({ settingsSection: jump.section, settingsList: false, settingsProvider: provider ?? null, settingsConnector: null, settingsJump: jump }),
    showSettingsList: () => set({ settingsList: true, settingsJump: null }),
    closeSettings: () => set((s) => ({
        settingsSection: null,
        settingsList: false,
        settingsProvider: null,
        settingsConnector: null,
        settingsJump: null,
        lastSettingsSection: s.settingsSection ?? s.lastSettingsSection,
    })),
    setShowMemoryDashboard: (show) =>
        set(show ? { ...NO_DESTINATION, showMemoryDashboard: true } : { showMemoryDashboard: false }),
    setShowUsageDashboard: (show) =>
        set(show ? { ...NO_DESTINATION, showUsageDashboard: true } : { showUsageDashboard: false }),
    setShowSchedules: (show) =>
        set(show ? { ...NO_DESTINATION, showSchedules: true } : { showSchedules: false }),
    setDraftPermissionMode: (mode) => set({ draftPermissionMode: mode, draftPermissionModeChosen: true }),
    setDefaultPermissionMode: (mode) =>
        set((state) => ({
            defaultPermissionMode: mode,
            defaultPermissionModeKnown: true,
            // A pick the user made stays, even when it matches the old guess.
            draftPermissionMode:
                !state.draftPermissionModeChosen && state.draftPermissionMode === state.defaultPermissionMode
                    ? mode
                    : state.draftPermissionMode,
        })),
    resetDraftPermissionMode: () =>
        set((state) => ({ draftPermissionMode: state.defaultPermissionMode, draftPermissionModeChosen: false })),
    releaseDraftChoices: (keepPrivate = false) => set((state) => {
        const research = { ...state.research };
        delete research[NEW_CHAT_RESEARCH];
        return {
            draftPermissionMode: state.defaultPermissionMode, draftPermissionModeChosen: false,
            draftInternet: true, draftPrivate: keepPrivate, draftFolder: null, draftDocumentIds: [], draftUploadNames: new Map(), research,
        };
    }),
    setDraftPrivate: (on) => set({ draftPrivate: on }),
    setDraftInternet: (on) => set({ draftInternet: on }),
    adoptDraftResearch: (sessionId, firstMessage) => set((state) => {
        if (!state.research[NEW_CHAT_RESEARCH] || !isResearchMessage(firstMessage)) return {};
        const research = { ...state.research, [sessionId]: true };
        delete research[NEW_CHAT_RESEARCH];
        return { research };
    }),
    setResearch: (sessionId, on) => set((state) => {
        const research = { ...state.research };
        const key = sessionId ?? NEW_CHAT_RESEARCH;
        if (on) research[key] = true;
        else delete research[key];
        return { research };
    }),
    setDraftFolder: (path) => set({ draftFolder: path }),
    addDraftDocuments: (ids, uploaded) =>
        set((state) => {
            const selected = new Set(state.draftDocumentIds);
            for (const id of ids) selected.add(id);
            if (selected.size === state.draftDocumentIds.length && !uploaded) return state;
            const names = new Map(state.draftUploadNames);
            for (const file of uploaded ?? []) if (selected.has(file.id)) names.set(file.id, file.name);
            return { draftDocumentIds: [...selected], draftUploadNames: names };
        }),
    removeDraftDocument: (id) =>
        set((state) => {
            const names = new Map(state.draftUploadNames);
            names.delete(id);
            return { draftDocumentIds: state.draftDocumentIds.filter((d) => d !== id), draftUploadNames: names };
        }),
    clearDraftDocuments: () => set({ draftDocumentIds: [], draftUploadNames: new Map() }),
    setSidebarOpen: (open) => set({ sidebarOpen: open }),
    toggleSidebarCollapsed: () =>
        set((state) => {
            const next = !state.sidebarCollapsed;
            writePref('gaia-chat-sidebar-collapsed', String(next));
            return { sidebarCollapsed: next };
        }),
    setSidebarCollapsed: (collapsed) => {
        writePref('gaia-chat-sidebar-collapsed', String(collapsed));
        set({ sidebarCollapsed: collapsed });
    },
    setLoadingMessages: (loading) => set({ isLoadingMessages: loading }),
    setPendingPrompt: (prompt) => set({ pendingPrompt: prompt }),
}));
