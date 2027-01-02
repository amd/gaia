// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';

import { LIST_LOAD_TIMEOUT_MS } from '@/api/constants';
import { GaiaNetworkError } from '@/api/errors';

import { useGaiaClient } from './GaiaClientProvider';

/** What a list screen needs from a query; a TanStack query result fits. */
export interface LoadQuery {
    isPending: boolean;
    error: unknown;
    refetch: () => unknown;
}

export type LoadPhase = 'noPc' | 'loading' | 'failed' | 'ready';

export interface LoadGate {
    phase: LoadPhase;
    /** The failure to describe while `phase` is `failed`; a read that never answered is a network error. */
    error: unknown;
    retry: () => void;
}

/**
 * Settles a screen's first read into one of four phases, so a skeleton is never final: no PC means a disabled
 * query that stays pending, an unanswered read turns into a failure after `timeoutMs`, and Try again restarts both.
 */
export function useLoadGate(
    queries: readonly LoadQuery[],
    { active = true, timeoutMs = LIST_LOAD_TIMEOUT_MS }: { active?: boolean; timeoutMs?: number } = {},
): LoadGate {
    const noPc = useGaiaClient() === null;
    const [attempt, setAttempt] = useState(0);
    const [timedOutAttempt, setTimedOutAttempt] = useState<number | null>(null);

    const failure = queries.find((q) => q.error)?.error ?? null;
    const pending = active && !noPc && !failure && queries.some((q) => q.isPending);

    useEffect(() => {
        if (!pending) return undefined;
        const timer = setTimeout(() => setTimedOutAttempt(attempt), timeoutMs);
        return () => clearTimeout(timer);
    }, [pending, attempt, timeoutMs]);

    const timedOut = pending && timedOutAttempt === attempt;
    const retry = () => {
        setAttempt((n) => n + 1);
        for (const q of queries) void q.refetch();
    };

    if (!active) return { phase: 'ready', error: null, retry };
    if (noPc) return { phase: 'noPc', error: null, retry };
    if (failure) return { phase: 'failed', error: failure, retry };
    if (timedOut) return { phase: 'failed', error: new GaiaNetworkError('', new Error('timed out')), retry };
    return { phase: pending ? 'loading' : 'ready', error: null, retry };
}
