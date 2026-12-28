// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { CheckCircle2, CircleAlert, CircleDashed, LoaderCircle, ShieldCheck } from 'lucide-react';
import { useT } from '../../i18n/useT';
import type { MessageKey } from '../../i18n/registry';
import { developer, type Check, type Fix, type Patch, type Readiness, type Scene, type Submission, type Suite, type Workspace } from '../../services/developer';
import './DeveloperWorkspace.css';

type Panel = 'findings' | 'tests' | 'fixes';
type Act = (fn: () => Promise<unknown>, failure?: MessageKey) => void;

const STATES: Record<string, MessageKey> = {
    running: 'settings.repair.running',
    edited: 'settings.repair.edited',
    verifying: 'settings.repair.checking',
    checking: 'settings.repair.checking',
    failed_checks: 'settings.repair.failedChecks',
    verified: 'settings.repair.verified',
    publishing: 'settings.repair.publishing',
    published: 'settings.repair.published',
    failed: 'settings.repair.failed',
    error: 'settings.repair.failed',
    passed: 'settings.repair.passed',
    building: 'settings.repair.building',
    compiling: 'settings.repair.compiling',
    starting: 'settings.repair.starting',
    stopping: 'settings.repair.stopping',
    ready: 'settings.repair.ready',
};

function State({ value }: { value: string }) {
    const t = useT();
    const good = ['verified', 'published', 'passed', 'ready'].includes(value);
    const error = ['failed', 'failed_checks', 'error'].includes(value);
    const waiting = ['building', 'compiling', 'starting', 'stopping', 'checking', 'running'].includes(value);
    const Icon = good ? CheckCircle2 : error ? CircleAlert : waiting ? LoaderCircle : CircleDashed;
    return <span className={'repair-state' + (good ? ' is-ok' : error ? ' is-error' : '')}>
        <Icon size={14} aria-hidden="true" className={waiting ? 'is-running' : ''} />
        {t(STATES[value] ?? 'settings.repair.failed')}
    </span>;
}

type AccountCheck = Pick<Readiness, 'github_signed_in' | 'writable_fork'>;

function Requirements({ info, account, check, busy }: {
    info: Readiness; account?: AccountCheck; check: () => void; busy: boolean;
}) {
    const t = useT();
    const github = info.gh ? account?.writable_fork ?? info.writable_fork : false;
    const missing = new Set(info.missing);
    if (account?.github_signed_in === false) missing.add('auth');
    else if (account?.writable_fork === false) missing.add('fork');
    return <>
        <div className="repair-row">
            <div className="repair-tools">
                {([['Git', info.git], ['gaiacpp', info.gaiacpp], ['Fireworks', info.fireworks_configured], ['GitHub', github]] as const).map(([name, ready]) => {
                    const Icon = ready ? CheckCircle2 : ready === null ? CircleDashed : CircleAlert;
                    const meaning = ready ? 'settings.repair.ready' : ready === null ? 'settings.repair.unchecked' : 'settings.repair.required';
                    return <span key={name} className={'repair-state' + (ready ? ' is-ok' : ready === false ? ' is-error' : '')}>
                        <Icon size={13} aria-label={t(meaning)} role="img" /><bdi>{name}</bdi>
                    </span>;
                })}
            </div>
            <button className="link-btn" type="button" disabled={busy} onClick={check}>{t('settings.repair.doctor')}</button>
        </div>
        {missing.size > 0 && <ul className="repair-actions">
            {[...missing].map(key => <li key={key}>{t(`settings.repair.need.${key}`)}</li>)}
        </ul>}
    </>;
}

function Capture({ kind, id, scene }: { kind: 'tests' | 'repairs'; id: string; scene: Scene }) {
    const t = useT();
    const [image, setImage] = useState('');
    const [failed, setFailed] = useState(false);
    useEffect(() => {
        const abort = new AbortController();
        let objectUrl = '';
        setImage('');
        setFailed(false);
        void developer.screenshot(kind, id, scene.scene, abort.signal).then(url => {
            if (abort.signal.aborted) URL.revokeObjectURL(url);
            else { objectUrl = url; setImage(url); }
        }).catch(() => { if (!abort.signal.aborted) setFailed(true); });
        return () => {
            abort.abort();
            if (objectUrl) URL.revokeObjectURL(objectUrl);
        };
    }, [kind, id, scene.scene]);
    return <figure className="repair-capture">
        {image && <img src={image} alt={scene.scene} />}
        {failed && <span role="alert">{t('settings.repair.imageError')}</span>}
        <figcaption>
            <bdi>{scene.width} × {scene.height}</bdi>
            {' · '}{t('settings.repair.measurements', { count: scene.checked, clipped: scene.clipped, overflow: scene.overflow })}
            {scene.issues.length > 0 && <bdi> · {scene.issues.join(', ')}</bdi>}
        </figcaption>
    </figure>;
}

