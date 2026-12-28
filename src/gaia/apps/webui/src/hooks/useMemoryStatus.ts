// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import { getMemorySettings } from '../services/memoryApi';
import { useChatStore } from '../stores/chatStore';
import { log } from '../utils/logger';

/** Null while checking. Only an explicit current 'on' can show suggestions. */
export type MemoryState = 'on' | 'off' | 'unknown' | null;

export function useMemoryStatus(): MemoryState {
    const settingsOpen = useChatStore(s => s.settingsSection !== null);
    const [state, setState] = useState<MemoryState>(null);
    useEffect(() => {
        if (settingsOpen) {
            setState(null);
            return;
        }
        let request = 0;
        const check = () => {
            const current = ++request;
            setState(null);
            if (document.hidden) return;
            getMemorySettings()
                .then(({ memory_enabled }) => {
                    if (current === request) setState(memory_enabled === true ? 'on' : 'off');
                })
                .catch((err) => {
                    if (current !== request) return;
                    log.ui.error('Could not read the memory setting', err);
                    setState('unknown');
                });
        };
        check();
        window.addEventListener('focus', check);
        document.addEventListener('visibilitychange', check);
        return () => {
            ++request;
            window.removeEventListener('focus', check);
            document.removeEventListener('visibilitychange', check);
        };
    }, [settingsOpen]);
    return settingsOpen ? null : state;
}
