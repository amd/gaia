// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import { getMemorySettings } from '../services/memoryApi';
import { useChatStore } from '../stores/chatStore';
import { log } from '../utils/logger';

/** Null while checking. Only an explicit current 'on' can show suggestions. */
export type MemoryState = 'on' | 'off' | 'unknown' | null;

export function useMemoryStatus() {
    const settingsOpen = useChatStore(s => s.settingsSection !== null);
    const [state, setState] = useState<MemoryState>(null);
    const [attempt, setAttempt] = useState(0);
    useEffect(() => {
        if (settingsOpen) {
            setState(null);
            return;
        }
        let cancel: (() => void) | undefined;
        const check = () => {
            cancel?.();
            setState(null);
            if (document.hidden) return;
            const controller = new AbortController();
            const { signal } = controller;
            const timer = window.setTimeout(() => {
                controller.abort();
                setState('unknown');
            }, 8_000);
            cancel = () => {
                window.clearTimeout(timer);
                controller.abort();
            };
            getMemorySettings(signal)
                .then(({ memory_enabled }) => {
                    if (!signal.aborted) setState(memory_enabled === true ? 'on' : 'off');
                })
                .catch((err) => {
                    if (signal.aborted) return;
                    log.ui.error('Could not read the memory setting', err);
                    setState('unknown');
                }).finally(() => window.clearTimeout(timer));
        };
        check();
        window.addEventListener('focus', check);
        document.addEventListener('visibilitychange', check);
        return () => {
            cancel?.();
            window.removeEventListener('focus', check);
            document.removeEventListener('visibilitychange', check);
        };
    }, [attempt, settingsOpen]);
    return { memory: settingsOpen ? null : state, retry: () => { setState(null); setAttempt(n => n + 1); } };
}
