// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The one poll of GET /api/chat/active (#5256). Every consumer reads the
 * result from chatStore; nothing else should call `api.getActiveRuns`.
 *
 * Every second while a chat runs, so a permission prompt reaches "Needs you"
 * within one (#5221). Idle, it backs off to IDLE_MAX_MS, and wakes at once
 * when this window starts a turn or regains focus.
 */

import * as api from './api';
import { useChatStore } from '../stores/chatStore';
import { selectPromptingSessionIds, useNotificationStore } from '../stores/notificationStore';
import type { ActiveRuns } from '../types';
import { turnOutcome } from '../utils/sessionList';
import { log } from '../utils/logger';
import { isNetworkError } from '../utils/requestErrors';

export const BUSY_INTERVAL_MS = 1_000;
export const IDLE_MAX_MS = 15_000;

/** A slow answer about one finished chat must not hold up every other row. */
const OUTCOME_WAIT_MS = 2_000;

let inFlight: Promise<void> | null = null;
let timer: ReturnType<typeof setTimeout> | null = null;
let idleDelay = BUSY_INTERVAL_MS;
let generation = 0;
let stopCurrent: (() => void) | null = null;

/**
 * How each chat's turn ended, read before the poll drops it from the running ones,
 * so its row goes straight from working to its outcome. The open chat's turn ends
 * in the chat itself.
 */
async function readOutcomes(running: readonly string[]): Promise<void> {
    const { runningSessionIds, awaitingBySession, currentSessionId, updateSessionInList } = useChatStore.getState();
    // A chat shown as waiting on the user had a turn too, even when a lost connection cleared the running ones.
    const known = new Set([
        ...runningSessionIds, ...Object.keys(awaitingBySession), ...selectPromptingSessionIds(useNotificationStore.getState()),
    ]);
    const ended = [...known].filter((id) => id !== currentSessionId && !running.includes(id));
    if (ended.length === 0) return;
    const reads = Promise.all(ended.map(async (id) => {
        try {
            updateSessionInList(id, turnOutcome(await api.getSession(id)));
        } catch (err) {
            log.api.warn(`Could not read how the turn in ${id} ended; the chat list's own refresh will`, err);
        }
    }));
    let timer: ReturnType<typeof setTimeout> | undefined;
    await Promise.race([reads, new Promise((done) => { timer = setTimeout(done, OUTCOME_WAIT_MS); })]);
    clearTimeout(timer);
}

/**
 * Close the prompts and questions GAIA no longer waits on. Their closing events reach only
 * the chat in view, and none come from a backend that died, so GAIA's own list settles the rest.
 */
function closeDeadWaits(runs: ActiveRuns, requestedAt: number): void {
    const { liveQuestions, closeSessionQuestions, isStreaming, currentSessionId } = useChatStore.getState();
    // The chat being followed live hears of its own prompts first.
    const followed = isStreaming ? currentSessionId : null;
    useNotificationStore.getState().dropDeadPrompts(
        (id) => id === followed || runs.awaiting_user[id] === 'permission', requestedAt);
    for (const { sessionId, openedAt } of Object.values(liveQuestions)) {
        // A turn paused on both a permission and a question reports the permission, so either keeps it.
        if (openedAt < requestedAt && sessionId !== followed && !runs.awaiting_user[sessionId]) closeSessionQuestions(sessionId);
    }
}

/** Fetch once now; concurrent callers share the request in flight. */
export function refreshActiveRuns(): Promise<void> {
    if (inFlight) return inFlight;
    const requestedAt = Date.now();
    inFlight = api.getActiveRuns()
        .then(async (runs) => {
            const answeredAt = Date.now();
            await readOutcomes(runs.session_ids);
            useChatStore.getState().setActiveRuns(runs, requestedAt, answeredAt);
            closeDeadWaits(runs, requestedAt);
        })
        .catch((err) => {
            log.api.warn('Could not read which chats are running', err);
            if (isNetworkError(err)) useChatStore.getState().loseActiveRuns();
        })
        .finally(() => { inFlight = null; });
    return inFlight;
}

function isBusy(): boolean {
    const s = useChatStore.getState();
    return s.isStreaming || s.runningSessionIds.length > 0;
}

function nextDelay(): number {
    if (isBusy()) {
        idleDelay = BUSY_INTERVAL_MS;
        return BUSY_INTERVAL_MS;
    }
    idleDelay = Math.min(idleDelay * 2, IDLE_MAX_MS);
    return idleDelay;
}

function schedule(gen: number): void {
    void refreshActiveRuns().then(() => {
        if (gen !== generation) return;
        timer = setTimeout(() => schedule(gen), nextDelay());
    });
}

/** Poll now and restart the busy cadence. */
export function wakeActiveRunsPoll(): void {
    if (!stopCurrent) return;
    if (timer) clearTimeout(timer);
    timer = null;
    idleDelay = BUSY_INTERVAL_MS;
    schedule(++generation);
}

/** Start the app's single poll; returns its stop. Starting again replaces the old one. */
export function startActiveRunsPoll(): () => void {
    stopCurrent?.();
    const unsubscribe = useChatStore.subscribe((s, prev) => {
        if (s.isStreaming && !prev.isStreaming) wakeActiveRunsPoll();
    });
    const onFocus = () => wakeActiveRunsPoll();
    window.addEventListener('focus', onFocus);
    const stop = () => {
        generation++;
        if (timer) clearTimeout(timer);
        timer = null;
        unsubscribe();
        window.removeEventListener('focus', onFocus);
        if (stopCurrent === stop) stopCurrent = null;
    };
    stopCurrent = stop;
    idleDelay = BUSY_INTERVAL_MS;
    schedule(++generation);
    return stop;
}
