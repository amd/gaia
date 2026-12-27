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
 * nothing has been deleted yet. *commit* reports its own failure and can return a reason to stop a dependent action.
 */
export function useUndoableDelete<T>(commit: (item: T, keepalive: boolean) => Promise<string | void>) {
    const [pending, setPending] = useState<T | null>(null);
    // Waiting or being deleted: a row must not come back while its delete is on its way.
    const [gone, setGone] = useState<readonly T[]>([]);
    const waiting = useRef<{ item: T; timer: number } | null>(null);
    const running = useRef(new Set<Promise<string | void>>());
    const viewOpen = useRef(true);
    const commitRef = useRef(commit);
    commitRef.current = commit;

    const take = useCallback((): T | null => {
        const held = waiting.current;
        if (!held) return null;
        clearTimeout(held.timer);
        waiting.current = null;
        setPending(null);
        return held.item;
    }, []);

    /** Wait for all current deletes. A failure stops this action, not a later, deliberate retry. */
    const flush = useCallback(async (keepalive = false): Promise<string | void> => {
        const item = take();
        if (item !== null) {
            const sent = commitRef.current(item, keepalive).then((error) => {
                // The view that would have said so is gone.
                if (error && !viewOpen.current) notifyFailed(error);
                return error;
            }).finally(() => {
                running.current.delete(sent);
                setGone((g) => g.filter((x) => x !== item));
            });
            running.current.add(sent);
        }
        const results = await Promise.all(running.current);
        return results.find((error) => !!error);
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
        const quitting = finishBeforeQuit(async () => (await flush()) || null);
        return () => {
            viewOpen.current = false;
            quitting();
            window.removeEventListener('pagehide', leave);
            leave();
        };
    }, [flush]);

    return { pending, gone, remove, undo, flush };
}
