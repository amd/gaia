// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import { getMemorySettings } from '../services/memoryApi';
import { useChatStore } from '../stores/chatStore';
import { log } from '../utils/logger';

/** Null until confirmed, when hidden or while editing settings. */
export type MemoryState = 'on' | 'off' | 'unknown' | null;

export function useMemoryStatus() {
    const settingsOpen = useChatStore(s => s.settingsSection !== null);
    // Hide suggestions immediately on minimize. Remember only which choice
    // Send must compare against when the same draft becomes visible again.
    const [lastChecked, setLastChecked] = useState<MemoryState>(null);
    const [phase, setPhase] = useState<'hidden' | 'checking' | 'visible'>('hidden');
    const [attempt, setAttempt] = useState(0);
    useEffect(() => {
        if (settingsOpen) {
            setPhase('hidden');
            return;
        }
        let cancel: (() => void) | undefined;
        const check = () => {
            cancel?.();
            if (document.hidden) {
                setPhase('hidden');
                return;
            }
            // An activation click can land between pointerdown and pointerup.
            // Preserve visible controls, but don't reveal a hidden hand early.
            setPhase(current => current === 'hidden' ? current : 'checking');
            const controller = new AbortController();
            const { signal } = controller;
            const finish = (value: MemoryState) => {
                setLastChecked(value);
                setPhase('visible');
            };
            const timer = window.setTimeout(() => {
                controller.abort();
                finish('unknown');
            }, 8_000);
            cancel = () => {
                window.clearTimeout(timer);
                controller.abort();
            };
            getMemorySettings(signal)
                .then(({ memory_enabled }) => {
                    if (!signal.aborted) finish(memory_enabled === true ? 'on' : 'off');
                })
                .catch((err) => {
                    if (signal.aborted) return;
                    log.ui.error('Could not read the memory setting', err);
                    finish('unknown');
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
    return {
        memory: settingsOpen || phase === 'hidden' ? null : lastChecked,
        lastChecked,
        checking: settingsOpen || phase !== 'visible',
        retry: () => { setPhase('hidden'); setAttempt(n => n + 1); },
    };
}
