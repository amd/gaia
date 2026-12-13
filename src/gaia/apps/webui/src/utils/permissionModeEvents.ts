// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef } from 'react';
import type { CommandsAskReason, PermissionMode } from '../types';

/** Keeps the composer chip and the session panel showing the same mode. */
const EVENT = 'gaia:permission-mode';

interface Detail {
    sessionId: string;
    mode: PermissionMode;
    /** Workspace mode: why commands still ask, as the backend said; null when they don't. */
    commandsAsk: CommandsAskReason | null;
}

export function announcePermissionMode(
    sessionId: string, mode: PermissionMode, commandsAsk: CommandsAskReason | null = null,
): void {
    window.dispatchEvent(new CustomEvent<Detail>(EVENT, { detail: { sessionId, mode, commandsAsk } }));
}

export function usePermissionModeEvents(
    sessionId: string | null, onMode: (mode: PermissionMode, commandsAsk: CommandsAskReason | null) => void,
): void {
    const cb = useRef(onMode);
    cb.current = onMode;
    useEffect(() => {
        if (!sessionId) return;
        const handler = (e: Event) => {
            const detail = (e as CustomEvent<Detail>).detail;
            if (detail?.sessionId === sessionId) cb.current(detail.mode, detail.commandsAsk ?? null);
        };
        window.addEventListener(EVENT, handler);
        return () => window.removeEventListener(EVENT, handler);
    }, [sessionId]);
}
