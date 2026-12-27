// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useT, type Translate } from '../../i18n/useT';
import type { SetupCatalogEntry, SetupComponent, SetupPlan, SetupRunStatus } from '../../types';
import { StatusRing } from '../StatusRing';
import { formatSize } from './format';
import { CopyPre } from './CopyPre';

type RunState = 'active' | 'done' | 'failed' | undefined;

function stateText(c: SetupComponent, state: RunState, t: Translate, modelFailed = false): string {
    if (state === 'active') return t('setup.contents.working');
    if (state === 'done') return t('setup.contents.ready');
    if (state === 'failed') return t('setup.contents.failed');
    if (c.installed) return t('setup.contents.alreadyHere');
    // It starts after the models: say so, or a failed model leaves it waiting for no stated reason.
    return modelFailed ? t('setup.contents.waitingOnModels') : t('setup.contents.waiting');
}

function sizeText(gb: number | null): string {
    return gb == null ? '' : formatSize(gb);
}

function Icon({ state }: { state: RunState }) {
    return <StatusRing status={state === 'done' ? 'ready' : state === 'active' ? 'working' : state === 'failed' ? 'failed' : 'idle'} size={18} />;
}

interface Props {
    plan: SetupPlan;
    /** The run under way; without one this is the list before anything starts. */
    run?: SetupRunStatus | null;
    /** The models that will download, listed before anything starts. */
    models?: SetupCatalogEntry[];
    /** Runs setup again; a failed row offers it once the run has stopped. */
    onRetry?: () => void;
    retryDisabled?: boolean;
}

/** Show a known recovery before Details, both at first launch and on a failed row. */
export function SetupFailureText({ kind, fallback }: { kind?: string; fallback: string }) {
    const t = useT();
    const ostree = kind === 'fedora_openssl3_ostree';
    if (!ostree && kind !== 'fedora_openssl3') return <p>{fallback}</p>;
    return (
        <>
            <p>{t(ostree ? 'setup.server.fedoraOpenSSLOstree' : 'setup.server.fedoraOpenSSL')}</p>
            <CopyPre text={ostree ? 'sudo rpm-ostree install openssl3-libs' : 'sudo dnf install openssl3-libs'} />
        </>
    );
}

/** Why a piece failed, in a plain sentence, the run's own words behind Details. */
function FailedReason({ id, run, onRetry, disabled }: {
    id: SetupComponent['id'];
    run: SetupRunStatus;
    onRetry?: () => void;
    disabled?: boolean;
}) {
    const t = useT();
    const name = t(`setup.component.${id}`);
    const kind = run.component_kinds?.[id];
    return (
        <div className="setup-content-failure" role="alert">
            <SetupFailureText
                kind={id === 'server' ? kind : undefined}
                fallback={t(kind === 'transient' ? 'setup.contents.failedNetwork' : 'setup.contents.failedOther', { name })}
            />
            {run.error && (
                <details className="dl-details">
                    <summary>{t('setup.progress.details')}</summary>
                    <CopyPre text={run.error} />
                </details>
            )}
            {onRetry && (
                <button type="button" className="btn-primary" onClick={onRetry} disabled={disabled} aria-label={t('setup.contents.retryNamed', { name })}>
                    {t('setup.progress.retry')}
                </button>
            )}
        </div>
    );
}

/** Everything that comes to this PC: what, how big, and from where. Nothing hidden. */
export function DownloadContents({ plan, run, models = [], onRetry, retryDisabled }: Props) {
    const t = useT();
    return (
        <ul className="setup-contents">
            {(plan.components ?? []).map((c) => {
                const reported = run?.components?.[c.id] as RunState;
                // A run that ended mid-step left that step unfinished, not still working.
                const ended = run != null && run.state !== 'running' && run.state !== 'verifying';
                const state = reported === 'active' && ended ? undefined : reported;
                return (
                    <li key={c.id} className={`setup-content is-${state ?? (c.installed ? 'done' : 'waiting')}`}>
                        <span className="setup-content-icon"><Icon state={state ?? (c.installed ? 'done' : undefined)} /></span>
                        <span className="setup-content-main">
                            <span className="setup-content-name">{t(`setup.component.${c.id}`)}</span>
                            {c.bundled
                                ? <span className="setup-content-from">{t('setup.contents.bundled')}</span>
                                : <span className="setup-content-from">{t('setup.contents.from')} <bdi dir="ltr">{c.source}</bdi></span>}
                        </span>
                        <span className="setup-content-side">
                            <bdi dir="ltr">{sizeText(c.size_gb)}</bdi>
                            <span>{stateText(c, state, t, (run?.models ?? []).some((m) => m.state === 'failed'))}</span>
                        </span>
                        {state === 'failed' && ended && !run.problem && <FailedReason id={c.id} run={run} onRetry={onRetry} disabled={retryDisabled} />}
                    </li>
                );
            })}
            {models.map((e) => (
                <li key={e.id} className="setup-content is-waiting">
                    <span className="setup-content-icon"><Icon state={undefined} /></span>
                    <span className="setup-content-main">
                        <span className="setup-content-name"><bdi>{e.name}</bdi></span>
                        <span className="setup-content-note">{e.roles.map((role) => t(`setup.purpose.${role}`)).join(' · ')}</span>
                        {e.source && <span className="setup-content-from">{t('setup.contents.from')} <bdi dir="ltr">{e.source}</bdi></span>}
                    </span>
                    <span className="setup-content-side">
                        <bdi dir="ltr">{sizeText(e.size_gb)}</bdi>
                    </span>
                </li>
            ))}
        </ul>
    );
}
