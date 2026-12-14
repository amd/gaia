// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The document pane: the documents each chat has open beside it, and the one
 * GAIA is writing right now. Open tabs are each chat's own and remembered per
 * chat; the width is shared. The pane, the session panel and the browser pane
 * share the right side, so opening one closes the others.
 */

import { create } from 'zustand';
import { log } from '../utils/logger';
import * as documents from '../services/artifactApi';
import type { StreamEvent } from '../types';
import { denial } from '../utils/toolEvents';
import { isPaneOpen, useBrowserPaneStore, CHAT_MIN_WIDTH } from './browserPaneStore';
import { onSessionRemoved, useChatStore } from './chatStore';
import { useSessionPanelStore } from './sessionPanelStore';

export const DOC_MIN_WIDTH = 360;
export const DOC_MAX_WIDTH = 1100;
export const DOC_DEFAULT_WIDTH = 560;

/** Below this window width the pane opens over the chat, and only when asked. */
export const DOC_OVERLAY_QUERY = '(max-width: 1099px)';

const CHATS_KEY = 'gaia.documentPane.chats';
const WIDTH_KEY = 'gaia.documentPane.width';
/** Chats whose tabs are remembered, most recently used first. */
export const REMEMBERED_CHATS = 100;

const DOCUMENT_SUFFIX = /\.(md|markdown|mdx|txt|html?)$/i;
/** A tool whose result may have put a document on disk. */
const WRITES_FILES = /write|edit|append|replace|create|update|save/i;
const READS_FILES = /^(read_file|file_read)$/;

/** Whether the pane shows *path*: the backend's document types, by suffix. */
export function isDocumentPath(path: string | null | undefined): path is string {
    return !!path && DOCUMENT_SUFFIX.test(path);
}

export function documentName(path: string): string {
    return path.split(/[\\/]/).pop() || path;
}

/** Windows paths differ only by case and slash; everything else is exact. */
export function samePath(a: string, b: string): boolean {
    if (a === b) return true;
    return /^[A-Za-z]:[\\/]/.test(a) && a.replace(/\\/g, '/').toLowerCase() === b.replace(/\\/g, '/').toLowerCase();
}

export interface ChatDocuments {
    tabs: string[];
    active: string | null;
    /** Docked pane shown (wide windows). */
    open: boolean;
    /** The user closed the pane in this chat; nothing opens it for them again. */
    closedByUser: boolean;
}

/** A document a turn is writing, before it is on disk. */
export interface LiveDocument {
    path: string;
    text: string;
    /** `stopped`: the turn ended or the call failed before the file was written. `declined`: the user said no to the write. */
    status: 'writing' | 'stopped' | 'declined';
}

/** A file tool GAIA is running right now, so the pane can show where it is working. */
export interface DocumentActivity {
    /** The path as the tool was given it: absolute, or relative to the chat's folder. */
    path: string;
    kind: 'reading' | 'editing';
    /** The text an edit is about to replace. */
    find?: string;
}