function CheckResult({ item }: { item: Check }) {
    const t = useT();
    // For a regression check, the host counts assertions that *failed*
    // on the original source. They are not additional passing tests.
    const baseline = ['regression', 'ui_regression', 'native_regression'].includes(item.suite);
    const suite = item.suite === 'mail_privacy' ? t('settings.repair.mailPrivacy') : item.suite;
    return <li>
        <bdi>{baseline ? t('settings.repair.original') : suite}</bdi>
        {baseline
            ? item.status === 'passed' && <span>{t('settings.repair.reproduced', { count: item.passed })}</span>
            : <span>{t('settings.repair.totals', { passed: item.passed, failed: item.failed })}</span>}
        {item.status !== 'passed' && <bdi className="settings-error">
            {item.status === 'changed_test' ? t('settings.repair.changedTest')
                : item.status === 'wrong_scope' ? t('settings.repair.wrongScope')
                : item.status === 'no_tests' ? t('settings.repair.missingTest')
                : item.status === 'not_reproduced' ? t('settings.repair.notReproduced')
                : item.status === 'assertion' ? t('settings.repair.assertion') : item.status}
        </bdi>}
    </li>;
}

function Evidence({ checks, scenes, kind, id }: {
    checks?: Check[]; scenes?: Scene[]; kind: 'tests' | 'repairs'; id: string;
}) {
    const t = useT();
    const [index, setIndex] = useState(0);
    const scene = scenes?.[index] ?? scenes?.[0];
    return <>
        {!!checks?.length && <ul className="repair-checks">
            {checks.map(item => <CheckResult item={item} key={item.suite} />)}
        </ul>}
        {scene && scenes && <div className="repair-scenes">
            <label>
                {t('settings.repair.screens')}
                <select value={scenes[index] ? index : 0} onChange={event => setIndex(Number(event.currentTarget.value))}>
                    {scenes.map((scene, i) => <option key={scene.scene} value={i}>{scene.scene}</option>)}
                </select>
            </label>
            <Capture key={scene.image_id ?? scene.scene} kind={kind} id={id} scene={scene} />
        </div>}
    </>;
}

function Diff({ patch }: { patch: Patch | Submission }) {
    const t = useT();
    return <>
        <div className="repair-meta" dir="ltr">
            <code>{patch.base.slice(0, 10)} → {patch.revision.slice(0, 10)}</code>
            {patch.files.map(path => <code key={path}>{path}</code>)}
        </div>
        <pre className="repair-diff" tabIndex={0} aria-label={t('settings.repair.diff')} dir="ltr">
            {patch.diff.split('\n').map((line, i) => <span key={i} className={line.startsWith('+') ? 'added' : line.startsWith('-') ? 'removed' : ''}>{line}{'\n'}</span>)}
        </pre>
    </>;
}

function Contribution({ submission, busy, act, close }: {
    submission: Submission; busy: boolean; act: Act; close: () => void;
}) {
    const t = useT();
    const [word, setWord] = useState('');
    return <div className="repair-form">
        <strong>{t('settings.repair.reviewTitle')}</strong>
        <p className="settings-hint">{t('settings.repair.disclosure')}</p>
        <div className="repair-meta" dir="ltr">
            <code>{submission.author + ' <' + submission.email + '>'}</code>
            <code>{submission.remote}</code>
            <code>{submission.branch} → {submission.target}</code>
            <strong>{submission.title}</strong>
            <span>{submission.body}</span>
        </div>
        <Diff patch={submission} />
        <label>{t('settings.repair.confirm')}
            <input dir="ltr" value={word} onChange={e => setWord(e.currentTarget.value)} autoComplete="off" spellCheck={false} />
        </label>
        <div className="repair-buttons">
            <button type="button" className="btn-secondary" disabled={busy} onClick={close}>{t('settings.repair.cancel')}</button>
            <button type="button" className="btn-primary" disabled={busy || word !== 'PUBLISH'} onClick={() => act(async () => {
                setWord('');
                await developer.publish(submission.fix_id, { approval: submission.approval, confirmation: 'PUBLISH' });
                close();
            }, 'settings.repair.publishError')}>{t('settings.repair.publish')}</button>
        </div>
    </div>;
}

