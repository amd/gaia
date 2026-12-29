// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';
import { log } from '../utils/logger';
import { readSavedDraft, writeSavedDraft } from '../utils/savedDraft';

export type FeedbackKind = 'bug' | 'idea' | 'comment';
export type FeedbackDetail = 'app_version' | 'os' | 'model' | 'harness' | 'surface';

export interface FeedbackDraft {
    message: string;
    kind: FeedbackKind | null;
    email: string;
    /** App details the user took out. */
    leaveOut: FeedbackDetail[];
    /** The chat to attach: tied to one chat, so it never carries over to another. */
    chatId: string | null;
    logs: boolean;
    system: boolean;
}

/** Nothing personal is attached until the user adds it. */
export const EMPTY_DRAFT: FeedbackDraft = { message: '', kind: null, email: '', leaveOut: [], chatId: null, logs: false, system: false };

const DRAFT_KEY = 'feedback';
const KINDS: readonly unknown[] = ['bug', 'idea', 'comment'];

/** What was typed survives a restart; what was attached doesn't, so it is chosen afresh. */
function savedDraft(): FeedbackDraft {
    const raw = readSavedDraft(DRAFT_KEY);
    if (!raw) return EMPTY_DRAFT;
    try {
        const { message, kind, email } = JSON.parse(raw) as Record<string, unknown>;
        return {
            ...EMPTY_DRAFT,
            message: typeof message === 'string' ? message : '',
            email: typeof email === 'string' ? email : '',
            kind: KINDS.includes(kind) ? kind as FeedbackKind : null,
        };
    } catch (err) {
        log.ui.warn('The saved feedback draft is not readable; starting an empty one', err);
        return EMPTY_DRAFT;
    }
}

function save({ message, kind, email }: FeedbackDraft): void {
    writeSavedDraft(DRAFT_KEY, message || email ? JSON.stringify({ message, kind, email }) : '');
}

interface FeedbackState {
    open: boolean;
    /** The error being reported, as the chat showed it; goes with the logs, only when those are added. */
    error: string | null;
    draft: FeedbackDraft;
    show: () => void;
    /** Report an error the user just saw: opens as a bug, with nothing attached. */
    report: (error: string) => void;
    hide: () => void;
    edit: (change: Partial<FeedbackDraft>) => void;
    clear: () => void;
}

export const useFeedbackStore = create<FeedbackState>((set) => ({
    open: false,
    error: null,
    draft: savedDraft(),
    show: () => set({ open: true, error: null }),
    report: (error) => set((s) => ({
        open: true,
        error,
        draft: { ...s.draft, kind: 'bug', chatId: null, logs: false, system: false },
    })),
    hide: () => set({ open: false }),
    edit: (change) => set((s) => {
        const draft = { ...s.draft, ...change };
        save(draft);
        return { draft };
    }),
    clear: () => {
        save(EMPTY_DRAFT);
        set({ draft: EMPTY_DRAFT, error: null });
    },
}));
