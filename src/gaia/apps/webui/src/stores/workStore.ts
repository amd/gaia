// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';
import { apiFetch } from '../services/api';
import { ApiError } from '../services/apiErrors';
import type { WorkChatHits, WorkCreations, WorkDesk, WorkExchangeRequest, WorkExchanges, WorkLink, WorkWatch } from '../types/api.gen';
import { log } from '../utils/logger';
import { NEW_CHAT_DRAFT_KEY, readDraft } from '../utils/savedDraft';

/** An in-memory destination. Search text is never stored with a project link. */
export type WorkJump = WorkLink & { match?: string };
export type WorkTab = 'projects' | 'tasks' | 'chats' | 'creations' | 'watching' | 'archive';
export interface WorkRequest {
    tab?: WorkTab;
    project?: string;
    task?: string;
    file?: string;
    /** The user chose a specific source or a proposed group to collect. */
    add?: WorkLink;
    group?: string;
    watch?: Pick<WorkWatch, 'kind' | 'id'>;
    preferences?: boolean;
}

type Limit = 'tasks' | 'projects' | 'watches' | 'links';
type Problem = 'load' | 'conflict' | 'save' | 'full' | 'invalid' | 'unreadable' | Limit;
type Change = (current: WorkDesk) => WorkDesk;
/** Both leave the screen usable, and both are sent again on another window's newer copy.
 * `task` is one small change that reports its own failure. `page` is the same,
 * from a page that stays open until it is saved. */
export type Background = 'feedback' | 'task' | 'page';

interface WorkState {
    desk: WorkDesk | null;
    problem: Problem | null;
    unavailable: boolean;
    sessionsReady: boolean;
    library: 'ready' | 'checking' | 'failed';
    loading: boolean;
    saving: boolean;
    request: WorkRequest | null;
    open: (request?: WorkRequest) => void;
    close: () => void;
    load: () => Promise<void>;
    /** Only for a record this version can't read. The server keeps the old copy. */
    startFresh: () => Promise<void>;
    save: (change: Change, background?: Background) => Promise<boolean>;
    held: boolean;
    draftProject: string | null;
    drafting: boolean;
    jump: WorkJump | null;
    reveal: (target: WorkJump | null) => void;
}

function checked(desk: WorkDesk | undefined): WorkDesk {
    if (!desk || !Number.isSafeInteger(desk.revision) || !Array.isArray(desk.projects) ||
        (desk.tasks !== undefined && !Array.isArray(desk.tasks)) || !Array.isArray(desk.watches) || !Array.isArray(desk.choices) || !Array.isArray(desk.dismissed) ||
        !['personal', 'examples', 'hidden'].includes(desk.mode)) throw new Error('Invalid My work response');
    return desk;
}

const noAccess = {
    desk: null, request: null, draftProject: null, jump: null, unavailable: true, problem: null,
} as const;

const status = (err: unknown) => err instanceof ApiError ? err.httpStatus : 0;
const refusal = (code: number): Problem =>
    code === 409 ? 'conflict' : code === 413 ? 'full' : code === 422 ? 'invalid' : 'save';

// The server's own limits. Say which one was reached instead of blaming a name or a note.
const most = { tasks: 5000, projects: 500, watches: 500, links: 500 };
function overLimit(desk: WorkDesk, was: WorkDesk): Limit | undefined {
    if ((desk.tasks?.length ?? 0) > most.tasks) return 'tasks';
    if (desk.projects.length > most.projects) return 'projects';
    if (desk.watches.length > most.watches) return 'watches';
    if (desk.projects !== was.projects && desk.projects.some(p => p.links.length > most.links)) return 'links';
}

// The profile lives on this PC. A lost reply must not freeze the editor.
// Revision checks also cover the case where an aborted write reached disk.
async function profile(method: 'GET' | 'PUT', body?: WorkDesk) {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), method === 'PUT' ? 12_000 : 8_000);
    try {
        return checked(await apiFetch<WorkDesk>(method, '/my-work', body, undefined, controller.signal));
    } finally {
        window.clearTimeout(timeout);
    }
}

