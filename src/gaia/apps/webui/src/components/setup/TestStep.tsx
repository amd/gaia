// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from 'react';
import { Loader2, Minus } from 'lucide-react';
import { useT, type Translate } from '../../i18n/useT';
import { ref, type MessageKey, type Param, type Params } from '../../i18n/registry';
import { StatusRing } from '../StatusRing';
import * as api from '../../services/api';
import { requestErrorParam } from '../../utils/requestErrors';
import { displayModelName } from '../../stores/modelStore';
import type { SetupCatalogEntry, SetupRunStatus, SetupTest } from '../../types';
import { AgentRecovery } from '../AgentRecovery';
import { ConfirmSheet } from './ConfirmSheet';
import { formatSize } from './format';
import { SetupFooter } from './SetupFooter';
import { CopyPre } from './CopyPre';

/** A failed test's plain reason, by what went wrong; anything else gets the general one. */
const WHY: Record<string, Parameters<Translate>[0]> = {
    memory: 'setup.test.why.memory',
    memory_in_use: 'setup.test.why.memoryInUse',
    broken: 'setup.test.why.broken',
    stuck: 'setup.test.why.stuck',
    missing: 'setup.test.why.missing',
    agent: 'setup.test.why.agent',
    answer: 'setup.test.why.answer',
    window: 'setup.test.why.window',
    refused: 'setup.test.why.refused',
};

/** Narrower than the kind: the server, not the file, failed, so the remedy is memory. */
const CAUSE: Record<string, Parameters<Translate>[0]> = {
    graphics_memory: 'setup.test.why.graphicsMemory',
    server_crashed: 'setup.test.why.serverCrashed',
};

const NATIVE = 'gaiacpp';

/** The real chat ran on gaiacpp and that agent, not the model, failed it. */
const onNative = (r: SetupTest) => r.job === 'agent' && r.agent === NATIVE;

function jobLabel(job: SetupTest['job'], t: Translate): string {
    return t(`setup.test.job.${job}`);
}

function Icon({ state }: { state: SetupTest['state'] | 'waiting' }) {
    if (state === 'skipped') return <Minus size={18} aria-hidden="true" />;
    return <StatusRing status={state === 'passed' ? 'ready' : state === 'running' ? 'working' : state === 'failed' ? 'failed' : 'idle'} size={18} />;
}

function resultText(row: SetupTest, t: Translate): string {
    if (row.state === 'running') return t('setup.test.running');
    if (row.state === 'failed') return t('setup.test.failed');
    if (row.state === 'skipped') return t('setup.test.skipped');
    return row.seconds != null ? t('setup.test.passedIn', { seconds: String(Math.round(row.seconds)) }) : t('setup.test.passed');
}

/** Failed tests of the parts setup needs; an optional extra's failure holds nothing up. */
function requiredFailures(run: SetupRunStatus, catalog: SetupCatalogEntry[]): SetupTest[] {
    return (run.tests ?? []).filter((r) => r.state === 'failed'
        && !catalog.find((e) => e.id === r.subject)?.roles.some((role) => ['speech', 'voice', 'image_creation'].includes(role)));
}

/** The Test screen's title and the line under it: what is happening, or what went wrong. */
export function testHeading(run: SetupRunStatus, catalog: SetupCatalogEntry[]): { title: MessageKey; params?: Params; lede: MessageKey } {
    const lede = 'setup.download.ledeKept';
    if (run.state === 'cancelled') return { title: 'setup.test.titleStopped', lede };
    if (run.state !== 'failed') return { title: 'setup.test.title', lede: 'setup.test.lede' };
    const required = requiredFailures(run, catalog);
    if (required.some(onNative)) return { title: 'setup.test.titleNative', lede };
    if (required.some((r) => r.kind === 'memory' || r.kind === 'memory_in_use') && !required.some((r) => r.cause)) return { title: 'setup.test.titleMemory', lede };
    if (run.components?.agent === 'failed') return { title: 'setup.test.titleNoAgent', lede };
    return { title: 'setup.test.titleFailed', lede };
}

interface Props {
    run: SetupRunStatus;
    /** The jobs this setup should end up testing, so the bar has a true total. */
    expected: SetupTest['job'][];
    names: Record<string, string>;
    catalog: SetupCatalogEntry[];
    onRetry: () => void;
    /** Absent on a cloud setup: the local model picker would switch it to local. */
    onChooseAnother?: () => void;
    /** Stops the tests while they run. */
    onCancel?: () => void;
    /** Absent on the user's own server, where GAIA deletes nothing. */
    onDownloadAgain?: (id: string) => void;
    /** Saves the user's server's admin key, then tests again. */
    onAdminKey?: (key: string) => Promise<void>;
    busy: boolean;
}

