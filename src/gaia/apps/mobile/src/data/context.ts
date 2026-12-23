// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import type { ChatCompacted, ChatPerformance, ContextFit, ContextUsage, StreamEvent } from '@/api/client.types';

import { useGaiaClient } from './GaiaClientProvider';
import { requireClient } from './queries';

export const contextKeys = {
    usage: (sessionId: string) => ['contextUsage', sessionId] as const,
    performance: (sessionId: string) => ['chatPerformance', sessionId] as const,
    fit: (sessionId: string) => ['contextFit', sessionId] as const,
};

export interface ContextReading {
    usage: ContextUsage | null;
    /** Why there is no reading yet, from the PC. */
    unavailable: string | null;
    /** The PC's code for that reason, when it sent one. */
    unavailableCode?: string;
    /** The agent's own words for a failed measurement, when the PC sent them. */
    unavailableDetail?: string;
}

/**
 * How full the chat's context window is: the PC's reading between turns, and the numbers a running
 * turn streams. It is measured again each time a turn ends (`running` goes false).
 */
export function useContextUsage(sessionId: string, events: readonly StreamEvent[], running: boolean): ContextReading {
    const client = useGaiaClient();
    const queryClient = useQueryClient();
    const wasRunning = useRef(running);
    // Only the end of a turn re-reads: an invalidation per render cancels the read still in flight.
    useEffect(() => {
        if (wasRunning.current && !running) void queryClient.invalidateQueries({ queryKey: contextKeys.usage(sessionId) });
        wasRunning.current = running;
    }, [running, queryClient, sessionId]);
    const { data } = useQuery({
        queryKey: contextKeys.usage(sessionId),
        enabled: client !== null,
        queryFn: ({ signal }) => requireClient(client).getContextUsage(sessionId, { signal }),
    });

    let streamed: StreamEvent | undefined;
    if (running) for (let i = events.length - 1; i >= 0 && !streamed; i--) if (events[i]!.type === 'context_usage') streamed = events[i];
    if (streamed) return { usage: streamed as unknown as ContextUsage, unavailable: null };
    if (!data) return { usage: null, unavailable: null };
    return data.available
        ? { usage: data, unavailable: null }
        : { usage: null, unavailable: data.reason, unavailableCode: data.reason_code, unavailableDetail: data.reason_detail };
}

/** The context reading for the session panel: read only while `enabled`, and again once a turn ends. */
export function useContextSection(sessionId: string, { enabled, live }: { enabled: boolean; live: boolean }): ContextReading & { error: unknown } {
    const client = useGaiaClient();
    const queryClient = useQueryClient();
    const key = contextKeys.usage(sessionId);
    const wasLive = useRef(live);
    useEffect(() => {
        if (wasLive.current && !live && enabled) void queryClient.invalidateQueries({ queryKey: key });
        wasLive.current = live;
    }, [live, enabled, queryClient, key]);
    const { data, error } = useQuery({
        queryKey: key,
        enabled: enabled && client !== null,
        queryFn: ({ signal }) => requireClient(client).getContextUsage(sessionId, { signal }),
        retry: false,
    });
    if (!data) return { usage: null, unavailable: null, error };
    return data.available
        ? { usage: data, unavailable: null, error }
        : { usage: null, unavailable: data.reason, unavailableCode: data.reason_code, unavailableDetail: data.reason_detail, error };
}

/** Where each answer's time and tokens went; read only while `enabled`, and again once a turn ends. */
export function useChatPerformance(sessionId: string, { enabled, live }: { enabled: boolean; live: boolean }) {
    const client = useGaiaClient();
    const queryClient = useQueryClient();
    const key = contextKeys.performance(sessionId);
    const wasLive = useRef(live);
    useEffect(() => {
        if (wasLive.current && !live && enabled) void queryClient.invalidateQueries({ queryKey: key });
        wasLive.current = live;
    }, [live, enabled, queryClient, key]);
    return useQuery<ChatPerformance>({
        queryKey: key,
        enabled: enabled && client !== null,
        queryFn: ({ signal }) => requireClient(client).getChatPerformance(sessionId, { signal }),
        retry: false,
    });
}

/** How much history the chat replays against its model's window; read only while `enabled`, and again once a turn ends. */
export function useContextFit(sessionId: string, { enabled, live }: { enabled: boolean; live: boolean }) {
    const client = useGaiaClient();
    const queryClient = useQueryClient();
    const key = contextKeys.fit(sessionId);
    const wasLive = useRef(live);
    useEffect(() => {
        if (wasLive.current && !live && enabled) void queryClient.invalidateQueries({ queryKey: key });
        wasLive.current = live;
    }, [live, enabled, queryClient, key]);
    return useQuery<ContextFit>({
        queryKey: key,
        enabled: enabled && client !== null,
        queryFn: ({ signal }) => requireClient(client).getContextFit(sessionId, undefined, { signal }),
        retry: false,
    });
}

/** `mutateAsync({ sessionId, ctxSize })`: whether that window holds the chat's history. Keeps the answer as the chat's fit. */
export function useCheckContextFit() {
    const client = useGaiaClient();
    const queryClient = useQueryClient();
    return useMutation<ContextFit, Error, { sessionId: string; ctxSize: number }>({
        mutationFn: ({ sessionId, ctxSize }) => requireClient(client).getContextFit(sessionId, ctxSize),
        onSuccess: (fit, { sessionId }) => queryClient.setQueryData(contextKeys.fit(sessionId), fit),
    });
}

/** `mutateAsync({ sessionId, ctxSize })`: folds the chat's older turns into its summary so its history fits that window. */
export function useCompactChat() {
    const client = useGaiaClient();
    const queryClient = useQueryClient();
    return useMutation<ChatCompacted, Error, { sessionId: string; ctxSize: number }>({
        mutationFn: ({ sessionId, ctxSize }) => requireClient(client).compactChat(sessionId, ctxSize),
        onSuccess: (_done, { sessionId }) => {
            void queryClient.invalidateQueries({ queryKey: contextKeys.usage(sessionId) });
            void queryClient.invalidateQueries({ queryKey: contextKeys.fit(sessionId) });
        },
    });
}
