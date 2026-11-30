// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { AlertCircle, Check, RotateCw } from 'lucide-react';
import { useT, type Translate } from '../../i18n/useT';
import type { MessageKey } from '../../i18n/registry';
import * as api from '../../services/api';
import type { AgentDownload, AgentPrograms, DownloadableAgent } from '../../types';
import { formatBytes, ltrIn } from './format';
import './setup.css';

const POLL_MS = 1000;

const messageOf = (err: unknown) => (err instanceof Error ? err.message : String(err));

const REFUSALS: Record<string, MessageKey> = {
    gaiacpp_update_chat_busy: 'setup.agent.refused.updateChatBusy',
    gaiacpp_update_setup_busy: 'setup.agent.refused.updateSetupBusy',
    gaiacpp_already_installed: 'setup.agent.refused.alreadyInstalled',
};

/** The job as this UI holds it: a refusal the server explained is kept as a message key. */
export type AgentDownloadView = AgentDownload & { refusal?: MessageKey };

/** The download running now, if any, and whose it is. */
export function runningDownload(listing: AgentPrograms): { id: DownloadableAgent; job: AgentDownload } | null {
    const all: Partial<Record<DownloadableAgent, AgentDownload>> = { gaiacpp: listing.download, ...listing.downloads };
    for (const id of ['gaiacpp', 'gaiacode'] as const) {
        const job = all[id];
        if (job?.state === 'downloading') return { id, job };
    }
    return null;
}

/**
 * One agent program's download: start (or join) it, poll it once a second while
 * it runs, and call `onDone` once when it finishes, saying whether `start` here
 * began it and which program it was. `start()` with no id retries the last one.
 */
export function useAgentDownload(onDone: (startedHere: boolean, id: DownloadableAgent) => void) {
    const [job, setJob] = useState<AgentDownloadView | null>(null);
    const [program, setProgram] = useState<DownloadableAgent>('gaiacpp');
    const programRef = useRef<DownloadableAgent>('gaiacpp');
    // The server answered "idle" mid-download: it restarted and the download is gone.
    const [interrupted, setInterrupted] = useState(false);
    const doneRef = useRef(onDone);
    doneRef.current = onDone;
    const finished = useRef(false);
    const startedHere = useRef(false);

    const start = useCallback(async (id?: DownloadableAgent) => {
        const which = id ?? programRef.current;
        programRef.current = which;
        setProgram(which);
        finished.current = false;
        startedHere.current = true;
        setInterrupted(false);
        setJob({ state: 'downloading', bytes_done: 0, bytes_total: null, error: null });
        try {
            setJob(await api.startAgentDownload(which));
        } catch (err) {
            const refusal = err instanceof api.ApiError && err.reason ? REFUSALS[err.reason] : undefined;
            setJob(refusal
                ? { state: 'failed', bytes_done: 0, bytes_total: null, error: null, refusal }
                : { state: 'failed', bytes_done: 0, bytes_total: null, error: messageOf(err) });
        }
    }, []);

    /** A download already running, e.g. one setup started, is followed rather than restarted. */
    const follow = useCallback((running: AgentDownload, id: DownloadableAgent = 'gaiacpp') => {
        if (running.state !== 'downloading') return;
        programRef.current = id;
        setProgram(id);
        finished.current = false;
        startedHere.current = false;
        setInterrupted(false);
        setJob(running);
    }, []);

    const state = job?.state;
    useEffect(() => {
        if (state !== 'downloading') return;
        let live = true;
        const timer = setTimeout(() => {
            api.getAgentDownload(programRef.current)
                .then((next) => {
                    if (!live) return;
                    if (next.state === 'idle') {
                        setInterrupted(true);
                        setJob((j) => ({ ...(j ?? next), state: 'failed', error: null }));
                    } else setJob(next);
                })
                .catch((err: unknown) => { if (live) setJob((j) => ({ ...(j ?? { bytes_done: 0, bytes_total: null }), state: 'failed', error: messageOf(err) })); });
        }, POLL_MS);
        return () => { live = false; clearTimeout(timer); };
    }, [job, state]);

    useEffect(() => {
        if (state !== 'done' || finished.current) return;
        finished.current = true;
        doneRef.current(startedHere.current, programRef.current);
    }, [state]);

    return { job, start, follow, interrupted, program };
}

