// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';
import { UNDO_HOLD } from '../components/motion/spec';
import type { MessageKey } from '../i18n/registry';
import { log } from '../utils/logger';

/** Why a hold ended without Undo: its time ran out, another removal took its place, or the page is going away. */
export type CommitReason = 'expired' | 'replaced' | 'hidden';

export interface UndoHold {
    message: { key: MessageKey; params?: Record<string, string | number> };
    /** Puts back exactly what was removed. */
    onUndo: () => void;
    /** Makes the removal final when the hold ends; a throw is handed to `onCommitFailed`. Without one, the hold just closes. */
    onCommit?: (reason: CommitReason) => void | Promise<void>;
    onCommitFailed?: (err: unknown) => void;
    /** Default true: the clock stops while the bar has focus or the pointer. False for removals that must not stay pending. */
    pauseOnInteract?: boolean;
}

interface UndoEntry {
    seq: number;
    message: UndoHold['message'];
    /** The removal was made from the keyboard, so the bar takes focus. */
    focus: boolean;
}

interface UndoState {
    entry: UndoEntry | null;
}

export const useUndoStore = create<UndoState>(() => ({ entry: null }));

let current: { hold: UndoHold; seq: number } | null = null;
let seq = 0;
let timer: ReturnType<typeof setTimeout> | null = null;
let remaining = UNDO_HOLD;
let startedAt = 0;

function stopTimer() {
    if (timer) clearTimeout(timer);
    timer = null;
}

function startTimer() {
    stopTimer();
    startedAt = Date.now();
    timer = setTimeout(() => flushUndo('expired'), remaining);
}

function keyboardFocus(): boolean {
    try {
        return !!document.activeElement?.matches(':focus-visible');
    } catch {
        return false;
    }
}

/** Ends the open hold now, making its removal final. */
export function flushUndo(reason: CommitReason = 'expired'): void {
    const open = current;
    if (!open) return;
    stopTimer();
    current = null;
    useUndoStore.setState({ entry: null });
    const { hold } = open;
    if (!hold.onCommit) return;
    const failed = (err: unknown) => {
        log.ui.error('Could not finish a removal', err);
        hold.onCommitFailed?.(err);
    };
    try {
        const result = hold.onCommit(reason);
        if (result) result.catch(failed);
    } catch (err) {
        failed(err);
    }
}

/** Offers Undo for 5 s. A hold already open is finished first, so only the latest removal can be undone. */
export function holdUndo(hold: UndoHold): void {
    const focus = keyboardFocus();
    flushUndo('replaced');
    seq += 1;
    current = { hold, seq };
    remaining = UNDO_HOLD;
    useUndoStore.setState({ entry: { seq, message: hold.message, focus } });
    startTimer();
}

/** The person pressed Undo. */
export function undoNow(): void {
    const open = current;
    if (!open) return;
    stopTimer();
    current = null;
    useUndoStore.setState({ entry: null });
    open.hold.onUndo();
}

/** Stops the clock while the bar has focus or the pointer. */
export function pauseUndo(): void {
    if (!current || !timer || current.hold.pauseOnInteract === false) return;
    remaining = Math.max(0, remaining - (Date.now() - startedAt));
    stopTimer();
}

export function resumeUndo(): void {
    if (!current || timer) return;
    startTimer();
}

/** For tests: drops any open hold without committing it. */
export function resetUndo(): void {
    stopTimer();
    current = null;
    remaining = UNDO_HOLD;
    useUndoStore.setState({ entry: null });
}

// A removal the person made must never come back: a deferred delete is sent as the page goes away.
if (typeof window !== 'undefined') {
    const flushIfFinal = () => {
        if (current?.hold.onCommit) flushUndo('hidden');
    };
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') flushIfFinal();
    });
    window.addEventListener('pagehide', flushIfFinal);
    window.addEventListener('beforeunload', flushIfFinal);
}
