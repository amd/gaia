// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from 'react';
import { ChevronRight, Download, Loader2 } from 'lucide-react';
import * as api from '../services/api';
import { useT } from '../i18n/useT';
import { ref, type Param } from '../i18n/registry';
import { requestErrorParam } from '../utils/requestErrors';
import { log } from '../utils/logger';
import { agentName, AgentDownloadRow, useAgentDownload } from './setup/AgentDownload';
import { WHY } from './setup/AgentChoice';
import type { AgentProblem, AgentProgram } from '../types';

const ID = 'gaiacpp';
const NAME = agentName(ID);

interface Props {
    problem: AgentProblem;
    /** Ask for the agent again, after a download or a manual repair. */
    onRetry: () => void;
    /** A message was sent while the agent can't start; it stayed in the box. */
    kept?: boolean;
    /** Told when a download or retry starts and ends, so the host can hold its own buttons. */
    onBusy?: (busy: boolean) => void;
    /** Shown inside a box that is already an alert: no second announcement. */
    nested?: boolean;
}

/**
 * If gaiacpp can't start, explain why and offer to download it again.
 */
export function AgentRecovery({ problem, onRetry, kept = false, onBusy, nested = false }: Props) {
    const t = useT();
    const [open, setOpen] = useState(false);
    // Undefined while checking, null when an older server omits gaiacpp.
    const [program, setProgram] = useState<AgentProgram | null>();
    const [revision, refresh] = useState(0);
    const [checkError, setCheckError] = useState<Param | null>(null);
    const [retrying, setRetrying] = useState(false);

    const { job, start, follow, interrupted } = useAgentDownload(() => {
        setRetrying(true);
        onRetry();
    });

    useEffect(() => {
        let live = true;
        api.getAgentPrograms()
            .then((listing) => {
                if (!live) return;
                setProgram(listing.programs.find((p) => p.id === ID) ?? null);
                follow(listing.download);
            })
            .catch((err: unknown) => {
                log.api.warn('Could not read whether gaiacpp can be downloaded', err);
                if (live) setCheckError(requestErrorParam(err));
            });
        return () => { live = false; };
    }, [follow, revision]);

    // A fresh answer that still names a problem ends the wait, so the buttons work again.
    useEffect(() => setRetrying(false), [problem]);

    const downloading = job?.state === 'downloading';
    const busy = downloading || retrying;
    const busyRef = useRef(onBusy);
    busyRef.current = onBusy;
    useEffect(() => busyRef.current?.(busy), [busy]);
    const canDownload = program?.can_download === true;
    const idle = !job || job.state === 'idle';
    // Setup already has Test again. In chat the recovery card replaces the
    // original retry, even when the download service itself is unreachable.
    const checked = program !== undefined || checkError !== null;
    const canRetry = !nested && (job?.state === 'done' || (idle && checked && !canDownload));
    const retry = () => {
        if (idle) {
            setCheckError(null);
            setProgram(undefined);
            refresh((v) => v + 1);
        }
        onRetry();
    };
    const reason: Param | null = !program || program.can_download
        ? null
        : program.unavailable_code ? ref(WHY[program.unavailable_code]) : program.unavailable_reason;

    return (
        <div className="new-chat-setup-failed agent-recovery" role={nested ? undefined : 'alert'}>
            <p className="new-chat-setup-failed-title">
                {t(problem.code === 'gaiacpp_invalid' ? 'newChat.agent.invalid' : 'newChat.agent.missing', { name: NAME })}
            </p>
            {kept && <p>{t('newChat.agent.kept')}</p>}
            {reason && <p className="new-chat-setup-failed-error">{t('newChat.agent.cantDownload', { name: NAME, reason })}</p>}
            {checkError && <p className="new-chat-setup-failed-error">{t('newChat.agent.checkFailed', { name: NAME, error: checkError })}</p>}
            {job && job.state !== 'idle' && (
                <AgentDownloadRow job={job} name={ID} onRetry={() => void start()} interrupted={interrupted} />
            )}
            {retrying && !downloading && (
                <p className="agent-recovery-status" role="status">
                    <Loader2 size={13} className="spin" aria-hidden="true" /> {t('newChat.agent.starting')}
                </p>
            )}
            <div className="agent-recovery-actions">
                {canDownload && idle && (
                    <button type="button" className={nested ? 'btn-primary' : 'btn-secondary'} onClick={() => void start()} disabled={busy}>
                        <Download size={13} aria-hidden="true" /> {t('newChat.agent.downloadAgain', { name: NAME })}
                    </button>
                )}
                {canRetry && (
                    <button type="button" className="btn-secondary" onClick={retry} disabled={busy}>
                        {t('newChat.tryAgain')}
                    </button>
                )}
            </div>
            <button type="button" className="new-chat-details" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
                <ChevronRight size={12} className={open ? 'is-open' : ''} aria-hidden="true" /> {t('newChat.details')}
            </button>
            {open && <pre className="new-chat-details-text" dir="ltr">{problem.detail}</pre>}
        </div>
    );
}