function stateWord(job: AgentDownload, t: Translate): string {
    if (job.state === 'done') return t('setup.state.ready');
    if (job.state === 'failed') return t('setup.state.failed');
    return t('setup.state.downloading');
}

interface RowProps {
    job: AgentDownloadView;
    name: string;
    onRetry: () => void;
    /** What happens meanwhile, said under the failure. */
    failedNote?: string;
    /** The server restarted and dropped the download. */
    interrupted?: boolean;
}

/** One download row in the model rows' style: name, state, a bar with bytes done of total. */
export function AgentDownloadRow({ job, name, onRetry, failedNote, interrupted = false }: RowProps) {
    const t = useT();
    const errId = useId();
    const total = job.bytes_total ?? 0;
    const pct = job.state === 'done' ? 100 : total > 0 ? Math.min(100, (job.bytes_done / total) * 100) : 0;
    const state = stateWord(job, t);
    // Nothing yet and no total known: no figure, rather than "0.0 GB".
    const done = job.bytes_done > 0 ? formatBytes(job.bytes_done) : '0 MB';
    const sizes = total > 0 ? `${done} / ${formatBytes(total)}` : job.bytes_done > 0 ? done : '';
    return (
        <ul className="dl-list agent-download">
            <li className={`dl-row is-${job.state === 'done' ? 'ready' : job.state}${job.state === 'downloading' ? ' is-live' : ''}`}>
                <div className="dl-row-head">
                    <span className="dl-icon" aria-hidden="true">
                        {job.state === 'done' ? <Check size={14} /> : job.state === 'failed' ? <AlertCircle size={14} /> : <span className="dl-dot" />}
                    </span>
                    <span className="dl-name"><bdi dir="ltr">{name}</bdi></span>
                    <span className="dl-state">{state}</span>
                    {job.state === 'downloading' && <bdi className="dl-pct">{Math.floor(pct)}%</bdi>}
                </div>
                <div
                    className="dl-track"
                    role="progressbar"
                    aria-label={t('setup.progress.rowLabel', { name, state })}
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={Math.floor(pct)}
                    aria-valuetext={total > 0 ? t('setup.progress.of', { done: formatBytes(job.bytes_done), total: formatBytes(total) }) : state}
                >
                    <span className="dl-fill" style={{ inlineSize: `${pct}%` }} />
                </div>
                {job.state === 'downloading' && sizes && <p className="dl-detail"><bdi>{ltrIn(t.locale, sizes)}</bdi></p>}
                {job.state === 'failed' && (
                    <div className="dl-fail" role="alert">
                        <p className="dl-error" id={errId}>{t('setup.agent.downloadFailed', { name })}</p>
                        {interrupted && <p className="dl-detail">{t('setup.agent.downloadInterrupted')}</p>}
                        {job.refusal && <p className="dl-detail">{t(job.refusal, { name })}</p>}
                        {failedNote && <p className="dl-detail">{failedNote}</p>}
                        {job.error && (
                            <details className="dl-details">
                                <summary>{t('setup.progress.details')}</summary>
                                <pre dir="ltr">{job.error}</pre>
                            </details>
                        )}
                        <div className="setup-row">
                            <button type="button" className="btn-primary" onClick={onRetry} aria-describedby={errId}>
                                <RotateCw size={13} aria-hidden="true" /> {t('setup.progress.retry')}
                            </button>
                        </div>
                    </div>
                )}
            </li>
        </ul>
    );
}
