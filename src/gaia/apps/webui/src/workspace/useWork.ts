// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type RefObject } from 'react';
import { listDocuments } from '../services/api';
import { log } from '../utils/logger';
import { onSessionRemoved, startDocumentRead, useChatStore } from '../stores/chatStore';
import { useScheduleStore } from '../stores/scheduleStore';
import { useWorkStore } from '../stores/workStore';
import { draftEditTimes, NEW_CHAT_DRAFT_KEY, readDraft, sessionDraftKeys, watchDraftKeys } from '../utils/savedDraft';
import { takeDraftProject } from './projectLink';
import { workSources, type Activity } from './workModel';
import type { WorkDesk, WorkProject, WorkWatch } from '../types/api.gen';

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

export function useWorkAccess(ready: boolean, reloadSessions: RefObject<(reconnect?: boolean, until?: AbortSignal) => Promise<boolean>>) {
    const connected = useChatStore((s) => s.backendConnected);
    useEffect(() => useChatStore.subscribe((next, prev) => {
        if (next.currentSessionId === prev.currentSessionId) return;
        const work = useWorkStore.getState();
        if (next.currentSessionId && !work.drafting && !readDraft(NEW_CHAT_DRAFT_KEY)) takeDraftProject();
        if (work.jump && work.jump.id !== next.currentSessionId) work.reveal(null);
    }), []);
    // Once a private chat is gone, nothing else says that the note on its follow was private.
    useEffect(() => onSessionRemoved((id, chat) => {
        const { desk, save } = useWorkStore.getState();
        const kept = (w: WorkWatch) => w.kind !== 'chat' || w.id !== id;
        if (chat?.private && !desk?.watches.every(kept)) {
            void save(d => d.watches.every(kept) ? d : { ...d, watches: d.watches.filter(kept) }, 'feedback');
        }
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
            const before = useWorkStore.getState();
            // A skipped refresh cannot clear a failure. If a second focus
            // interrupts a retry, it inherits the outstanding check.
            let failed = before.library !== 'ready';
            useWorkStore.setState({ library: 'checking' });
            try {
                if (!before.request) await before.load();
                if (pending !== request) return;
                const work = useWorkStore.getState();
                const chat = useChatStore.getState();
                // request is the entry point. A project can open a nested
                // file brief or a watch without changing the original request.
                // The document library also serves clients without My work.
                // A denied profile request must never release a waiting Send.
                if (!chat.draftDocumentIds.length && (work.unavailable ||
                    (!failed && !work.request && !watchesLibrary(work.desk)))) return;
                timeout = window.setTimeout(() => request.abort(), 8000);
                // A concurrent upload or delete can supersede this read.
                // Recheck once within the same deadline. Never signal ready
                // just because a different view wrote to the shared list.
                for (let attempt = 0; attempt < 2; attempt++) {
                    const read = startDocumentRead();
                    const { documents, total } = await listDocuments(request.signal);
                    if (pending !== request) return;
                    if (request.signal.aborted || !Array.isArray(documents) || documents.length !== total) {
                        throw new Error('Incomplete document list');
                    }
                    // Check owners before publishing new files. A focus click
                    // on a confirmed card should survive an unchanged reply.
                    if (!useWorkStore.getState().unavailable && documents.some(d => d.sessions_using > 0)) {
                        const ready = await reloadSessions.current(true, request.signal);
                        if (pending !== request) return;
                        if (!ready || request.signal.aborted) throw new Error('Incomplete document ownership');
                    }
                    if (chat.setDocuments(documents, read)) {
                        failed = false;
                        return;
                    }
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
        if (!document.hidden && work.library === 'failed') void resume();
        else if (!document.hidden && !work.request) void work.load();
        window.addEventListener('focus', resume);
        window.addEventListener('gaia:check-work-files', resume);
        return () => {
            window.removeEventListener('focus', resume);
            window.removeEventListener('gaia:check-work-files', resume);
            const active = pending;
            pending = undefined;
            active?.abort();
            if (active) useWorkStore.setState({ library: 'failed' });
        };
    }, [ready, connected, reloadSessions]);
}

export function useSources(surface?: 'cards') {
    const projects = useWorkStore((s) => s.desk?.projects ?? NONE);
    const library = useWorkStore(s => s.library);
    const ready = useWorkStore(s => s.sessionsReady);
    const filesRead = useChatStore(s => s.documentsRead);
    const verified = ready && library === 'ready';
    const sessions = useChatStore((s) => s.sessions);
    const documents = useChatStore((s) => s.documents);
    const schedules = useScheduleStore((s) => s.schedules);
    const sources = useMemo(() => ({ ...workSources(sessions, documents, schedules, projects), filesUnread: !filesRead }),
        [sessions, documents, schedules, projects, filesRead]);
    // Only keep the exact, already visible sources for a foreground
    // refresh. A new project, owner or file must pass its own check.
    const shown = useRef<typeof sources | null>(null);
    useLayoutEffect(() => {
        if (surface !== 'cards' || !ready || library === 'failed') shown.current = null;
        else if (verified) shown.current = sources;
    }, [surface, ready, verified, sources, library]);
    const keep = ready && library === 'checking' && shown.current === sources;
    return useMemo(() => verified || keep ? sources : { ...sources, library, unchecked: !ready, publicFiles: new Set<string>(), lastPublic: sources.publicFiles },
        [verified, keep, sources, library, ready]);
}

export function useActivity(): Activity {
    const drafts = useSyncExternalStore(watchDraftKeys, sessionDraftKeys);
    const edits = useMemo(() => draftEditTimes(drafts), [drafts]);
    const awaiting = useChatStore((s) => s.awaitingBySession);
    const running = useChatStore((s) => s.runningSessionIds);
    const queued = useChatStore((s) => s.queuedSessionIds);
    return useMemo(() => ({ drafts, edits, awaiting, busy: new Set([...running, ...queued]) }),
        [drafts, edits, awaiting, running, queued]);
}

/** No ticking clock. Re-evaluate on return, at a reminder or the next local day. */
export function useWorkTime(desk: WorkDesk | null) {
    const [now, setNow] = useState(Date.now);
    useEffect(() => {
        const check = () => setNow(Date.now());
        const midnight = new Date(now);
        midnight.setHours(24, 0, 0, 0);
        let next = desk?.watches.reduce((at, w) =>
            !w.paused && w.due && w.due > now ? Math.min(at, w.due) : at, midnight.valueOf());
        if (next) for (const task of desk?.tasks ?? []) {
            if (task.status !== 'done' && task.due_at !== null && task.due_at > now)
                next = Math.min(next, task.due_at);
        }
        const timer = next && Number.isFinite(next)
            ? window.setTimeout(check, Math.max(1, Math.min(2147483647, next - Date.now()))) : undefined;
        window.addEventListener('focus', check);
        return () => { window.clearTimeout(timer); window.removeEventListener('focus', check); };
    }, [desk, now]);
    return now;
}