let writes = Promise.resolve(true);

/** Edits are functions of the latest acknowledged version. Serialize rapid
 * clicks here. A stale window has to reload before it can edit again. */
export const useWorkStore = create<WorkState>((set, get) => {
    let reads = 0;
    let reading: Promise<void> | undefined;
    let pendingWrites = 0;
    let pendingEdits = 0;
    const refresh = async () => {
        const request = ++reads;
        set({ loading: true });
        try {
            const desk = await profile('GET');
            if (request !== reads) return;
            const previous = get().desk;
            set({ desk: previous?.revision === desk.revision ? previous : desk, loading: false, unavailable: false, problem: null });
        } catch (err) {
            if (request !== reads) return;
            const unavailable = status(err) === 403;
            if (!unavailable) log.ui.warn('Could not load My work', status(err));
            set({ loading: false, unavailable, problem: unavailable ? null : err instanceof ApiError && err.reason === 'unreadable' ? 'unreadable' : 'load',
                ...(unavailable && noAccess) });
        }
    };
    return {
        desk: null, problem: null, unavailable: false, sessionsReady: false, library: 'ready', loading: false, saving: false, request: null,
        open: (request = {}) => set({ request }),
        close: () => {
            set({ request: null });
            // No form is left to protect, so take the other window's copy.
            if (get().problem === 'conflict') void get().load();
        },
        held: false, jump: null, draftProject: null, drafting: false,
        reveal: (jump) => set({ jump }),
        load: () => {
            if (get().loading && reading) return reading;
            if (pendingWrites) return Promise.resolve();
            reading = refresh();
            return reading;
        },
        startFresh: async () => {
            ++reads;
            set({ loading: true });
            try {
                set({ desk: checked(await apiFetch<WorkDesk>('POST', '/my-work/set-aside')), problem: null, loading: false });
            } catch (err) {
                log.ui.warn('Could not start My work afresh', status(err));
                set({ loading: false });
            }
        },
        save: (change, background) => {
            const task = background === 'task' || background === 'page';
            const waits = !background || background === 'page';
            if (!get().desk || (get().problem === 'conflict' && !task)) return Promise.resolve(false);
            ++reads;
            pendingWrites++;
            if (waits) pendingEdits++;
            set({ saving: pendingEdits > 0, loading: false });
            const run = async () => {
                const { desk, problem } = get();
                if (!desk || (problem === 'conflict' && !task)) return false;
                const write = async (base: WorkDesk) => {
                    const changed = change(base);
                    if (changed === base) return true;
                    const limit = overLimit(changed, base);
                    if (limit) {
                        set({ problem: limit });
                        return false;
                    }
                    const saved = await profile('PUT', changed);
                    if (saved.revision !== base.revision + 1) throw new Error('Unexpected My work revision');
                    set({ desk: saved, problem: null });
                    return true;
                };
                // The change checks its own task again, so it can never cover another window's edit.
                const onLatest = async () => {
                    const latest = await profile('GET');
                    set({ desk: latest, problem: null });
                    return write(latest);
                };
                try {
                    if (problem === 'conflict') return await onLatest();
                    return await write(desk).catch((err) => {
                        if (background && status(err) === 409) return onLatest();
                        throw err;
                    });
                } catch (err) {
                    log.ui.warn('Could not save My work', status(err));
                    const reason = refusal(status(err));
                    if (status(err) === 403) set(noAccess);
                    else if (!task || reason !== 'save') set({ problem: reason });
                    return false;
                }
            };
            const pending = writes.then(run);
            writes = pending;
            return pending.finally(() => {
                pendingWrites--;
                if (waits && --pendingEdits === 0) set({ saving: false });
                if (!pendingWrites && !get().request && get().problem === 'conflict') void get().load();
            });
        },
    };
});

