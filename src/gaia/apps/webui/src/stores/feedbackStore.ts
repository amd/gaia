// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';
import { useChatStore } from './chatStore';
import { SHOT_ID, imageAttachment, type FeedbackAttachment } from '../utils/feedbackFiles';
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
    /** The error being reported goes too. */
    error: boolean;
}

/** Nothing personal is attached until the user adds it. */
export const EMPTY_DRAFT: FeedbackDraft = { message: '', kind: null, email: '', leaveOut: [], chatId: null, logs: false, system: false, error: false };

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

/** How long to wait for the window's picture before opening without it. */
const SHOT_WAIT_MS = 1500;

/** GAIA's window as it is now, or null where the app can't capture itself. */
async function captureWindow(): Promise<FeedbackAttachment | null> {
    const capture = window.gaiaAPI?.feedback?.captureWindow;
    if (!capture) return null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
        const url = await Promise.race([
            // Two frames on, the button and the prompt that opened this are off the screen.
            new Promise((painted) => requestAnimationFrame(() => requestAnimationFrame(painted))).then(capture),
            new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new Error('The capture took too long')), SHOT_WAIT_MS); }),
        ]);
        if (typeof url !== 'string' || !url.startsWith('data:image/jpeg;base64,')) throw new Error('The capture is not a JPEG');
        return imageAttachment(SHOT_ID, 'gaia-window.jpg', url);
    } catch (err) {
        log.ui.warn('No screenshot to offer with feedback', err);
        return null;
    } finally {
        clearTimeout(timer);
    }
}

interface FeedbackState {
    open: boolean;
    /** Identifies the draft while files and the window image are being read. */
    draftId: number;
    /** The error being reported, as the app showed it; goes only while `draft.error` is on. */
    error: string | null;
    draft: FeedbackDraft;
    /** Added files, in memory only. */
    files: FeedbackAttachment[];
    /** GAIA's window just before the dialog opened; among `files` once ticked. */
    shot: FeedbackAttachment | null;
    /** An unexpected error the app is offering to report. */
    offer: string | null;
    /** Invalidate checks that began before an opt-out, dismissal or chat change. */
    offerRevision: number;
    dismissOffers: () => void;
    show: () => void;
    /** Report an error the user just saw: opens as a bug, with nothing attached but, if *withError*, the error. */
    report: (error: string, withError?: boolean) => void;
    attach: (file: FeedbackAttachment) => void;
    detach: (id: string) => void;
    hide: () => void;
    edit: (change: Partial<FeedbackDraft>) => void;
    clear: () => void;
}

/** Open with *change*, after the window's picture where the app can take one. */
function openWith(change: (s: FeedbackState) => Partial<FeedbackState>): void {
    const { getState, setState } = useFeedbackStore;
    const draftId = getState().draftId + 1;
    setState((s) => ({ offer: null, offerRevision: s.offerRevision + 1, draftId }));
    if (!window.gaiaAPI?.feedback?.captureWindow) {
        setState((s) => ({ ...change(s), open: true, shot: null }));
        return;
    }
    // A window captured during a chat change could show the wrong conversation.
    let changedChat = false;
    const stop = useChatStore.subscribe((next, before) => {
        if (next.currentSessionId !== before.currentSessionId) changedChat = true;
    });
    void captureWindow().then((shot) => {
        stop();
        if (getState().draftId !== draftId || changedChat) return;
        setState((s) => ({ ...change(s), open: true, shot }));
    });
}

export const useFeedbackStore = create<FeedbackState>((set) => ({
    open: false,
    draftId: 0,
    error: null,
    draft: savedDraft(),
    files: [],
    shot: null,
    offer: null,
    offerRevision: 0,
    dismissOffers: () => set((s) => ({ offer: null, offerRevision: s.offerRevision + 1 })),
    // An earlier picture of the window is out of date.
    show: () => openWith((s) => ({ error: null, files: s.files.filter((f) => f.id !== SHOT_ID), draft: { ...s.draft, error: false } })),
    report: (error, withError = false) => openWith((s) => ({
        error,
        files: [],
        draft: { ...s.draft, kind: 'bug', chatId: null, logs: false, system: false, error: withError },
    })),
    attach: (file) => set((s) => ({ files: [...s.files, file] })),
    detach: (id) => set((s) => ({ files: s.files.filter((f) => f.id !== id) })),
    hide: () => set((s) => ({ open: false, draftId: s.draftId + 1, shot: null })),
    edit: (change) => set((s) => {
        const draft = { ...s.draft, ...change };
        save(draft);
        return { draft };
    }),
    clear: () => {
        save(EMPTY_DRAFT);
        set((s) => ({ draftId: s.draftId + 1, draft: EMPTY_DRAFT, error: null, files: [], shot: null }));
    },
}));