const FAILURE_REASON = {
    no_changes: 'settings.repair.noChange',
    limit: 'settings.repair.limit',
    timeout: 'settings.repair.limit',
    source_or_privacy: 'settings.repair.blockedPatch',
} as const;

function FixReview({ fix, preview, act, busy, canRepair }: {
    fix: Fix; preview: Workspace['preview']; act: Act; busy: boolean; canRepair: boolean;
}) {
    const t = useT();
    const [patch, setPatch] = useState<Patch | Submission>();
    const [link, setLink] = useState('');
    const id = fix.fix_id;
    const revision = fix.revision;
    const pending = fix.status === 'publishing' && fix.needs_reconciliation;
    const reviewable = revision && !pending && ['edited', 'verified', 'failed_checks', 'publishing'].includes(fix.status);
    const verified = fix.status === 'verified';
    const ready = preview?.fix_id === id && preview?.revision === revision && preview?.status === 'ready';
    useEffect(() => {
        let gone = false;
        setLink('');
        if (!ready) return;
        // Issue one short-lived local link once the preview is ready. Leave a
        // manual retry for a stopped preview or a consumed or expired link.
        void developer.open(id).then(url => { if (!gone) setLink(url); })
            .catch(() => { if (!gone) setLink(''); });
        return () => { gone = true; };
    }, [ready, id]);
    useEffect(() => {
        if (!link) return;
        const timer = window.setTimeout(() => setLink(''), 9 * 60 * 1000);
        return () => window.clearTimeout(timer);
    }, [link]);
    const open = () => act(async () => {
        const url = await developer.open(id);
        setLink(url);
    });
    return <article className="repair-entry">
        <div className="repair-row">
            <strong><bdi>{fix.finding} · {id.slice(0, 8)}</bdi></strong>
            <State value={fix.status} />
        </div>
        {fix.automatic && <span className="settings-hint">{t('settings.repair.automatic')}</span>}
        {fix.duration_s != null && <span className="settings-hint">
            {t('settings.repair.stats', { attempts: fix.attempts ?? 1, changed: fix.changed ?? 0, seconds: fix.duration_s })}
        </span>}
        <Evidence id={id} checks={fix.checks} scenes={fix.scenes} kind="repairs" />
        {fix.status === 'failed' && <p className="settings-hint">
            {t(fix.reason ? FAILURE_REASON[fix.reason] : 'settings.repair.fixError')}
        </p>}
        {fix.status === 'failed_checks' && <p className="settings-hint">
            {fix.checks?.some(item => item.suite === 'mail_privacy' && item.status === 'assertion')
                ? t('settings.repair.mailPrivacyError') : t('settings.repair.testError')}
        </p>}
        {fix.pr && /^https:\/\/github\.com\/amd\/gaia\/pull\/[1-9]\d*$/.test(fix.pr) &&
            <a href={fix.pr} target="_blank" rel="noopener noreferrer">{fix.pr}</a>}
        {pending && <>
            <p className="settings-hint">{t('settings.repair.reconcileNotice')}</p>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => act(async () => {
                setPatch(undefined);
                await developer.reconcile(id);
            }, 'settings.repair.reconcileError')}>{t('settings.repair.reconcile')}</button>
        </>}
        {reviewable && <div className="repair-buttons">
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => {
                if (patch) setPatch(undefined);
                else act(async () => setPatch(await developer.review(id)));
            }}>{t(patch ? 'settings.repair.hide' : 'settings.repair.diff')}</button>
            {(verified || fix.status === 'publishing') && <button type="button" className="btn-secondary" disabled={busy}
                onClick={() => act(async () => setPatch(await developer.submission(id)), 'settings.repair.submissionError')}>
                {t('settings.repair.submission')}
            </button>}
        </div>}
        {reviewable && patch?.revision === revision && patch && ('approval' in patch
            ? <Contribution key={patch.approval} submission={patch} busy={busy} act={act} close={() => setPatch(undefined)} />
            : <>
                <Diff patch={patch} />
                {fix.status !== 'publishing' && <>
                    <p id={`verify-notice-${id}`} className="settings-hint">{t('settings.repair.verifyNotice')}</p>
                    <div className="repair-buttons">
                        <button type="button" className="btn-secondary" aria-describedby={`verify-notice-${id}`} disabled={busy} onClick={() => act(() =>
                            developer.verify(id, { revision, allow_code: true }))}>{t('settings.repair.verify')}</button>
                    </div>
                    {fix.status === 'failed_checks' && fix.can_correct && canRepair && <>
                        <p id={`correction-notice-${id}`} className="settings-hint">{t('settings.repair.correctNotice')}</p>
                        <button type="button" className="btn-secondary" aria-describedby={`correction-notice-${id}`} disabled={busy}
                            onClick={() => act(() => developer.correct(id, { revision, allow_code: true, confirmation: 'CORRECT' }))}>
                            {t('settings.repair.correct')}
                        </button>
                    </>}
                </>}
            </>)}
        {verified && revision && !preview && <>
            <p className="settings-hint">{t('settings.repair.previewNotice')}</p>
            <button type="button" className="btn-primary" disabled={busy} onClick={() => act(() =>
                developer.preview(id, { revision, allow_code: true }))}>{t('settings.repair.startPreview')}</button>
        </>}
        {preview?.fix_id === id && <div className="repair-form">
            <div className="repair-row">
                <strong>{t('settings.repair.previewBanner')}</strong>
                <State value={preview.status} />
            </div>
            {preview.status === 'failed' && <p className="settings-error">
                {t(preview.stage === 'cleanup' ? 'settings.repair.previewCleanupError' : 'settings.repair.previewError')}
            </p>}
            <div className="repair-buttons">
                {ready && (link
                    ? <a href={link} className="btn-primary" target="_blank" rel="noopener noreferrer" onClick={() => window.setTimeout(() => setLink(''), 0)}>
                        {t('settings.repair.openPreview')}</a>
                    : <button type="button" className="btn-primary" disabled={busy} onClick={open}>{t('settings.repair.link')}</button>)}
                <button type="button" className="btn-secondary" disabled={busy || preview.status === 'stopping'}
                    onClick={() => act(() => developer.stop())}>{t('settings.repair.stop')}</button>
            </div>
        </div>}
    </article>;
}

