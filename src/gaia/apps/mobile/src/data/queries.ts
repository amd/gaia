// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState, useSyncExternalStore } from 'react';

import { useQuery, useQueryClient, type Query, type QueryClient, type UseQueryResult } from '@tanstack/react-query';

import type { GaiaClient, MessageList, Session, SessionList, SystemStatus } from '@/api/client.types';
import { STATUS_IDLE_POLL_MS, STATUS_POLL_MS, STATUS_REQUEST_TIMEOUT_MS } from '@/api/constants';
import { GaiaConfigError } from '@/api/errors';

import { useGaiaClient } from './GaiaClientProvider';
import { classifyStatusError, createStatusHealth, type StatusHealth, type StatusHealthTracker } from './statusHealth';

/** True for a query whose first fetch failed and that has no data; React Query 5 puts it back to `pending` on every refetch. */
export function failedWithoutData(query: Pick<Query, 'state'>): boolean {
    return query.state.data === undefined && (query.state.status === 'error' || query.state.errorUpdateCount > 0);
}

/**
 * Whether the query has failed with no data, held through refetches that reset it to `pending`,
 * and the error that failed it. A screen tests `failed` before its loading state.
 */
export function useQueryFailure(query: UseQueryResult<unknown>): { failed: boolean; error: unknown } {
    const [lastError, setLastError] = useState<unknown>(null);
    // A query that never failed is another PC's, started fresh when the phone moved to it.
    const next = query.data !== undefined || query.errorUpdateCount === 0 ? null : (query.error ?? lastError);
    if (next !== lastError) setLastError(next);
    const failed = query.data === undefined && (query.isError || query.errorUpdateCount > 0);
    return { failed, error: next };
}

export const queryKeys = {
    sessions: ['sessions'] as const,
    session: (sessionId: string) => ['session', sessionId] as const,
    messages: (sessionId: string) => ['messages', sessionId] as const,
    systemStatus: ['systemStatus'] as const,
};

export function requireClient(client: GaiaClient | null): GaiaClient {
    if (!client) throw new GaiaConfigError('mobileApp.error.noConnection');
    return client;
}

// Empty replies in a row while chats are shown, per app cache.
const emptyReplies = new WeakMap<QueryClient, number>();

/**
 * Reads the chat list. One empty reply doesn't clear the chats shown, because the PC can answer
 * empty while it restarts; a second in a row does, because the last chat was deleted.
 */
export async function fetchSessions(
    client: GaiaClient | null,
    queryClient: QueryClient,
    signal?: AbortSignal,
): Promise<SessionList> {
    const list = await requireClient(client).listSessions({ signal });
    const shown = queryClient.getQueryData<SessionList>(queryKeys.sessions);
    const empties = list.sessions.length === 0 && shown?.sessions.length ? (emptyReplies.get(queryClient) ?? 0) + 1 : 0;
    emptyReplies.set(queryClient, empties);
    return shown && empties === 1 ? shown : list;
}

export function useSessions() {
    const client = useGaiaClient();
    const queryClient = useQueryClient();
    return useQuery<SessionList>({
        queryKey: queryKeys.sessions,
        enabled: client !== null,
        queryFn: ({ signal }) => fetchSessions(client, queryClient, signal),
    });
}

export function useSession(sessionId: string) {
    const client = useGaiaClient();
    return useQuery<Session>({
        queryKey: queryKeys.session(sessionId),
        enabled: client !== null,
        queryFn: ({ signal }) => requireClient(client).getSession(sessionId, { signal }),
    });
}

export function useMessages(sessionId: string) {
    const client = useGaiaClient();
    return useQuery<MessageList>({
        queryKey: queryKeys.messages(sessionId),
        enabled: client !== null,
        queryFn: ({ signal }) => requireClient(client).getMessages(sessionId, { signal }),
    });
}

/**
 * GAIA is still running its start-up tasks; hold sending until they finish.
 * The rule of webui's `isStarting` (services/statusPoll.ts), which this app can't import.
 */
