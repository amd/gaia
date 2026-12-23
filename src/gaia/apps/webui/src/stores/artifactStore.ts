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
import { groupKey, useDocumentGroupStore } from './documentGroupStore';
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

const DOCUMENT_SUFFIX = /\.(md|markdown|mdx|txt)$/i;
/** A tool whose result may have put a document on disk. */
const WRITES_FILES = /write|edit|append|replace|create|update|save/i;

/** Whether the pane edits *path*: the backend's document types, by suffix. It only shows any other. */
export function isDocumentPath(path: string | null | undefined): path is string {
    return !!path && DOCUMENT_SUFFIX.test(path);
}

/** Whether *path* is a whole path rather than one a model wrote relative to its folder. */
function isAbsolute(path: string): boolean {
    return /^([A-Za-z]:)?[\\/]/.test(path);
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
    /** True when the write adds to the end of the file, so `text` is only the new part. */
    append?: boolean;
}

/** A file the running turn has written or is writing, for the cards under its answer. */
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
    /** Bumped when a chat's documents may have changed on disk without a watcher seeing it. */
    refresh: number;
    /** Bumped when unsaved text should reach the disk now: a message was just sent. */
    flush: number;
    /** Bumped when the user asks for a file, so the pane can take the keyboard. */
    asked: number;
    /** The PDF page the last file was asked for at. */
    page: { path: string; page: number } | null;
    /** Show *path* in the chat's pane because the user asked. */
    show: (chat: string, path: string, page?: number) => void;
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
        // Files the pane only shows take turns in one tab, so eight icons are not eight tabs.
        const spare = isDocumentPath(path) ? -1 : cur.tabs.findIndex((p) => !isDocumentPath(p));
        return {
            ...cur,
            tabs: known ? cur.tabs : spare === -1 ? [...cur.tabs, path] : cur.tabs.map((p, i) => (i === spare ? path : p)),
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
        refresh: 0,
        flush: 0,
        asked: 0,
        page: null,
        show: (chat, path, page) => {
            set({ asked: get().asked + 1, page: page ? { path, page } : null });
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
            set({ ...loadPersisted(), overlayOpen: false, live: {}, turn: {}, refresh: 0, flush: 0 });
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
    const known = cur.find((d) => samePath(d.path, path));
    // A document already on disk stays ready however a later call on it ends.
    const next = known?.status === 'ready' && status !== 'writing' ? known : { path: known?.path ?? path, status };
    // A draft arrives several times a second and usually changes nothing here.
    if (known?.status === next.status) return;
    // One written again keeps its place, so the cards never swap under the pointer.
    const docs = known ? cur.map((d) => (d === known ? next : d)) : [...cur, next];
    useArtifactStore.setState((s) => ({ turn: { ...s.turn, [chat]: docs } }));
}

const lastTool: Record<string, string | undefined> = {};
/** The file the running call names. */
const lastPath: Record<string, string | undefined> = {};

function namedPath(args: unknown): string | undefined {
    const { file_path, path } = (args ?? {}) as { file_path?: unknown; path?: unknown };
    return [file_path, path].find((p): p is string => typeof p === 'string' && p !== '');
}

/**
 * The drafted file a finished call was writing. A model drafts several files in
 * one reply and their calls end one by one afterwards, so the call's own path decides.
 * `at` is where the file really went, when the draft named it relative to a folder.
 */
function draftedBy(chat: string, event: StreamEvent, tool: string): { path: string; at?: string } | undefined {
    const writing = (useArtifactStore.getState().turn[chat] ?? []).filter((d) => d.status === 'writing').map((d) => d.path);
    const named = namedPath(event.data) ?? lastPath[chat];
    if (named) {
        const slashed = named.replace(/\\/g, '/');
        if (writing.some((p) => samePath(p, named))) return { path: named };
        const tail = writing.find((p) => !isAbsolute(p) && slashed.endsWith(`/${p.replace(/\\/g, '/').replace(/^\.\//, '')}`));
        if (tail) return { path: tail, at: named };
        if (writing.length > 1 || !WRITES_FILES.test(tool)) return undefined;
    }
    return writing.length > 0 ? { path: writing[writing.length - 1] } : undefined;
}

/**
 * After a tool wrote files: learn which files the running turn has on disk.
 * *drafted* is where the draft said the file would go; the tool has the last word,
 * and *at* is that word when it named the same file in full.
 */
function readTurnDocuments(chat: string, drafted: string | undefined, replay: boolean, at?: string): void {
    documents.listDocuments(chat)
        .then(({ items, files = [] }) => {
            const before = useArtifactStore.getState().turn[chat] ?? [];
            let elsewhere = !!at && items.some((item) => samePath(item.path, at));
            for (const item of items) {
                if (item.message_id !== null) continue;
                if (!before.some((d) => samePath(d.path, item.path))) elsewhere = true;
                setTurnDocument(chat, item.path, 'ready');
                if (!replay) useArtifactStore.getState().autoShow(chat, item.path);
            }
            for (const file of files) {
                if (file.message_id !== null) continue;
                if (!before.some((d) => samePath(d.path, file.path))) elsewhere = true;
                setTurnDocument(chat, file.path, 'ready');
            }
            // The tool wrote a file the draft did not name: the pane moves to it.
            // A list that simply lacks the drafted file proves nothing, so that tab stays.
            if (drafted && elsewhere && ![...items, ...files].some((item) => samePath(item.path, drafted))) {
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
            useArtifactStore.setState((s) => ({
                live: {
                    ...s.live,
                    [chat]: {
                        path,
                        text: event.text as string,
                        status: 'writing',
                        // Only when appending: a plain write keeps the old shape.
                        ...(event.append === true ? { append: true } : {}),
                    },
                },
            }));
            setTurnDocument(chat, path, 'writing');
            if (!replay) useArtifactStore.getState().autoShow(chat, path);
        } else if (event.target && typeof event.text === 'string' && event.text.trim()) {
            // The pane shows no other kind of file, but its card counts from its first words too.
            setTurnDocument(chat, event.target, 'writing');
        }
        return true;
    }
    if (event.type === 'tool_start') {
        lastTool[chat] = event.tool;
        lastPath[chat] = undefined;
        return false;
    }
    if (event.type === 'tool_args') {
        lastPath[chat] = namedPath(event.args);
        return false;
    }
    if (event.type !== 'tool_result') return false;
    const tool = event.tool ?? lastTool[chat] ?? '';
    const live = useArtifactStore.getState().live[chat];
    const failed = event.success === false;
    const { path: drafted, at } = draftedBy(chat, event, tool) ?? {};
    const ended = denial(event) === 'declined' ? 'declined' : 'stopped';
    // The draft was this call's: it is on disk now, or it never will be.
    if (drafted) setTurnDocument(chat, drafted, failed ? ended : 'ready');
    if (drafted && live?.status === 'writing' && samePath(live.path, drafted)) {
        useArtifactStore.setState((s) => ({
            live: { ...s.live, [chat]: failed ? { ...live, status: ended } : undefined },
            refresh: s.refresh + 1,
        }));
    }
    if (!failed && drafted && at) {
        useArtifactStore.setState((s) => ({ turn: { ...s.turn, [chat]: s.turn[chat]?.map((d) => (d.path === drafted ? { ...d, path: at } : d)) } }));
    }
    if (!failed && WRITES_FILES.test(tool)) readTurnDocuments(chat, drafted, replay, at);
    return false;
}

/**
 * A turn began: the last one's unfinished draft and cards are history, and
 * what the user typed in the pane is saved so GAIA starts from it.
 */
export function beginDocumentTurn(chat: string): void {
    lastTool[chat] = undefined;
    lastPath[chat] = undefined;
    useDocumentGroupStore.getState().setOpen(groupKey(chat, null), false);
    useArtifactStore.setState((s) => ({ live: { ...s.live, [chat]: undefined }, turn: { ...s.turn, [chat]: undefined }, flush: s.flush + 1 }));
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
    lastPath[chat] = undefined;
    useArtifactStore.setState((s) => ({ live: { ...s.live, [chat]: undefined }, turn: { ...s.turn, [chat]: undefined } }));
}

/** The turn ended, failed or was stopped: a draft still being written will not be finished. */
export function settleDocumentTurn(chat: string): void {
    const live = useArtifactStore.getState().live[chat];
    useArtifactStore.setState((s) => ({
        live: { ...s.live, [chat]: live?.status === 'writing' ? { ...live, status: 'stopped' } : live },
        // The finished answer lists its own documents.
        turn: { ...s.turn, [chat]: undefined },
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
