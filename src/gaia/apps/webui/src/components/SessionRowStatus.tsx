// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * How a chat stands, in its row: the mark in the icon's place and the line under
 * the title. Each part reads its own chat's activity from the store, so a new step
 * or another second redraws that line and never the list.
 */

import { useEffect, useMemo, useState } from 'react';
import { useChatStore } from '../stores/chatStore';
import type { MessageKey } from '../i18n/registry';
import type { Translate } from '../i18n/translator';
import { useT } from '../i18n/useT';
import type { AwaitingUser } from '../types';
import { placeInLine } from '../utils/chatAlerts';
import { runStart } from '../utils/runActivity';
import { runAskText, runStepView, runTime, toolStepView, withoutGloss, type RunStepView } from '../utils/runStep';
import type { RowStatus } from '../utils/sessionGrouping';
import { StatusEyes } from './StatusEyes';
import { StatusRing, StatusWord, type RingStatus } from './StatusRing';

export const STATUS_LABEL: Record<RowStatus, MessageKey> = {
    running: 'row.status.running',
    queued: 'row.status.queued',
    waiting: 'row.status.waiting',
    done: 'row.status.done',
    stopped: 'row.status.stopped',
    failed: 'row.status.failed',
};

const RING: Record<Exclude<RowStatus, 'running' | 'queued'>, RingStatus> = {
    waiting: 'needs', done: 'ready', stopped: 'stopped', failed: 'failed',
};

/** A chat's place in line for the GPU, 1-based; empty while unknown. */
export function placeText(t: Translate, place: number): string {
    return place === 1 ? t('row.nextInLine') : place > 1 ? placeInLine(t, 'row.queuePlace', place) : '';
}

/** Chats seen at work in this window: only they smile when they finish, not every unread chat at launch. */
const seenAtWork = new Set<string>();

/** What a running chat is on. The open chat knows its own step before the poll does. */
function useRunStep(id: string, open: boolean): RunStepView {
    const t = useT();
    const polled = useChatStore((s) => s.activityBySession[id]?.step);
    const own = useChatStore((s) => {
        const last = open ? s.agentSteps[s.agentSteps.length - 1] : undefined;
        if (!last?.active) return null;
        return last.type === 'thinking' ? 'thinking' : last.type === 'tool' ? last : null;
    });
    return useMemo(() => {
        if (own === 'thinking') return runStepView({ kind: 'thinking' }, t);
        if (own) return toolStepView(own, polled?.tool === own.tool ? polled?.status : null, t);
        return runStepView(polled ?? undefined, t);
    }, [own, polled, t]);
}

function WorkingEyes({ id, open }: { id: string; open: boolean }) {
    return <StatusEyes act={useRunStep(id, open).act} />;
}

/** The eyes smile once at a job done, then leave the check. */
function ReadyMark({ id }: { id: string }) {
    const [smiling, setSmiling] = useState(() => seenAtWork.has(id));
    if (!smiling) return <StatusRing status="ready" />;
    return <StatusEyes act="happy" onDone={() => { seenAtWork.delete(id); setSmiling(false); }} />;
}

/** The mark in a row's icon slot while the chat has a status. */
export function RowStatusMark({ id, open, status }: { id: string; open: boolean; status: RowStatus }) {
    useEffect(() => {
        if (status === 'running') seenAtWork.add(id);
        else if (status === 'failed' || status === 'stopped') seenAtWork.delete(id);
    }, [id, status]);
    switch (status) {
        case 'running':
            return <WorkingEyes id={id} open={open} />;
        case 'queued':
            return <StatusEyes act="sleepy" />;
        case 'done':
            return <ReadyMark id={id} />;
        default:
            return <StatusRing status={RING[status]} />;
    }
}

const Dot = () => <span className="sb-row-dot" aria-hidden="true">·</span>;

/** What the word is about. The tooltip keeps a label's English half, which the row has no room for. */
function Detail({ text }: { text: string }) {
    return <><Dot /><span className="sb-row-detail" dir="auto" title={text}>{withoutGloss(text)}</span></>;
}

