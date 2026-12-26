// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { useNotificationStore } from '../stores/notificationStore';
import { finishBeforeQuit } from '../utils/beforeQuit';
import { REMOVE_UNDO_MS } from '../utils/undo';

function notifyFailed(title: string): void {
    useNotificationStore.getState().addNotification({
        id: `delete-failed-${Date.now()}`,
        type: 'error',
        agentId: 'gaia',
        agentName: 'GAIA',
        title,
        message: '',
        timestamp: Date.now(),
        read: false,
        dismissed: false,
        priority: 'high',
    });
}

/**
 * A delete that waits on its Undo: the item leaves the screen at once, and *commit* runs when the
 * time is up, when another item is deleted, or when the view closes. Undo is exact, because
 * nothing has been deleted yet. When *commit* throws, *failed* puts the item back on screen and
 * says so in the view, and returns the words; after the view closes they become a notification.
 */
export function useUndoableDelete<T>(
    commit: (item: T, keepalive: boolean) => Promise<void>,
    failed: (err: unknown, item: T, viewOpen: boolean) => string,
) {
    const [pending, setPending] = useState<T | null>(null);
    // Waiting or being deleted: a row must not come back while its delete is on its way.
    const [gone, setGone] = useState<readonly T[]>([]);
    const waiting = useRef<{ item: T; timer: number } | null>(null);
    const running = useRef(new Set<Promise<string | null>>());
    const viewOpen = useRef(true);
    const callbacks = useRef({ commit, failed });
    callbacks.current = { commit, failed };

    const take = useCallback((): T | null => {
        const held = waiting.current;
        if (!held) return null;
        clearTimeout(held.timer);
        waiting.current = null;
        setPending(null);
        return held.item;
    }, []);

    /** Deletes the waiting item now; resolves once every running delete has finished, to what went wrong, if anything. */
    const flush = useCallback(async (keepalive = false): Promise<string | null> => {
        const item = take();
        if (item !== null) {
            const sent = callbacks.current.commit(item, keepalive).then(() => null, (err: unknown) => {
                const words = callbacks.current.failed(err, item, viewOpen.current);
                if (!viewOpen.current) notifyFailed(words);
                return words;
            }).finally(() => {
                running.current.delete(sent);
                setGone((g) => g.filter((x) => x !== item));
            });
            running.current.add(sent);
        }
        return (await Promise.all(running.current)).find((words) => words !== null) ?? null;
    }, [take]);

    const remove = useCallback((item: T) => {
        void flush();
        waiting.current = { item, timer: window.setTimeout(() => void flush(), REMOVE_UNDO_MS) };
        setPending(item);
        setGone((g) => [...g, item]);
    }, [flush]);

    const undo = useCallback((): T | null => {
        const item = take();
        setGone((g) => g.filter((x) => x !== item));
        return item;
    }, [take]);

    // Unmount may not run on a reload or quit, so pagehide commits too.
    useEffect(() => {
        const leave = () => void flush(true);
        window.addEventListener('pagehide', leave);
        viewOpen.current = true;
        const quitting = finishBeforeQuit(() => flush());
        return () => {
            quitting();
            viewOpen.current = false;
            window.removeEventListener('pagehide', leave);
            leave();
        };
    }, [flush]);

    return { pending, gone, remove, undo, flush };
}
