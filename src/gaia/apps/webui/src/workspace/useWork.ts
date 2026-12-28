// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { useChatStore } from '../stores/chatStore';
import { useScheduleStore } from '../stores/scheduleStore';
import { useWorkStore } from '../stores/workStore';
import { draftKeys, watchDraftKeys } from '../utils/savedDraft';
import { workSources, type Activity } from './workModel';
import type { WorkDesk, WorkProject } from '../types/api.gen';

const NONE: WorkProject[] = [];

export function useWorkAccess(ready: boolean) {
    const connected = useChatStore((s) => s.backendConnected);
    useEffect(() => useChatStore.subscribe((next, prev) => {
        if (next.currentSessionId === prev.currentSessionId) return;
        const work = useWorkStore.getState();
        if (work.jump && work.jump.id !== next.currentSessionId) work.reveal(null);
    }), []);
    useEffect(() => {
        if (!ready || !connected) return;
        const refresh = () => {
            const work = useWorkStore.getState();
            if (document.hidden || work.request || work.problem === 'conflict') return;
            void work.load();
        };
        refresh();
        window.addEventListener('focus', refresh);
        return () => window.removeEventListener('focus', refresh);
    }, [ready, connected]);
}

export function useSources() {
    const projects = useWorkStore((s) => s.desk?.projects ?? NONE);
    const sessions = useChatStore((s) => s.sessions);
    const documents = useChatStore((s) => s.documents);
    const schedules = useScheduleStore((s) => s.schedules);
    return useMemo(() => workSources(sessions, documents, schedules, projects),
        [sessions, documents, schedules, projects]);
}

export function useActivity(): Activity {
    const drafts = useSyncExternalStore(watchDraftKeys, draftKeys);
    const awaiting = useChatStore((s) => s.awaitingBySession);
    const running = useChatStore((s) => s.runningSessionIds);
    const queued = useChatStore((s) => s.queuedSessionIds);
    return useMemo(() => ({ drafts, awaiting, busy: new Set([...running, ...queued]) }),
        [drafts, awaiting, running, queued]);
}

/** No ticking clock. Re-evaluate on return, at a reminder or the next local day. */
export function useWorkTime(desk: WorkDesk | null) {
    const [now, setNow] = useState(Date.now);
    useEffect(() => {
        const check = () => setNow(Date.now());
        const midnight = new Date(now);
        midnight.setHours(24, 0, 0, 0);
        const next = desk?.watches.reduce((at, w) =>
            !w.paused && w.due && w.due > now ? Math.min(at, w.due) : at, midnight.valueOf());
        const timer = next && Number.isFinite(next)
            ? window.setTimeout(check, Math.max(1, Math.min(2147483647, next - Date.now()))) : undefined;
        window.addEventListener('focus', check);
        return () => { window.clearTimeout(timer); window.removeEventListener('focus', check); };
    }, [desk, now]);
    return now;
}
