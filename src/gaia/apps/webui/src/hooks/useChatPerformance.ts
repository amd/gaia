// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from 'react';
import * as api from '../services/api';
import type { ChatPerformance } from '../types';
import { log } from '../utils/logger';
import { expectShape } from '../utils/responseShape';

export interface ChatPerformanceState {
    performance: ChatPerformance | null;
    error: string | null;
}

const EMPTY: ChatPerformanceState = { performance: null, error: null };

/**
 * A chat's model and per-answer speed and token counts, read when the chat
 * opens and again each time a reply ends; never on a timer.
 */
export function useChatPerformance(sessionId: string | null, busy: boolean): ChatPerformanceState {
    const [state, setState] = useState<ChatPerformanceState>(EMPTY);
    const [reads, setReads] = useState(0);

    const wasBusy = useRef(busy);
    useEffect(() => {
        const ended = wasBusy.current && !busy;
        wasBusy.current = busy;
        if (ended) setReads((n) => n + 1);
    }, [busy]);

    useEffect(() => { setState(EMPTY); }, [sessionId]);

    useEffect(() => {
        if (!sessionId) return undefined;
        let stale = false;
        (async () => {
            try {
                const performance = expectShape(
                    await api.getChatPerformance(sessionId),
                    (r) => Array.isArray(r.turns) && r.now != null,
                    'chat performance',
                );
                if (!stale) setState({ performance, error: null });
            } catch (err) {
                if (stale) return;
                log.chat.error(`Could not read the performance for session=${sessionId}`, err);
                setState({ performance: null, error: err instanceof Error ? err.message : String(err) });
            }
        })();
        return () => { stale = true; };
    }, [sessionId, reads]);

    return sessionId ? state : EMPTY;
}