/** The server edits the follows when a private chat goes. Read that before the next save. */
export async function rereadFollows(): Promise<void> {
    await writes;
    const { loading, load } = useWorkStore.getState();
    // One already under way may have been answered before the chat went.
    if (loading) await load();
    const { desk, problem, request } = useWorkStore.getState();
    // An open page keeps its conflict until the person has dealt with it.
    if (!desk?.watches.length || (problem === 'conflict' && request)) return;
    const last = writes;
    await load();
    // A save cancels a read under way, and says for itself how it went.
    if (writes !== last) return rereadFollows();
    // The change that wasn't saved still isn't.
    const unsaved = problem && !['load', 'unreadable', 'conflict'].includes(problem);
    if (unsaved && !useWorkStore.getState().problem) useWorkStore.setState({ problem });
}

const LEAVE = 'gaia:leave-work';
/** Go somewhere My work would cover. An open edit is asked about first. */
export function leaveWork(go: () => void) {
    const { request, close } = useWorkStore.getState();
    const leave = () => { close(); go(); };
    if (!request) go();
    // Nobody answers while My work is still loading its code.
    else if (window.dispatchEvent(new CustomEvent(LEAVE, { detail: leave, cancelable: true }))) leave();
}
export function onLeaveWork(ask: (go: () => void) => void) {
    const listen = (event: Event) => { event.preventDefault(); ask((event as CustomEvent<() => void>).detail); };
    window.addEventListener(LEAVE, listen);
    return () => window.removeEventListener(LEAVE, listen);
}

// The words of an unsent message survive a restart, so its project does too.
const DRAFT_PROJECT = 'gaia:draft-project';
useWorkStore.subscribe((next, prev) => {
    if (next.draftProject === prev.draftProject) return;
    try {
        if (next.draftProject) localStorage.setItem(DRAFT_PROJECT, next.draftProject);
        else localStorage.removeItem(DRAFT_PROJECT);
    } catch (err) {
        log.ui.warn('Could not keep the draft\u2019s project', err);
    }
});
function savedDraftProject(): string | null {
    try {
        if (readDraft(NEW_CHAT_DRAFT_KEY)) return localStorage.getItem(DRAFT_PROJECT);
        // Left behind, it would attach itself to whatever is written next.
        localStorage.removeItem(DRAFT_PROJECT);
        return null;
    } catch (err) {
        log.ui.warn('Could not read the draft\u2019s project', err);
        return null;
    }
}
useWorkStore.setState({ draftProject: savedDraftProject() });

export function exchangePage(request: WorkExchangeRequest, signal: AbortSignal): Promise<WorkExchanges> {
    return apiFetch('POST', '/my-work/exchanges', request, undefined, signal);
}

export function findWorkChats(text: string, signal: AbortSignal): Promise<WorkChatHits> {
    return apiFetch('POST', '/my-work/chats/search', { text }, undefined, signal);
}

export function creationPage(
    before: number | null, signal: AbortSignal, text: string, project: string | null,
): Promise<WorkCreations> {
    if (text || project) return apiFetch('POST', '/my-work/creations/search', { before, text, project }, undefined, signal);
    return apiFetch('GET', '/my-work/creations' + (before ? '?before=' + before : ''), undefined, undefined, signal);
}

/** The server bounds each scan separately from the number of matches. Walk
 * empty pages sequentially, retaining warnings, and yield a manual continuation
 * after at most 20 requests even if a history contains no recorded files. */
export async function nextCreationResults(
    before: number | null, signal: AbortSignal, text: string, project: string | null, onEarlier: () => void,
): Promise<WorkCreations> {
    let unreadable = 0;
    for (let count = 1; ; count++) {
        signal.throwIfAborted();
        const page = await creationPage(before, signal, text, project);
        signal.throwIfAborted();
        const next = page.before;
        if (next !== null && (!Number.isSafeInteger(next) || next < 1 || (before !== null && next >= before))) {
            throw new Error('File history cursor did not advance');
        }
        unreadable += page.unreadable;
        if (page.items.length || next === null || count >= 20) return { ...page, unreadable };
        if (count === 1) onEarlier();
        before = next;
    }
}
