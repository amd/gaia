// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useMemo, useRef, useState } from 'react';
import { Check, CircleAlert, Square, X } from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { useChatStore } from '../stores/chatStore';
import { selectPromptingSessionIds, useNotificationStore } from '../stores/notificationStore';
import { ref, type MessageKey } from '../i18n/registry';
import { useT } from '../i18n/useT';
import { openChat } from '../utils/openChat';
import { childrenToShow, sessionRowStatus, type LiveRuns, type RowStatus } from '../utils/sessionGrouping';
import { shownTitle } from '../utils/sessionTitle';
import type { Session } from '../types';

/** Started chats shown before "+N more". */
export const SHOWN_STARTED = 4;
/** The least room a chat's button needs for its title to tell it from the others. */
export const STARTED_CHAT_MIN_PX = 190;
// The label, "+N more" and the header's own buttons beside the row.
const STARTED_ROW_FIXED_PX = 340;

/** How many chats fit the row at a readable width; the rest go behind "+N more". */
export function startedThatFit(rowWidth: number): number {
    if (!(rowWidth > 0)) return SHOWN_STARTED;
    return Math.max(1, Math.min(SHOWN_STARTED, Math.floor((rowWidth - STARTED_ROW_FIXED_PX) / STARTED_CHAT_MIN_PX)));
}

const startedAt = (s: Session) => {
    const ms = new Date(s.created_at).getTime();
    return Number.isNaN(ms) ? 0 : ms;
};

function stateKey(status: RowStatus | null, s: Session): MessageKey | null {
    switch (status) {
        case 'running': return 'session.state.working';
        case 'queued': return 'row.status.queued';
        case 'waiting': return 'session.state.waiting';
        case 'failed': return 'session.state.failed';
        case 'done': return s.last_run_status === 'stopped' ? 'session.state.stopped' : 'session.state.done';
        default: return null;
    }
}

/** A state as a shape, not only a colour: done and waiting are near the same hue. */
export function StateMark({ status, stopped = false }: { status: RowStatus | null; stopped?: boolean }) {
    switch (status) {
        case 'waiting': return <CircleAlert size={13} className="state-mark is-waiting" aria-hidden="true" />;
        case 'failed': return <X size={13} className="state-mark is-failed" aria-hidden="true" />;
        case 'done': return stopped
            ? <Square size={10} className="state-mark is-stopped" aria-hidden="true" />
            : <Check size={13} className="state-mark is-done" aria-hidden="true" />;
        case 'running':
        case 'queued': return <span className={`sb-dot is-${status}`} aria-hidden="true" />;
        default: return <span className="sb-dot" aria-hidden="true" />;
    }
}

/** The chats the open chat started, each with how it is doing; a title opens it. */
export function StartedChats({ session }: { session: Session | undefined }) {
    const t = useT();
    const id = session?.id;
    const kids = useChatStore(useShallow((s) => (id ? s.sessions.filter((x) => x.parent_session_id === id && x.id !== id) : [])));
    const running = useChatStore((s) => s.runningSessionIds);
    const queued = useChatStore((s) => s.queuedSessionIds);
    const awaiting = useChatStore((s) => s.awaitingBySession);
    const prompting = useNotificationStore(useShallow(selectPromptingSessionIds));
    const [all, setAll] = useState(false);
    const rowRef = useRef<HTMLDivElement>(null);
    const [fit, setFit] = useState(SHOWN_STARTED);
    const hasKids = kids.length > 0;
    useEffect(() => {
        const row = rowRef.current;
        if (!row || typeof ResizeObserver === 'undefined') return undefined;
        // The header, not the row: the row is only as wide as what it holds.
        const header = row.closest('.task-header') ?? row.parentElement;
        if (!header) return undefined;
        const measure = () => setFit(startedThatFit(header.clientWidth));
        measure();
        const watch = new ResizeObserver(measure);
        watch.observe(header);
        return () => watch.disconnect();
    }, [hasKids]);
    const live: LiveRuns = useMemo(() => ({ running, queued, awaiting, prompting }), [running, queued, awaiting, prompting]);
    const ordered = useMemo(
        () => [...kids].sort((a, b) => startedAt(a) - startedAt(b) || a.id.localeCompare(b.id)),
        [kids],
    );
    if (!id || ordered.length === 0) return null;
    const shown = all ? ordered : childrenToShow(ordered, live, id, fit);
    const anyWaiting = ordered.some((k) => sessionRowStatus(k, live) === 'waiting');
    return (
        <div className="task-started" role="group" aria-label={t('session.startedAria')}>
            {anyWaiting && <p className="task-started-alert">{t('session.startedNeedsYou')}</p>}
            <div ref={rowRef} className={`task-started-row${all ? ' is-all' : ''}`}>
                <span className="task-started-label">{t.bare('session.startedLabel')}</span>
                {shown.map((k) => {
                    const status = sessionRowStatus(k, live);
                    const title = shownTitle(t, k);
                    const state = stateKey(status, k);
                    return (
                        <button
                            key={k.id}
                            type="button"
                            className="task-started-chat"
                            data-status={status ?? undefined}
                            onClick={() => openChat(k.id)}
                            aria-label={state ? t('session.startedChat', { title, state: ref(state) }) : title}
                            title={title}
                        >
                            <StateMark status={status} stopped={k.last_run_status === 'stopped'} />
                            <bdi className="task-started-title" dir="auto">{title}</bdi>
                            {status === 'waiting' && <span className="task-started-needs">{t.bare('session.state.waiting')}</span>}
                        </button>
                    );
                })}
                {ordered.length > fit && (
                    <button type="button" className="task-started-more" aria-expanded={all} onClick={() => setAll(!all)}>
                        {all ? t('session.startedFewer') : t('session.startedMore', { n: ordered.length - shown.length })}
                    </button>
                )}
            </div>
        </div>
    );
}
