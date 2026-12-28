// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';
import { apiFetch } from '../services/api';
import { ApiError } from '../services/apiErrors';
import type { WorkCreations, WorkDesk, WorkExchangeRequest, WorkExchanges, WorkLink, WorkWatch } from '../types/api.gen';
import { log } from '../utils/logger';

export type WorkTab = 'projects' | 'chats' | 'creations' | 'watching' | 'archive';
export interface WorkRequest {
    tab?: WorkTab;
    project?: string;
    /** The user chose a specific source or a proposed group to collect. */
    add?: WorkLink;
    group?: string;
    watch?: Pick<WorkWatch, 'kind' | 'id'>;
    preferences?: boolean;
}

type Problem = 'load' | 'conflict' | 'save' | 'full' | 'invalid';
type Change = (current: WorkDesk) => WorkDesk;

interface WorkState {
    desk: WorkDesk | null;
    problem: Problem | null;
    unavailable: boolean;
    sessionsReady: boolean;
    loading: boolean;
    saving: boolean;
    request: WorkRequest | null;
    open: (request?: WorkRequest) => void;
    close: () => void;
    load: () => Promise<void>;
    save: (change: Change) => Promise<boolean>;
    held: boolean;
    draftProject: string | null;
    drafting: boolean;
    jump: WorkLink | null;
    reveal: (target: WorkLink | null) => void;
}

function checked(desk: WorkDesk | undefined): WorkDesk {
    if (!desk || !Number.isSafeInteger(desk.revision) || !Array.isArray(desk.projects) ||
        !Array.isArray(desk.watches) || !Array.isArray(desk.choices) || !Array.isArray(desk.dismissed) ||
        !['personal', 'examples', 'hidden'].includes(desk.mode)) throw new Error('Invalid My work response');
    return desk;
}

const noAccess = {
    desk: null, request: null, draftProject: null, jump: null, unavailable: true, problem: null,
} as const;

const status = (err: unknown) => err instanceof ApiError ? err.httpStatus : 0;
const refusal = (code: number): Problem =>
    code === 409 ? 'conflict' : code === 413 ? 'full' : code === 422 ? 'invalid' : 'save';

/** Edits are functions of the latest acknowledged version. Serialize rapid
 * clicks here. A stale window has to reload before it can edit again. */
export const useWorkStore = create<WorkState>((set, get) => {
    let writes = Promise.resolve(true);
    let reads = 0;
    return {
        desk: null, problem: null, unavailable: false, sessionsReady: false, loading: false, saving: false, request: null,
        open: (request = {}) => set({ request }),
        close: () => set({ request: null }),
        held: false, jump: null, draftProject: null, drafting: false,
        reveal: (jump) => set({ jump }),
        load: async () => {
            if (get().loading || get().saving) return;
            const request = ++reads;
            set({ loading: true });
            try {
                const desk = checked(await apiFetch<WorkDesk>('GET', '/my-work'));
                if (request !== reads) return;
                const previous = get().desk;
                set({ desk: previous?.revision === desk.revision ? previous : desk, loading: false, unavailable: false, problem: null });
            } catch (err) {
                if (request !== reads) return;
                const unavailable = status(err) === 403;
                if (!unavailable) log.ui.warn('Could not load My work', status(err));
                set({ loading: false, unavailable, problem: unavailable ? null : 'load',
                    ...(unavailable && noAccess) });
            }
        },
        save: (change) => {
            if (!get().desk || get().problem === 'conflict') return Promise.resolve(false);
            ++reads;
            set({ saving: true, loading: false });
            const run = async () => {
                const { desk, problem } = get();
                if (!desk || problem === 'conflict') return false;
                try {
                    const changed = change(desk);
                    if (changed === desk) return true;
                    const saved = checked(await apiFetch<WorkDesk>('PUT', '/my-work', changed));
                    if (saved.revision !== desk.revision + 1) throw new Error('Unexpected My work revision');
                    set({ desk: saved, problem: null });
                    return true;
                } catch (err) {
                    log.ui.warn('Could not save My work', status(err));
                    set(status(err) === 403 ? noAccess : { problem: refusal(status(err)) });
                    return false;
                }
            };
            const pending = writes.then(run);
            writes = pending;
            return pending.finally(() => { if (writes === pending) set({ saving: false }); });
        },
    };
});

export function exchangePage(request: WorkExchangeRequest, signal: AbortSignal): Promise<WorkExchanges> {
    return apiFetch('POST', '/my-work/exchanges', request, undefined, signal);
}

export function creationPage(
    before: number | null, signal: AbortSignal, text: string, project: string | null,
): Promise<WorkCreations> {
    if (text || project) return apiFetch('POST', '/my-work/creations/search', { before, text, project }, undefined, signal);
    return apiFetch('GET', '/my-work/creations' + (before ? '?before=' + before : ''), undefined, undefined, signal);
}