/** How long a run has gone on, by the second and then by the minute. */
function Elapsed({ since }: { since: number }) {
    const t = useT();
    const [text, setText] = useState(() => runTime(Date.now() - since, t));
    useEffect(() => {
        const update = () => setText(runTime(Date.now() - since, t));
        update();
        // Not setVisibleInterval: Windows can call a window hidden while its text is still on screen.
        const timer = setInterval(update, 1_000);
        return () => clearInterval(timer);
    }, [since, t]);
    return <><Dot /><span className="sb-row-elapsed"><bdi>{text}</bdi></span></>;
}

function RunningLine({ id, open, wordOnly }: { id: string; open: boolean; wordOnly: boolean }) {
    const t = useT();
    const { word, detail } = useRunStep(id, open);
    const since = useChatStore((s) => runStart(s.turnStarts[id], s.activityBySession[id]?.startedAt));
    return (
        <>
            <StatusWord status="working" word={word} />
            {detail && !wordOnly && <Detail text={detail} />}
            {since !== undefined && <Elapsed since={since} />}
        </>
    );
}

/** What a paused chat asks, else how long ago it paused. */
function AskLine({ id, asks, time, wordOnly }: { id: string; asks: AwaitingUser | null; time: string; wordOnly: boolean }) {
    const t = useT();
    const ask = useChatStore((s) => s.activityBySession[id]?.ask);
    const text = useMemo(() => (wordOnly ? '' : runAskText(ask ?? undefined, t)), [ask, t, wordOnly]);
    return (
        <>
            <StatusWord status="needs" word={t.bare(asks === 'question' ? 'row.status.question' : STATUS_LABEL.waiting)} />
            {(text || time) && <Detail text={text || time} />}
        </>
    );
}

/** The line under the title: a coloured word, what it is about, and for how long. */
export function RowStatusLine({ id, open, status, asks, place, time, wordOnly }: {
    id: string;
    open: boolean;
    status: RowStatus;
    asks: AwaitingUser | null;
    /** 1-based place in line for the GPU; 0 while unknown. */
    place: number;
    time: string;
    /** Say no step or question: the chat has no title, which GAIA also does to keep a private fact off the list. */
    wordOnly: boolean;
}) {
    const t = useT();
    let line;
    if (status === 'running') {
        line = <RunningLine id={id} open={open} wordOnly={wordOnly} />;
    } else if (status === 'waiting') {
        line = <AskLine id={id} asks={asks} time={time} wordOnly={wordOnly} />;
    } else if (status === 'queued') {
        const where = placeText(t, place);
        line = (
            <>
                <StatusWord status="queued" word={t.bare('row.status.inLine')} />
                {where && <Detail text={where} />}
            </>
        );
    } else {
        line = (
            <>
                <StatusWord status={RING[status]} word={t.bare(STATUS_LABEL[status])} />
                {time && <Detail text={time} />}
            </>
        );
    }
    return <span className="sb-row-status">{line}</span>;
}

/** The collapsed sidebar has no rows, so one button says whether any chat is working or needs you. */
export function CollapsedRuns({ statuses, onOpen }: { statuses: readonly (RowStatus | null)[]; onOpen: () => void }) {
    const t = useT();
    const count = (status: RowStatus) => statuses.filter((s) => s === status).length;
    const [needs, working, queued] = [count('waiting'), count('running'), count('queued')];
    if (needs + working + queued === 0) return null;
    const label = [
        needs && t.plural('sidebar.runs.needsYou', needs),
        working && t.plural('sidebar.runs.working', working),
        queued && t.plural('sidebar.runs.queued', queued),
    ].filter(Boolean).join(', ');
    const [mark, shown] = needs
        ? [<StatusRing key="needs" status="needs" size={18} />, needs]
        : working
            ? [<StatusEyes key="working" act="tool" />, working]
            : [<StatusEyes key="queued" act="sleepy" />, queued];
    return (
        <button type="button" className="sb-nav-item sb-runs" onClick={onOpen} aria-label={label} title={label}>
            {mark}
            <span className="sb-runs-count" aria-hidden="true">{shown}</span>
        </button>
    );
}
