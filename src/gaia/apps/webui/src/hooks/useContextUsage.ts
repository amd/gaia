// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import * as api from '../services/api';
import { log } from '../utils/logger';
import type { ContextUsage } from '../types';

/** How full the chat's context window is, for the composer's meter; null when it can't be measured. */
export function useContextUsage(sessionId: string, isStale: () => boolean) {
    const [contextUsage, setContextUsage] = useState<ContextUsage | null>(null);
    const revision = useRef(0);

    useEffect(() => {
        setContextUsage(null);
    }, [sessionId]);

    const refreshContext = useCallback(() => {
        const requested = ++revision.current;
        setContextUsage((prev) => prev?.live ? { ...prev, live: undefined } : prev);
        api.getContextUsage(sessionId)
            .then((r) => {
                if (isStale() || requested !== revision.current) return;
                setContextUsage(r.available ? r : null);
            })
            .catch((err) => log.chat.error(`Could not measure the context for session=${sessionId}`, err));
    }, [sessionId, isStale]);
    useEffect(() => { refreshContext(); }, [refreshContext]);

    /** A measurement the running turn streamed. */
    const streamContext = useCallback((usage: ContextUsage) => {
        ++revision.current;
        setContextUsage(usage);
    }, []);

    // Opening the panel fetches the last saved answer, which can be minutes behind the stream.
    const showContextUsage = useCallback((usage: ContextUsage) => {
        setContextUsage((prev) => prev?.live ? prev : usage);
    }, []);

    return { contextUsage, refreshContext, showContextUsage, streamContext };
}