export function isStarting(status: SystemStatus | null | undefined): boolean {
    if (status?.init_state !== 'initializing') return false;
    if (!status.init_tasks) return true;
    return status.init_tasks.some((t) => t.status === 'pending' || t.status === 'running');
}

/** The model is loading a new chat's prompt; sending still works and waits for it on the PC. */
export function isWarmingUp(status: SystemStatus | null | undefined): boolean {
    return status?.warm_up?.state === 'warming';
}

/** Anything the connection banner reports as in progress or recoverable, so it clears by itself. */
function needsWatching(status: SystemStatus | undefined, failed: boolean): boolean {
    if (failed || isStarting(status) || isWarmingUp(status)) return true;
    const download = status?.download_progress?.state;
    return download === 'downloading' || download === 'starting' || status?.lemonade_running === false;
}

/** Fast while the status is in progress or failed, slow when healthy. */
export function statusPollMs(status: SystemStatus | undefined, failed: boolean): number {
    return needsWatching(status, failed) ? STATUS_POLL_MS : STATUS_IDLE_POLL_MS;
}

/**
 * What the PC runs and whether it's ready: `default_model_name` is this PC's
 * model, `model_loaded` the one in memory. Re-read while it is starting or
 * warming up, so a screen waiting on it moves on by itself, and slowly when healthy.
 */
export function useSystemStatus() {
    const client = useGaiaClient();
    const tracker = statusHealthFor(useQueryClient());
    return useQuery<SystemStatus>({
        queryKey: queryKeys.systemStatus,
        enabled: client !== null,
        queryFn: ({ signal }) => fetchStatus(requireClient(client), signal, tracker),
        // `errorUpdateCount` never resets, so it can't say the latest read failed once one has succeeded.
        refetchInterval: (query) => statusPollMs(query.state.data, query.state.status === 'error' || failedWithoutData(query)),
    });
}

/** Whether the PC answers its status late (`slow`) or has stopped answering (`lost`); read beside `useSystemStatus`. */
export function useStatusHealth(): StatusHealth {
    const tracker = statusHealthFor(useQueryClient());
    return useSyncExternalStore(tracker.subscribe, tracker.get);
}

/** A message got no start from GAIA in time: show the slow banner at once. */
export function markBackendStalled(queryClient: QueryClient): void {
    statusHealthFor(queryClient).stall();
}

/** A send got its start: the stall is over. */
export function clearBackendStalled(queryClient: QueryClient): void {
    statusHealthFor(queryClient).unstall();
}

/** The paired PC changed: the new one starts with a clean slow/lost record. */
export function resetBackendHealth(queryClient: QueryClient): void {
    statusHealthFor(queryClient).reset();
}

const statusHealthByClient = new WeakMap<QueryClient, StatusHealthTracker>();

/** One tracker per query client, so every screen reading the status sees the same streak. */
function statusHealthFor(queryClient: QueryClient): StatusHealthTracker {
    let tracker = statusHealthByClient.get(queryClient);
    if (!tracker) {
        tracker = createStatusHealth();
        statusHealthByClient.set(queryClient, tracker);
    }
    return tracker;
}

/** The status request with webui's timeout, recording how it ended. */
export async function fetchStatus(client: GaiaClient, signal: AbortSignal, tracker: StatusHealthTracker): Promise<SystemStatus> {
    const limit = new AbortController();
    let timedOut = false;
    const timer = setTimeout(() => {
        timedOut = true;
        limit.abort();
    }, STATUS_REQUEST_TIMEOUT_MS);
    const cancel = () => limit.abort();
    signal.addEventListener('abort', cancel);
    try {
        const status = await client.getSystemStatus({ signal: limit.signal });
        tracker.record('ok');
        return status;
    } catch (error) {
        if (!timedOut && signal.aborted) throw error;
        tracker.record(classifyStatusError(error, timedOut));
        throw error;
    } finally {
        clearTimeout(timer);
        signal.removeEventListener('abort', cancel);
    }
}