/** "Test": each job runs for real, and setup is ready only when they pass. */
export function TestStep({ run, expected, names, catalog, onRetry, onChooseAnother, onCancel, onDownloadAgain, onAdminKey, busy }: Props) {
    const t = useT();
    const [adminKey, setAdminKey] = useState('');
    const rows = run.tests ?? [];
    const seen = new Set(rows.map((r) => r.job));
    const waiting = expected.filter((job) => !seen.has(job));
    const finished = rows.filter((r) => r.state !== 'running').length;
    const total = Math.max(rows.length + waiting.length, 1);
    const percent = Math.round((finished / total) * 100);
    const required = requiredFailures(run, catalog);
    const refused = required.some((r) => r.kind === 'refused');
    const stopped = run.state === 'failed' || run.state === 'cancelled';
    const broken = onDownloadAgain
        ? [...new Set(required.filter((r) => r.kind === 'broken' && r.subject).map((r) => r.subject as string))]
        : [];
    const [again, setAgain] = useState<string | null>(null);
    const againSize = catalog.find((e) => e.id === again)?.full_size_gb;
    // The assistant never installed (no download server, or no internet): its test can't run.
    const agentNotInstalled = stopped && run.components?.agent === 'failed';
    // No gaiacpp to download for this GAIA (a release without one, or a build of your own): the way on is the Python agent.
    const agentKind = run.component_kinds?.agent;
    const customBuild = agentNotInstalled && agentKind === 'custom_build';
    const noRelease = (agentNotInstalled && agentKind === 'no_release') || customBuild;
    // Only a model's own failure is helped by choosing another model; a missing assistant isn't one.
    const modelAtFault = required.some((r) => r.subject && r.kind !== 'missing' && !onNative(r));
    // The model passed its own tests and the chat failed on gaiacpp: the way on is the other agent.
    const nativeFailed = stopped && run.state === 'failed' && required.some(onNative);
    // gaiacpp is missing or damaged: the new-chat screen's two fixes, download it or use the Python agent.
    const recovery = nativeFailed ? required.find((r) => onNative(r) && r.agent_problem)?.agent_problem ?? null : null;
    const [switching, setSwitching] = useState(false);
    const [recoveryBusy, setRecoveryBusy] = useState(false);
    const [switchError, setSwitchError] = useState<Param | null>(null);
    const finishOnPython = async () => {
        setSwitching(true);
        setSwitchError(null);
        try {
            // Checked before saving: a Python agent that can't start must not replace the gaiacpp choice.
            const listing = await api.getAgentPrograms();
            if (listing.programs.find((p) => p.id === 'gaiapy')?.installed !== true) {
                setSwitchError(ref('newChat.agent.pythonMissing', { name: NATIVE }));
                return;
            }
            await api.updateSettings({ flagship_agent: 'gaiapy' });
            // The whole test runs again, now on the Python agent; setup is ready only if it passes.
            onRetry();
        } catch (err) {
            setSwitchError(requestErrorParam(err));
        } finally {
            setSwitching(false);
        }
    };
    // Between two tests the run is still at work: the next one is starting, not waiting.
    const startingJob = run.state === 'verifying' && !rows.some((r) => r.state === 'running') ? waiting[0] : undefined;
    return (
        <>
            <section className="setup-card is-plain" aria-label={t('setup.test.title')}>
                <div className="setup-bar-head">
                    <span>{t('setup.test.count', { done: String(finished), total: String(total) })}</span>
                    <bdi dir="ltr">{percent}%</bdi>
                </div>
                <progress className="setup-progress" max={100} value={percent} aria-label={t('setup.test.title')} />
                <ul className="setup-rows">
                    {rows.map((r) => (
                        <li key={`${r.job}:${r.subject ?? ''}`} className={`setup-result is-${r.state}`}>
                            <Icon state={r.state} />
                            <span className="setup-result-label">
                                {jobLabel(r.job, t)}
                                {r.subject && <bdi className="setup-result-model"> {names[r.subject] ?? displayModelName(r.subject)}</bdi>}
                            </span>
                            <span className="setup-result-value">{resultText(r, t)}</span>
                            {r.error && (
                                <div className="setup-result-error">
                                    {/* A plain reason first; the engine's own words, paths and codes, behind Details. */}
                                    <p>{onNative(r)
                                        ? t('setup.test.why.agentNative', { name: NATIVE })
                                        : t(r.kind === 'broken' && !onDownloadAgain ? 'setup.test.why.brokenYours' : CAUSE[r.cause ?? ''] ?? WHY[r.kind ?? ''] ?? 'setup.test.why.other')}</p>
                                    {/* The agent's own words, in view: they say what to fix. */}
                                    {onNative(r) && r.agent_error && !r.agent_problem && (
                                        <p className="setup-result-error-said">{t('setup.test.agentSaid', { name: NATIVE })} <bdi dir="ltr">{r.agent_error}</bdi></p>
                                    )}
                                    <details className="dl-details">
                                        <summary>{t('setup.progress.details')}</summary>
                                        <CopyPre text={r.error} />
                                    </details>
                                </div>
                            )}
                        </li>
                    ))}
                    {waiting.map((job) => (job === 'agent' && agentNotInstalled ? (
                        <li key={job} className="setup-result is-failed">
                            <Icon state="failed" />
                            <span className="setup-result-label">{jobLabel(job, t)}</span>
                            <span className="setup-result-value">{t('setup.test.failed')}</span>
                            <div className="setup-result-error"><p>{t(customBuild ? 'setup.test.why.customBuild' : noRelease ? 'setup.test.why.noRelease' : 'setup.test.why.hub')}</p></div>
                        </li>
                    ) : job === startingJob ? (
                        <li key={job} className="setup-result is-running">
                            <Icon state="running" />
                            <span className="setup-result-label">{jobLabel(job, t)}</span>
                            <span className="setup-result-value">{t('setup.test.starting')}</span>
                        </li>
                    ) : (
                        <li key={job} className="setup-result is-waiting">
                            <Icon state="waiting" />
                            <span className="setup-result-label">{jobLabel(job, t)}</span>
                            <span className="setup-result-value">{t('setup.test.waiting')}</span>
                        </li>
                    )))}
                </ul>
            </section>
            {run.state === 'verifying' && onCancel && (
                <SetupFooter>
                    <button type="button" className="btn-secondary" onClick={onCancel} disabled={busy}>{t('setup.progress.cancel')}</button>
                </SetupFooter>
            )}
            {stopped && (
                <div className="setup-failure" role="alert">
                    {recovery ? <AgentRecovery problem={recovery} onRetry={onRetry} onBusy={setRecoveryBusy} nested /> : (
                        <p>{run.state === 'cancelled' ? t('setup.test.cancelled')
                            : nativeFailed ? t('setup.test.failedNative', { name: NATIVE })
                                : required.some((r) => r.kind === 'memory_in_use') ? t('setup.test.failedMemoryInUse')
                                    : required.some((r) => r.cause && CAUSE[r.cause]) ? t('setup.test.failedGraphicsMemory')
                                    : required.some((r) => r.kind === 'memory') ? t('setup.test.failedMemory') : t('setup.test.failedHelp')}</p>
                    )}
                    {refused && onAdminKey && (
                        <form className="model-input-row" onSubmit={(e) => { e.preventDefault(); if (adminKey.trim()) void onAdminKey(adminKey.trim()); }}>
                            <input
                                type="password"
                                className="model-input"
                                autoComplete="off"
                                spellCheck={false}
                                dir="ltr"
                                value={adminKey}
                                onChange={(e) => setAdminKey(e.target.value)}
                                placeholder={t.bare('setup.fail.adminKey')}
                                aria-label={t.bare('setup.fail.adminKey')}
                                disabled={busy}
                            />
                            <button type="submit" className="btn-primary" disabled={busy || !adminKey.trim()}>{t('setup.test.useAdminKey')}</button>
                        </form>
                    )}
                    {nativeFailed && <p className="setup-failure-hint">{t('setup.agent.hint')}</p>}
                    {switchError && <p className="setup-result-error">{t('newChat.agent.switchFailed', { error: switchError })}</p>}
                    {/* The way on sits in the bar like every step's; a damaged file's fix is downloading it again. */}
                    <SetupFooter>
                        {modelAtFault && onChooseAnother && (
                            <button type="button" className="btn-secondary" onClick={onChooseAnother} disabled={busy}>{t('setup.test.chooseAnother')}</button>
                        )}
                        <button type="button" className={broken.length || nativeFailed || noRelease ? 'btn-secondary' : 'btn-primary'} onClick={onRetry} disabled={busy || switching || (recovery !== null && recoveryBusy)}>{t('setup.test.tryAgain')}</button>
                        {((nativeFailed && !recovery) || noRelease) && (
                            <button type="button" className="btn-primary setup-wrap-btn" onClick={() => void finishOnPython()} disabled={busy || switching}>
                                {switching && <Loader2 size={13} className="spin" aria-hidden="true" />} {t('setup.test.finishOnPython')}
                            </button>
                        )}
                        {broken.map((id) => (
                            <button key={id} type="button" className="btn-primary setup-wrap-btn" onClick={() => setAgain(id)} disabled={busy}>
                                {/* One damaged model is named on its row above; several need their names here. */}
                                {broken.length === 1 ? t('setup.test.downloadItAgain') : t('setup.test.downloadAgain', { name: names[id] ?? id })}
                            </button>
                        ))}
                    </SetupFooter>
                </div>
            )}
            {again && (
                <ConfirmSheet
                    title={t('setup.redownload.title', { name: names[again] ?? again })}
                    confirmLabel={t('setup.redownload.confirm')}
                    cancelLabel={t('setup.redownload.keep')}
                    onConfirm={() => { const id = again; setAgain(null); onDownloadAgain?.(id); }}
                    onCancel={() => setAgain(null)}
                >
                    <p>{t('setup.redownload.body', { name: names[again] ?? again, size: againSize != null ? formatSize(againSize) : '' })}</p>
                </ConfirmSheet>
            )}
        </>
    );
}
