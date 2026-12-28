// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useMemo, useState, useSyncExternalStore, type RefObject } from 'react';
import { listDocuments } from '../services/api';
import { log } from '../utils/logger';
import { startDocumentRead, useChatStore } from '../stores/chatStore';
import { useScheduleStore } from '../stores/scheduleStore';
import { useWorkStore } from '../stores/workStore';
import { sessionDraftKeys, watchDraftKeys } from '../utils/savedDraft';
import { workSources, type Activity } from './workModel';
import type { WorkDesk, WorkProject } from '../types/api.gen';

const NONE: WorkProject[] = [];

function watchesLibrary(desk: WorkDesk | null) {
    if (!desk) return false;
    const projects = new Set<string>();
    for (const watch of desk.watches) {
        if (watch.paused || watch.due !== null) continue;
        if (watch.kind === 'document') return true;
        if (watch.kind === 'project') projects.add(watch.id);
    }
    return projects.size > 0 && desk.projects.some(p =>
        !p.archived && projects.has(p.id) && p.links.some(l => l.kind === 'document'));
}

export function useWorkAccess(ready: boolean, reloadSessions: RefObject<(reconnect?: boolean) => void>) {
    const connected = useChatStore((s) => s.backendConnected);
    useEffect(() => useChatStore.subscribe((next, prev) => {
        if (next.currentSessionId === prev.currentSessionId) return;
        const work = useWorkStore.getState();
        if (work.jump && work.jump.id !== next.currentSessionId) work.reveal(null);
    }), []);
    useEffect(() => {
        if (!ready || !connected) return;
        // Recheck new watches against fresh library metadata. The composer
        // and editor keep their own contents while we verify ownership.
        let pending: AbortController | undefined;
        const resume = async () => {
            if (document.hidden) return;
            pending?.abort();
            const request = new AbortController();
            pending = request;
            let timeout: number | undefined;
            let failed = false;
            const before = useWorkStore.getState();
            useWorkStore.setState({ library: 'checking' });
            try {
                if (!before.request && before.problem !== 'conflict') await before.load();
                if (pending !== request) return;
                const work = useWorkStore.getState();
                const chat = useChatStore.getState();
                // request is the entry point. A project can open a nested
                // file brief or a watch without changing the original request.
                if (work.unavailable || (!chat.draftDocumentIds.length && !work.request &&
                    !watchesLibrary(work.desk))) return;
                timeout = window.setTimeout(() => request.abort(), 8000);
                // A concurrent upload or delete can supersede this read.
                // Recheck once within the same deadline. Never signal ready
                // just because a different view wrote to the shared list.
                for (let attempt = 0; attempt < 2; attempt++) {
                    const read = startDocumentRead();
                    const { documents, total } = await listDocuments(request.signal);
                    if (pending !== request || useWorkStore.getState().unavailable) return;
                    if (request.signal.aborted || !Array.isArray(documents) || documents.length !== total) {
                        throw new Error('Incomplete document list');
                    }
                    if (!chat.setDocuments(documents, read)) continue;
                    if (documents.some(d => d.sessions_using > 0)) {
                        useWorkStore.setState({ sessionsReady: false });
                        reloadSessions.current(true);
                    }
                    return;
                }
                throw new Error('Document list changed during verification');
            } catch (err) {
                if (pending === request) {
                    failed = true;
                    log.doc.warn('Could not check followed library items', err);
                }
            } finally {
                window.clearTimeout(timeout);
                if (pending === request) {
                    pending = undefined;
                    useWorkStore.setState({ library: failed ? 'failed' : 'ready' });
                }
            }
        };
        const work = useWorkStore.getState();
        if (!document.hidden && !work.request && work.problem !== 'conflict') void work.load();
        window.addEventListener('focus', resume);
        window.addEventListener('gaia:check-work-files', resume);
        return () => {
            window.removeEventListener('focus', resume);
            window.removeEventListener('gaia:check-work-files', resume);
            const active = pending;
            pending = undefined;
            active?.abort();
            if (active) useWorkStore.setState({ library: 'ready' });
        };
    }, [ready, connected, reloadSessions]);
}

export function useSources() {
    const projects = useWorkStore((s) => s.desk?.projects ?? NONE);
    const library = useWorkStore(s => s.library);
    const verified = useWorkStore(s => s.sessionsReady) && library === 'ready';
    const sessions = useChatStore((s) => s.sessions);
    const documents = useChatStore((s) => s.documents);
    const schedules = useScheduleStore((s) => s.schedules);
    const sources = useMemo(() => workSources(sessions, documents, schedules, projects),
        [sessions, documents, schedules, projects]);
    return useMemo(() => verified ? sources : { ...sources, library, publicFiles: new Set<string>() }, [verified, sources, library]);
}

export function useActivity(): Activity {
    const drafts = useSyncExternalStore(watchDraftKeys, sessionDraftKeys);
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
