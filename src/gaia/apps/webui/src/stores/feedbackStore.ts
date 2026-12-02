// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';

export type FeedbackKind = 'bug' | 'idea' | 'comment';

export interface FeedbackDraft {
    message: string;
    kind: FeedbackKind | null;
    email: string;
    includeChat: boolean;
    /** The chat the tick was given for: it never carries over to another chat. */
    chatId: string | null;
    includeLogs: boolean;
    includeSystem: boolean;
}

/** Nothing personal is attached until the user ticks it. */
const EMPTY: FeedbackDraft = { message: '', kind: null, email: '', includeChat: false, chatId: null, includeLogs: false, includeSystem: false };

interface FeedbackState {
    open: boolean;
    /** GAIA asked (once per version), rather than the user opening it. */
    prompted: boolean;
    /** The error being reported, as the chat showed it; goes with the logs when those are ticked. */
    error: string | null;
    /** Kept while the dialog is closed, so closing it by mistake loses nothing; cleared once sent. */
    draft: FeedbackDraft;
    /** Open Send feedback; any surface can, optionally pre-picking the kind. */
    show: (kind?: FeedbackKind) => void;
    /** GAIA's own once-per-version ask. */
    ask: () => void;
    /** Report an error the user just saw: opens as a bug. The error itself goes only with the logs, when ticked. */
    report: (error: string) => void;
    hide: () => void;
    edit: (change: Partial<FeedbackDraft>) => void;
    clear: () => void;
}

export const useFeedbackStore = create<FeedbackState>((set) => ({
    open: false,
    prompted: false,
    error: null,
    draft: EMPTY,
    show: (kind) => set((s) => ({ open: true, prompted: false, error: null, draft: kind ? { ...s.draft, kind } : s.draft })),
    ask: () => set({ open: true, prompted: true, error: null }),
    report: (error) => set((s) => ({ open: true, prompted: false, error, draft: { ...s.draft, kind: 'bug' } })),
    hide: () => set({ open: false }),
    edit: (change) => set((s) => ({ draft: { ...s.draft, ...change } })),
    clear: () => set({ draft: EMPTY, error: null }),
}));
