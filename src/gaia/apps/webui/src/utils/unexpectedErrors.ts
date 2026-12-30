// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Where the app reports a failure that shouldn't happen, for FeedbackPrompt to
 * offer Send feedback. Reporting here sends nothing. No imports, so any module
 * can use it.
 */

export interface UnexpectedError {
    /** Two reports with one key are the same error, whatever ids and numbers they name. */
    key: string;
    /** The originating chat for errors from a response that can finish in the background. */
    sessionId?: string;
    /** What the report would say. */
    text: string;
}

const MAX_TEXT = 4000;
let listener: ((error: UnexpectedError) => void) | null = null;
/** An error from before the prompt was on screen, such as the crash that replaced the app. */
let pending: UnexpectedError | null = null;
/** Failures the screen that asked already explains. */
const explained = new WeakSet<object>();

export function reportUnexpected(text: string, sessionId?: string): void {
    const shown = text.trim().slice(0, MAX_TEXT);
    if (!shown) return;
    const error: UnexpectedError = { key: shown.slice(0, 300).replace(/[0-9a-f]{6,}|\d+/gi, '#'), text: shown };
    if (sessionId !== undefined) error.sessionId = sessionId;
    if (listener) listener(error);
    else pending = error;
}

/** Hear every unexpected error. Returns an unsubscribe. */
export function onUnexpected(hear: (error: UnexpectedError) => void): () => void {
    listener = hear;
    if (pending) {
        const waiting = pending;
        pending = null;
        hear(waiting);
    }
    return () => { if (listener === hear) listener = null; };
}

/** A failed request: its caller words it, so an unhandled one is not a crash. */
export function markExplained(err: unknown): void {
    if (typeof err === 'object' && err !== null) explained.add(err);
}

/** Whether a thrown value is a bug, not a cancelled or failed request. */
function isCrash(err: unknown): err is Error {
    return err instanceof Error && !explained.has(err)
        && !['ApiError', 'AbortError', 'TimeoutError'].includes(err.name)
        // The browser's own words for a request that never connected, from code that calls fetch itself.
        && !(err instanceof TypeError && /failed to fetch|networkerror|load failed/i.test(err.message));
}

/** An error's name and message, and the first places it came from. */
export function crashText(err: unknown, where?: string): string {
    const said = err instanceof Error ? err.stack || `${err.name}: ${err.message}` : String(err);
    const lines = said.split('\n').slice(0, 8).join('\n');
    return where ? `${where}: ${lines}` : lines;
}

/** Report errors nothing in the page caught. */
export function watchWindowErrors(target: Window = window): () => void {
    const onError = (e: ErrorEvent) => { if (isCrash(e.error)) reportUnexpected(crashText(e.error)); };
    const onRejection = (e: PromiseRejectionEvent) => { if (isCrash(e.reason)) reportUnexpected(crashText(e.reason)); };
    target.addEventListener('error', onError);
    target.addEventListener('unhandledrejection', onRejection);
    return () => {
        target.removeEventListener('error', onError);
        target.removeEventListener('unhandledrejection', onRejection);
    };
}