/** Whether *activity* is about the document at *path*. */
export function isWorkingOn(activity: DocumentActivity, path: string): boolean {
    if (samePath(activity.path, path)) return true;
    const given = activity.path.replace(/\\/g, '/').replace(/^\.\//, '');
    return !/^([A-Za-z]:)?\//.test(given) && path.replace(/\\/g, '/').endsWith(`/${given}`);
}

/** A document the running turn has touched, for the cards under its answer. */
export interface TurnDocument {
    path: string;
    status: 'writing' | 'ready' | 'stopped' | 'declined';
}

const EMPTY: ChatDocuments = { tabs: [], active: null, open: false, closedByUser: false };

function read(key: string): string | null {
    try {
        return window.localStorage.getItem(key);
    } catch (err) {
        log.ui.warn(`Document pane setting ${key} unavailable; using the default`, err);
        return null;
    }
}

function write(key: string, value: string): void {
    try {
        window.localStorage.setItem(key, value);
    } catch (err) {
        log.ui.warn(`Could not remember document pane setting ${key}`, err);
    }
}

export function clampDocWidth(width: number): number {
    const left = typeof document !== 'undefined' ? document.querySelector('.main-content')?.getBoundingClientRect().left ?? 0 : 0;
    const room = typeof window !== 'undefined' ? window.innerWidth - left - CHAT_MIN_WIDTH : DOC_MAX_WIDTH;
    return Math.round(Math.max(DOC_MIN_WIDTH, Math.min(width, DOC_MAX_WIDTH, room)));
}

function isChatDocuments(value: unknown): value is ChatDocuments {
    const v = value as ChatDocuments;
    return !!v && Array.isArray(v.tabs) && v.tabs.every((p) => typeof p === 'string')
        && (v.active === null || typeof v.active === 'string') && typeof v.open === 'boolean' && typeof v.closedByUser === 'boolean';
}

function readChats(): Array<[string, ChatDocuments]> {
    const raw = read(CHATS_KEY);
    if (raw === null) return [];
    try {
        const entries: unknown = JSON.parse(raw);
        if (!Array.isArray(entries) || !entries.every((e) => Array.isArray(e) && typeof e[0] === 'string' && isChatDocuments(e[1]))) {
            throw new Error('expected a list of [chat id, documents]');
        }
        return (entries as Array<[string, ChatDocuments]>).slice(0, REMEMBERED_CHATS);
    } catch (err) {
        log.ui.warn(`Ignoring unreadable ${CHATS_KEY}; every chat's document pane starts closed`, err);
        return [];
    }
}

function narrowWindow(): boolean {
    return typeof window.matchMedia === 'function' && window.matchMedia(DOC_OVERLAY_QUERY).matches;
}

interface ArtifactState {
    /** Remembered per chat, most recently used first. */
    order: string[];
    chats: Record<string, ChatDocuments>;
    /** Overlay shown (narrow windows); never remembered. */
    overlayOpen: boolean;
    width: number;
    live: Record<string, LiveDocument | undefined>;
    turn: Record<string, TurnDocument[] | undefined>;
    /** The file tool running in each chat, while it runs. */
    activity: Record<string, DocumentActivity | undefined>;
    /** Bumped when a chat's documents may have changed on disk without a watcher seeing it. */
    refresh: number;
    /** Bumped when unsaved text should reach the disk now: a message was just sent. */
    flush: number;
    /** Show *path* in the chat's pane because the user asked. */
    show: (chat: string, path: string) => void;
    /** Show *path* because GAIA is writing it; honours every reason not to. */
    autoShow: (chat: string, path: string) => void;
    /** The user closed the pane. */
    close: (chat: string) => void;
    closeTab: (chat: string, path: string) => void;
    /** Give the right side to another pane, remembering nothing as the user's choice. */
    yieldSide: (chat: string) => void;
    setOverlayOpen: (open: boolean) => void;
    setWidth: (width: number) => void;
    forgetChat: (chat: string) => void;
    /** Re-read remembered settings (tests). */
    reload: () => void;
}

function loadPersisted() {
    const entries = readChats();
    return {
        order: entries.map(([id]) => id),
        chats: Object.fromEntries(entries),
        width: clampDocWidth(Number(read(WIDTH_KEY)) || DOC_DEFAULT_WIDTH),
    };
}

export const useArtifactStore = create<ArtifactState>((set, get) => {
    const save = (chat: string, next: ChatDocuments) => {
        const cur = get().chats[chat];
        // A draft arrives several times a second and usually changes nothing here.
        if (cur && get().order[0] === chat && cur.open === next.open && cur.closedByUser === next.closedByUser
            && cur.active === next.active && cur.tabs.length === next.tabs.length && cur.tabs.every((p, i) => p === next.tabs[i])) return;
        const order = [chat, ...get().order.filter((id) => id !== chat)].slice(0, REMEMBERED_CHATS);
        const chats = Object.fromEntries(order.map((id) => [id, id === chat ? next : get().chats[id]]));
        write(CHATS_KEY, JSON.stringify(order.map((id) => [id, chats[id]])));
        set({ order, chats });
    };
    const withTab = (chat: string, path: string, activate: boolean): ChatDocuments => {
        const cur = get().chats[chat] ?? EMPTY;
        const known = cur.tabs.find((p) => samePath(p, path));
        return {
            ...cur,
            tabs: known ? cur.tabs : [...cur.tabs, path],
            active: activate || cur.active === null ? known ?? path : cur.active,
        };
    };
    const takeSide = (chat: string) => {
        if (useChatStore.getState().currentSessionId !== chat) return;
        if (useSessionPanelStore.getState().open) useSessionPanelStore.getState().yieldSide();
        if (isPaneOpen(useBrowserPaneStore.getState(), chat)) useBrowserPaneStore.getState().setOpen(false);
    };
    return {
        ...loadPersisted(),
        overlayOpen: false,
        live: {},
        turn: {},
        activity: {},
        refresh: 0,
        flush: 0,
        show: (chat, path) => {
            if (narrowWindow()) {
                save(chat, withTab(chat, path, true));
                set({ overlayOpen: true });
                return;
            }
            save(chat, { ...withTab(chat, path, true), open: true, closedByUser: false });
            takeSide(chat);
        },
        autoShow: (chat, path) => {
            const cur = get().chats[chat] ?? EMPTY;
            // A second document in the turn is a tab behind the one being read.
            const next = withTab(chat, path, !cur.open);
            const panel = useSessionPanelStore.getState();
            const blocked = cur.closedByUser
                || narrowWindow()
                || useChatStore.getState().currentSessionId !== chat
                || (panel.open && !panel.autoOpened)
                || isPaneOpen(useBrowserPaneStore.getState(), chat);
            if (cur.open || blocked) {
                save(chat, next);
                return;
            }
            save(chat, { ...next, open: true });
            takeSide(chat);
        },
        close: (chat) => {
            set({ overlayOpen: false });
            const cur = get().chats[chat];
            if (cur?.open) save(chat, { ...cur, open: false, closedByUser: true });
        },
        closeTab: (chat, path) => {
            const cur = get().chats[chat];
            if (!cur) return;
            const index = cur.tabs.findIndex((p) => samePath(p, path));
            if (index === -1) return;
            const tabs = cur.tabs.filter((_, i) => i !== index);
            if (tabs.length === 0) {
                set({ overlayOpen: false });
                save(chat, { tabs, active: null, open: false, closedByUser: cur.closedByUser || cur.open });
                return;
            }
            const active = cur.active && samePath(cur.active, path) ? tabs[Math.min(index, tabs.length - 1)] : cur.active;
            save(chat, { ...cur, tabs, active });
        },
        yieldSide: (chat) => {
            const cur = get().chats[chat];
            if (cur?.open) save(chat, { ...cur, open: false });
        },
        setOverlayOpen: (overlayOpen) => set({ overlayOpen }),
        setWidth: (width) => {
            const w = clampDocWidth(width);
            write(WIDTH_KEY, String(w));
            set({ width: w });
        },
        forgetChat: (chat) => {
            if (!(chat in get().chats)) return;
            const order = get().order.filter((id) => id !== chat);
            const chats = Object.fromEntries(order.map((id) => [id, get().chats[id]]));
            write(CHATS_KEY, JSON.stringify(order.map((id) => [id, chats[id]])));
            set({ order, chats, live: { ...get().live, [chat]: undefined }, turn: { ...get().turn, [chat]: undefined } });
        },
        reload: () => {
            unsaved.clear();
            set({ ...loadPersisted(), overlayOpen: false, live: {}, turn: {}, activity: {}, refresh: 0, flush: 0 });
        },
    };
});

/** The documents of the chat on screen, or of none. */
export function useChatDocuments(chat: string | null): ChatDocuments {
    return useArtifactStore((s) => (chat ? s.chats[chat] : undefined) ?? EMPTY);
}

/** Whether the docked pane is taking the right side of *chat*. */
export function isDocumentPaneOpen(chat: string | null): boolean {
    const cur = chat ? useArtifactStore.getState().chats[chat] : undefined;
    return !!cur?.open && cur.active !== null;
}

function setTurnDocument(chat: string, path: string, status: TurnDocument['status']): void {
    const cur = useArtifactStore.getState().turn[chat] ?? [];
    const others = cur.filter((d) => !samePath(d.path, path));
    const known = cur.find((d) => samePath(d.path, path));
    // A document already on disk stays ready however a later call on it ends.
    const next = known?.status === 'ready' && status !== 'writing' ? known : { path: known?.path ?? path, status };
    useArtifactStore.setState((s) => ({ turn: { ...s.turn, [chat]: [...others, next] } }));
}

const lastTool: Record<string, string | undefined> = {};

/**
 * After a tool wrote files: learn which documents the running turn has on disk.
 * *drafted* is where the draft said the file would go; the tool has the last word.
 */
function readTurnDocuments(chat: string, drafted: string | undefined, replay: boolean): void {
    documents.listDocuments(chat)
        .then(({ items }) => {
            const before = useArtifactStore.getState().turn[chat] ?? [];
            let elsewhere = false;
            for (const item of items) {
                if (item.message_id !== null) continue;
                if (!before.some((d) => samePath(d.path, item.path))) elsewhere = true;
                setTurnDocument(chat, item.path, 'ready');
                if (!replay) useArtifactStore.getState().autoShow(chat, item.path);
            }
            // The tool wrote a document the draft did not name: the pane moves to it.
            // A list that simply lacks the drafted file proves nothing, so that tab stays.
            if (drafted && elsewhere && !items.some((item) => samePath(item.path, drafted))) {
                useArtifactStore.getState().closeTab(chat, drafted);
                useArtifactStore.setState((s) => ({ turn: { ...s.turn, [chat]: s.turn[chat]?.filter((d) => !samePath(d.path, drafted)) } }));
            }
            useArtifactStore.setState((s) => ({ refresh: s.refresh + 1 }));
        })
        .catch((err) => log.ui.error(`Could not list the documents chat ${chat} is writing`, err));
}

/**
 * Follow one of a turn's stream events; true when it was a draft only this pane draws.
 * A *replay* is a run re-attached to: its events rebuild the cards but open nothing.
 */
export function followDocumentEvent(chat: string, event: StreamEvent, replay = false): boolean {
    if (event.type === 'draft') {
        if (isDocumentPath(event.target) && typeof event.text === 'string' && event.text.trim()) {
            const path = event.target;
            useArtifactStore.setState((s) => ({ live: { ...s.live, [chat]: { path, text: event.text as string, status: 'writing' } } }));
            setTurnDocument(chat, path, 'writing');
            if (!replay) useArtifactStore.getState().autoShow(chat, path);
        }
        return true;
    }
    if (event.type === 'tool_start') {
        lastTool[chat] = event.tool;
        return false;
    }
    if (event.type === 'tool_args') {
        const tool = event.tool ?? lastTool[chat] ?? '';
        const args = (event.args ?? {}) as Record<string, unknown>;
        const path = typeof args.file_path === 'string' ? args.file_path : typeof args.path === 'string' ? args.path : null;
        const kind = READS_FILES.test(tool) ? 'reading' : WRITES_FILES.test(tool) ? 'editing' : null;
        if (path && kind) {
            const find = typeof args.old_content === 'string' ? args.old_content : typeof args.old_string === 'string' ? args.old_string : undefined;
            useArtifactStore.setState((s) => ({ activity: { ...s.activity, [chat]: { path, kind, find } } }));
        }
        return false;
    }
    if (event.type !== 'tool_result') return false;
    if (useArtifactStore.getState().activity[chat]) useArtifactStore.setState((s) => ({ activity: { ...s.activity, [chat]: undefined } }));
    const tool = event.tool ?? lastTool[chat] ?? '';
    const live = useArtifactStore.getState().live[chat];
    const failed = event.success === false;
    if (live?.status === 'writing') {
        // The draft was this call's: it is on disk now, or it never will be.
        const ended = denial(event) === 'declined' ? 'declined' : 'stopped';
        setTurnDocument(chat, live.path, failed ? ended : 'ready');
        useArtifactStore.setState((s) => ({
            live: { ...s.live, [chat]: failed ? { ...live, status: ended } : undefined },
            refresh: s.refresh + 1,
        }));
    }
    if (!failed && WRITES_FILES.test(tool)) readTurnDocuments(chat, live?.status === 'writing' ? live.path : undefined, replay);
    return false;
}

/**
 * A turn began: the last one's unfinished draft and cards are history, and
 * what the user typed in the pane is saved so GAIA starts from it.
 */
export function beginDocumentTurn(chat: string): void {
    lastTool[chat] = undefined;
    useArtifactStore.setState((s) => ({ live: { ...s.live, [chat]: undefined }, turn: { ...s.turn, [chat]: undefined }, activity: { ...s.activity, [chat]: undefined }, flush: s.flush + 1 }));
}

/** Text typed in the pane that has not reached the disk, kept while its document is off screen. */
export interface UnsavedDocument {
    text: string;
    /** The version of the file the text was typed over. */
    base: string;
}

const unsaved = new Map<string, UnsavedDocument>();
const unsavedKey = (chat: string, path: string) => `${chat}\n${path}`;

export function keepUnsavedDocument(chat: string, path: string, draft: UnsavedDocument): void {
    unsaved.set(unsavedKey(chat, path), draft);
}

export function takeUnsavedDocument(chat: string, path: string): UnsavedDocument | undefined {
    const key = unsavedKey(chat, path);
    const draft = unsaved.get(key);
    unsaved.delete(key);
    return draft;
}

export function dropUnsavedDocument(chat: string, path: string): void {
    unsaved.delete(unsavedKey(chat, path));
}

/**
 * The chat left the screen with its turn still running. Whether the document
 * gets finished is no longer known here, so it is not called stopped; coming
 * back re-attaches to the run and rebuilds it.
 */
export function leaveDocumentTurn(chat: string): void {
    lastTool[chat] = undefined;
    useArtifactStore.setState((s) => ({ live: { ...s.live, [chat]: undefined }, turn: { ...s.turn, [chat]: undefined }, activity: { ...s.activity, [chat]: undefined } }));
}

/** The turn ended, failed or was stopped: a draft still being written will not be finished. */
export function settleDocumentTurn(chat: string): void {
    const live = useArtifactStore.getState().live[chat];
    useArtifactStore.setState((s) => ({
        live: { ...s.live, [chat]: live?.status === 'writing' ? { ...live, status: 'stopped' } : live },
        // The finished answer lists its own documents.
        turn: { ...s.turn, [chat]: undefined },
        activity: { ...s.activity, [chat]: undefined },
        refresh: s.refresh + 1,
    }));
}

onSessionRemoved((id) => useArtifactStore.getState().forgetChat(id));

const currentChat = () => useChatStore.getState().currentSessionId;

// Switching to a chat whose document is open takes the right side back from the session panel.
useChatStore.subscribe((now, before) => {
    if (now.currentSessionId === before.currentSessionId) return;
    useArtifactStore.getState().setOverlayOpen(false);
    const chat = now.currentSessionId;
    if (!chat || !isDocumentPaneOpen(chat)) return;
    // Both remembered open for this chat: the browser pane keeps the side.
    if (isPaneOpen(useBrowserPaneStore.getState(), chat)) useArtifactStore.getState().yieldSide(chat);
    else if (useSessionPanelStore.getState().open) useSessionPanelStore.getState().yieldSide();
});

useSessionPanelStore.subscribe((now, before) => {
    const chat = currentChat();
    if (chat && now.open && !before.open) useArtifactStore.getState().yieldSide(chat);
});

useBrowserPaneStore.subscribe((now, before) => {
    const chat = currentChat();
    if (chat && isPaneOpen(now, chat) && !isPaneOpen(before, chat)) useArtifactStore.getState().yieldSide(chat);
});
