// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useId, useState } from 'react';
import { Download } from 'lucide-react';
import { useT } from '../../i18n/useT';
import { ref, type MessageKey } from '../../i18n/registry';
import * as api from '../../services/api';
import type { AgentProgram } from '../../types';
import { AgentDownloadRow, useAgentDownload } from './AgentDownload';
import { formatBytes } from './format';
import './setup.css';

/** Why gaiacpp can't be downloaded, in the UI's words rather than the server's English. */
export const WHY: Record<NonNullable<AgentProgram['unavailable_code']>, MessageKey> = {
    no_release: 'setup.agent.why.noRelease',
    custom_build: 'setup.agent.why.customBuild',
    unreachable: 'setup.agent.why.unreachable',
    unverifiable: 'setup.agent.why.unverifiable',
};

/** Settings can install or update the single engine, without changing the user's settings. */
export function AgentChoice() {
    const t = useT();
    const titleId = useId();
    const [program, setProgram] = useState<AgentProgram>();
    const [error, setError] = useState<string>();
    const [revision, refresh] = useState(0);
    const { job, start, follow, interrupted } = useAgentDownload(() => refresh((v) => v + 1));

    useEffect(() => {
        let live = true;
        api.getAgentPrograms().then((listing) => {
            if (!live) return;
            const cpp = listing.programs.find((p) => p.id === 'gaiacpp');
            if (!cpp) throw new Error('Missing gaiacpp');
            setProgram(cpp);
            follow(listing.download);
        }).catch((err: unknown) => {
            if (live) setError(err instanceof Error ? err.message : String(err));
        });
        return () => { live = false; };
    }, [revision, follow]);

    const why = program?.unavailable_code ? ref(WHY[program.unavailable_code]) : program?.unavailable_reason;
    const outdated = program?.installed && program.update_available;
    const showJob = job && (job.state === 'downloading' || job.state === 'failed');
    return (
        <section className="agent-choice settings-card" aria-labelledby={titleId}>
            <h3 className="agent-choice-title settings-label" id={titleId}>{t('setup.agent.title')}</h3>
            {error && <p className="agent-choice-error" role="alert">{t('setup.agent.loadFailed', { error })}</p>}
            {program && (
                <>
                    <div className="agent-choice-item">
                        <span className="agent-choice-what">
                            <span className="agent-choice-label">{t('setup.agent.gaiacpp')}</span>
                            <bdi dir="ltr" className="agent-choice-name">{program.id}</bdi>
                            {program.size_bytes != null && <bdi dir="ltr" className="agent-choice-size">{formatBytes(program.size_bytes)}</bdi>}
                            {program.from_checkout && <span>{t('setup.agent.fromCheckout')}</span>}
                        </span>
                        {program.can_download && (!program.installed || outdated) && !showJob && (
                            <button type="button" className="btn-secondary agent-choice-download" onClick={() => void start()}
                                aria-label={t(outdated ? 'setup.agent.updateNamed' : 'setup.agent.downloadNamed', { name: 'gaiacpp' })}>
                                <Download size={13} aria-hidden="true" /> {t(outdated ? 'setup.agent.update' : 'setup.agent.download')}
                            </button>
                        )}
                    </div>
                    {!program.installed && !program.can_download && (
                        <p className="agent-choice-why">{why ? t('setup.agent.cantDownload', { reason: why }) : t('setup.agent.notInstalled')}</p>
                    )}
                    {outdated && program.can_download && (
                        <p className="agent-choice-why">{program.version && program.release_version
                            ? t('setup.agent.outdated', { name: 'gaiacpp', found: program.version, expected: program.release_version })
                            : t('setup.agent.outdatedNoVersion', { name: 'gaiacpp' })}</p>
                    )}
                    {showJob && <AgentDownloadRow job={job} name="gaiacpp" onRetry={() => void start()} interrupted={interrupted} />}
                </>
            )}
        </section>
    );
}