export function DeveloperWorkspace({ native }: { native: boolean }) {
    const t = useT();
    const [panel, setPanel] = useState<Panel>('findings');
    const [workspace, setWorkspace] = useState<Workspace>();
    const [account, setAccount] = useState<AccountCheck>();
    const [busy, setBusy] = useState(false);
    const [version, setVersion] = useState(0);
    const [problem, setProblem] = useState('');
    const [selected, setSelected] = useState('');
    const [issue, setIssue] = useState<MessageKey>();
    const [suite, setSuite] = useState<Suite>('quick');
    const [repair, setRepair] = useState(false);
    const [grant, setGrant] = useState('');
    const [latestTest, setLatestTest] = useState('');
    const [chosen, setChosen] = useState('');
    const pending = useRef<AbortController | null>(null);

    const refresh = useCallback(async () => {
        // Do not abort a slow local status request on each polling tick.
        if (pending.current) return;
        const controller = new AbortController();
        pending.current = controller;
        try {
            const data = await developer.status(controller.signal);
            if (!controller.signal.aborted) {
                setWorkspace(data);
                if (!data.readiness.gh || data.readiness.missing?.includes('policy')) setAccount(undefined);
                setIssue(current => current === 'settings.repair.unavailable' ? undefined : current);
            }
        } catch {
            if (!controller.signal.aborted) {
                setWorkspace(undefined);
                setAccount(undefined);
                setGrant('');
                setIssue('settings.repair.unavailable');
            }
        } finally {
            if (pending.current === controller) pending.current = null;
        }
    }, []);

    const active = workspace?.repairs.some(f => ['running', 'checking'].includes(f.status))
        || workspace?.self_tests.some(r => r.status === 'running')
        || !!workspace?.preview;
    useEffect(() => {
        if (busy) return;
        void refresh();
        const timer = window.setInterval(() => {
            if (document.visibilityState === 'visible') void refresh();
        }, active ? 3000 : 15000);
        return () => {
            window.clearInterval(timer);
            pending.current?.abort();
            pending.current = null;
        };
    }, [active, busy, refresh, version]);

    const act: Act = (fn, failure = 'settings.repair.actionError') => {
        if (busy) return;
        setIssue(undefined);
        setBusy(true);
        void fn().catch(() => setIssue(failure)).finally(() => {
            setBusy(false);
            setVersion(value => value + 1);
        });
    };
    if (!workspace) return <section className="settings-card repair-workspace">
        {issue
            ? <div className="repair-row"><span className="settings-error">{t(issue)}</span>
                <button type="button" className="link-btn" onClick={() => void refresh()}>{t('settings.repair.refresh')}</button>
            </div>
            : <span role="status">{t('settings.repair.loading')}</span>}
    </section>;

    const ready = workspace.readiness;
    const canRepair = native && ready.repair_prerequisites;
    const finding = workspace.findings.find(f => f.code === selected) ?? workspace.findings[0];
    const execute = canRepair && !!finding && grant === finding.code;
    const test = workspace.self_tests.find(r => r.test_id === latestTest) ?? workspace.self_tests[0];
    const fix = workspace.repairs.find(f => f.fix_id === chosen) ??
        workspace.repairs.find(f => f.fix_id === workspace.preview?.fix_id) ?? workspace.repairs[0];
    const proposals = workspace.proposals ?? { enabled: false, remaining: 2 };
    const testsBusy = workspace.self_tests.some(r => r.status === 'running');
    function selectPanel(next: Panel) {
        setIssue(undefined);
        setPanel(next);
        setGrant('');
        setRepair(false);
        if (!busy) void refresh();
    }

    return <section className="settings-card repair-workspace" aria-labelledby="repair-heading">
        <div className="repair-row">
            <strong id="repair-heading">{t('settings.repair.title')}</strong>
            <span className="repair-state"><ShieldCheck size={15} aria-hidden="true" />{t('settings.repair.private')}</span>
        </div>
        <Requirements info={ready} account={account} busy={busy} check={() => act(async () => {
            setAccount(undefined);
            const { github_signed_in, writable_fork } = await developer.doctor();
            setAccount({ github_signed_in, writable_fork });
        })} />
        <div className="segmented repair-panels" role="group" aria-label={t('settings.repair.title')}>
            {(['findings', 'tests', 'fixes'] as const).map(tab => {
                const count = tab === 'findings' ? workspace.findings.length : tab === 'fixes' ? workspace.repairs.length : 0;
                return <button type="button" key={tab} className={panel === tab ? 'is-active' : ''} aria-pressed={panel === tab}
                    disabled={busy} onClick={() => selectPanel(tab)}>
                    {t(('settings.repair.' + tab) as MessageKey)}{count > 0 && ' (' + count + ')'}
                </button>;
            })}
        </div>
        {busy && <span className="settings-hint" role="status">{t('settings.repair.working')}</span>}
        {issue && <p role="alert" className="settings-error">{t(issue)}</p>}

        {panel === 'findings' && <>
            <form className="repair-form" onSubmit={e => {
                e.preventDefault();
                if (!problem.trim() || busy) return;
                act(async () => {
                    const scope = await developer.feedback({ text: problem, previous: selected && finding?.code === selected ? selected : undefined });
                    setProblem('');
                    setGrant('');
                    setSelected(scope.code);
                }, 'settings.repair.scopeError');
            }}>
                <label htmlFor="repair-feedback">{t('settings.repair.problem')}</label>
                <textarea id="repair-feedback" rows={2} value={problem} onChange={event => setProblem(event.currentTarget.value)}
                    maxLength={4096} placeholder={t('settings.repair.placeholder')} spellCheck={false}
                    autoComplete="off" autoCorrect="off" dir="auto" aria-describedby="repair-privacy" disabled={busy} />
                <div className="repair-row">
                    <span id="repair-privacy" className="settings-hint">{t('settings.repair.scopeNotice')}</span>
                    <button type="submit" className="btn-secondary" disabled={busy || !problem.trim()}>{t('settings.repair.scope')}</button>
                </div>
            </form>
            {finding && <article className="repair-entry">
                <div className="repair-row">
                    <select aria-label={t('settings.repair.findings')} dir="ltr" value={finding.code} onChange={e => {
                        setSelected(e.currentTarget.value); setGrant('');
                    }}>
                        {workspace.findings.map(f => <option key={f.code} value={f.code}>{f.code} × {f.count}</option>)}
                    </select>
                    <button type="button" className="link-btn" disabled={busy} onClick={() => act(async () => {
                        await developer.dismiss({ code: finding.code }); setGrant(''); setSelected('');
                    })}>{t('settings.repair.forget')}</button>
                </div>
                <strong>{t('settings.repair.task')}</strong>
                <p className="repair-task" lang="en" dir="ltr">{finding.task}</p>
                <p className="settings-hint">{t('settings.repair.modelNotice')}</p>
                <label className="repair-check">
                    <input type="checkbox" checked={execute} disabled={!canRepair || busy} onChange={e => setGrant(e.currentTarget.checked ? finding.code : '')} />
                    {t('settings.repair.runNotice')}
                </label>
                <button type="button" className="btn-primary" disabled={busy || !canRepair} onClick={() => act(async () => {
                    const result = await developer.repair({ code: finding.code, allow_code: execute });
                    setChosen(result.fix_id);
                    selectPanel('fixes');
                })}>{t(execute ? 'settings.repair.fixTest' : 'settings.repair.propose')}</button>
            </article>}
            {!native && <p className="settings-hint">{t('settings.repair.needNative')}</p>}
            <div className="repair-entry">
                <label className="repair-check">
                    <input type="checkbox" checked={proposals.enabled} disabled={busy || (!canRepair && !proposals.enabled)}
                        onChange={e => { const enabled = e.currentTarget.checked; act(() => developer.proposals({ enabled })); }}
                        aria-describedby="repair-auto-hint" />
                    {t('settings.repair.auto')}
                </label>
                <p id="repair-auto-hint" className="settings-hint">{t('settings.repair.autoHint')}</p>
                {proposals.enabled && <p className="settings-hint">{t('settings.repair.budget', { count: proposals.remaining })}</p>}
            </div>
        </>}

        {panel === 'tests' && <>
            <p className="settings-hint">{t('settings.repair.testNotice')}</p>
            <select aria-label={t('settings.repair.tests')} value={suite} onChange={e => setSuite(e.currentTarget.value as Suite)}>
                <option value="quick">{t('settings.repair.quick')}</option>
                <option value="ui">{t('settings.repair.ui')}</option>
                <option value="all">{t('settings.repair.all')}</option>
            </select>
            <label className="repair-check">
                <input type="checkbox" checked={repair && canRepair} disabled={!canRepair || busy} onChange={e => setRepair(e.currentTarget.checked)} />
                {t('settings.repair.repairFirst')}
            </label>
            <button type="button" className="btn-primary" disabled={busy || !ready.git || testsBusy} onClick={() => act(async () => {
                const started = await developer.selfTest({ suite, repair: repair && canRepair, allow_code: true });
                setLatestTest(started.test_id);
                setRepair(false);
            })}>{t('settings.repair.startTests')}</button>
            {test && <article className="repair-entry" aria-live="polite">
                <div className="repair-row">
                    <select aria-label={t('settings.repair.history')} value={test.test_id} onChange={e => setLatestTest(e.currentTarget.value)} dir="ltr">
                        {workspace.self_tests.map(r => <option key={r.test_id} value={r.test_id}>{r.suite} · {r.test_id.slice(0, 8)}</option>)}
                    </select>
                    <State value={test.status} />
                </div>
                <Evidence id={test.test_id} checks={test.checks} scenes={test.scenes} kind="tests" />
                {test.status === 'error' && <span className="settings-error">{t('settings.repair.testError')}</span>}
                {test.fix_id && <button className="btn-secondary" type="button" onClick={() => {
                    setChosen(test.fix_id!); selectPanel('fixes');
                }}>{t('settings.repair.view')}</button>}
            </article>}
        </>}

        {panel === 'fixes' && (fix ? <>
            {workspace.repairs.length > 1 && <select aria-label={t('settings.repair.history')} value={fix.fix_id}
                onChange={e => setChosen(e.currentTarget.value)} dir="ltr">
                {workspace.repairs.map(item => <option value={item.fix_id} key={item.fix_id}>
                    {item.finding} · {item.fix_id.slice(0, 8)} · {t(STATES[item.status] ?? 'settings.repair.failed')}
                </option>)}
            </select>}
            <FixReview key={fix.fix_id + (fix.revision ?? '')} fix={fix} preview={workspace.preview} busy={busy} act={act} canRepair={canRepair} />
            {workspace.preview && workspace.preview.fix_id !== fix.fix_id &&
                <button className="link-btn" type="button" onClick={() => setChosen(workspace.preview!.fix_id)}>{t('settings.repair.activePreview')}</button>}
        </> : <p className="settings-hint">{t('settings.repair.empty')}</p>)}
    </section>;
}
