// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { Check, Loader2, X } from 'lucide-react';
import type { SkillAccess, SkillActivityLine, SkillSortedCommand } from '../../types/api.gen';
import { removeSkill } from '../../services/api';
import { ApiError } from '../../services/apiErrors';
import * as api from '../../services/skillsApi';
import type { MessageKey } from '../../i18n/registry';
import { useT } from '../../i18n/useT';
import { useSkillDialogStore } from '../../stores/skillDialogStore';
import { requestErrorText } from '../../utils/requestErrors';
import { ConfirmSheet } from '../setup/ConfirmSheet';
import { whyText } from './SkillReview';
import { SkillSetupSteps, useSkillSetup } from './SkillSetupSteps';
import { LEVELS, LEVEL_LABEL, SkillStatusMark, wantsSetup } from './skillStatus';

const LEVEL_NOTE: Record<api.SkillLevel, MessageKey> = {
    off: 'skill.level.offNote',
    'read-only': 'skill.level.readOnlyNote',
    'read-write': 'skill.level.readWriteNote',
};

const CHECK_LABEL: Record<string, MessageKey> = {
    files: 'skill.check.files',
    program: 'skill.check.program',
    sign_in: 'skill.check.signIn',
    test: 'skill.check.test',
};

const OUTCOME: Record<SkillActivityLine['outcome'], MessageKey | null> = {
    ran: null,
    failed: 'skill.activity.failed',
    not_approved: 'skill.activity.notApproved',
    not_done: 'skill.activity.notDone',
};

/** Lines of the activity list shown before "Show all". */
const FEW = 5;
/** How often to look whether a check of the scripts has ended. */
const CHECK_POLL_MS = 3000;

type Ask =
    | { kind: 'level'; level: api.SkillLevel }
    | { kind: 'read'; command: SkillSortedCommand }
    | { kind: 'remove' };

/** One added skill: whether it works, what it may do, what it did, and its setup. */
export function SkillDetail({ name, setupFirst, onTry, onClose }: {
    name: string;
    /** Open on the setup steps, as right after adding it. */
    setupFirst: boolean;
    onTry: (name: string) => void;
    onClose: () => void;
}) {
    const t = useT();
    const { setup, error: setupError, act } = useSkillSetup(name);
    const open = useSkillDialogStore((s) => s.open);
    const changed = useSkillDialogStore((s) => s.changed);
    const [access, setAccess] = useState<SkillAccess | null>(null);
    const [lines, setLines] = useState<SkillActivityLine[]>([]);
    const [all, setAll] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [ask, setAsk] = useState<Ask | null>(null);
    const [busy, setBusy] = useState(false);
    /** Counts the changes made here: a load older than one of them is out of date. */
    const changes = useRef(0);

    const fail = useCallback((err: unknown) => setError(requestErrorText(err, t)), [t]);
    const status = setup?.status;
    const checkedAt = setup?.health.checked_at;
    useEffect(() => {
        let gone = false;
        const before = changes.current;
        Promise.all([api.getSkillAccess(name), api.getSkillActivity(name)])
            .then(([a, log]) => { if (!gone && before === changes.current) { setAccess(a); setLines(log.lines); } })
            .catch((err) => { if (!gone) fail(err); });
        return () => { gone = true; };
    }, [name, fail, status, checkedAt]);
    useEffect(() => { if (status) changed(); }, [status, changed]);

    const checking = access !== null && !access.code_on && access.safety.why === 'running';
    useEffect(() => {
        if (!checking) return undefined;
        let gone = false;
        const timer = window.setInterval(() => {
            const before = changes.current;
            api.getSkillAccess(name)
                .then((now) => {
                    if (gone || before !== changes.current) return;
                    setAccess(now);
                    if (now.code_on || now.safety.why !== 'running') changed();
                })
                .catch((err) => {
                    if (gone) return;
                    fail(err);
                    // Removed somewhere else, so there is no check left to wait for.
                    if (err instanceof ApiError && err.httpStatus === 404) { setAccess(null); changed(); }
                });
        }, CHECK_POLL_MS);
        return () => { gone = true; window.clearInterval(timer); };
    }, [checking, name, fail, changed]);

    /** Run a change, then show what the server now says. */
    const apply = async (request: () => Promise<SkillAccess>) => {
        setBusy(true);
        setError(null);
        try {
            const now = await request();
            changes.current += 1;
            setAccess(now);
            setLines((await api.getSkillActivity(name)).lines);
            changed();
        } catch (err) {
            fail(err);
        } finally {
            setBusy(false);
            setAsk(null);
        }
    };

    const trust = async () => {
        setBusy(true);
        setError(null);
        try {
            const result = await api.trustSkillCode(name);
            if (!result.trusted && result.verdict !== 'CHECKING') setError(result.reason || result.findings.join(' '));
            const now = await api.getSkillAccess(name);
            changes.current += 1;
            setAccess(now);
            changed();
        } catch (err) {
            fail(err);
        } finally {
            setBusy(false);
        }
    };

    const remove = async () => {
        setBusy(true);
        try {
            await removeSkill(name);
            changed();
            onClose();
        } catch (err) {
            fail(err);
            setAsk(null);
        } finally {
            setBusy(false);
        }
    };

    if (!setup) {
        return setupError
            ? <p className="settings-error" role="alert"><bdi>{setupError}</bdi></p>
            : <p className="settings-hint" role="status"><Loader2 size={13} className="spin" /> {t('settings.loading')}</p>;
    }

    const level = access?.level || null;
    const steps = setup.steps.length > 0 && (
        <section aria-label={t('skill.setup.title')}>
            <h3 className="skill-section">{t('skill.setup.title')}</h3>
            <SkillSetupSteps setup={setup} act={act} onOpenSkill={(skill) => open({ kind: 'setup', name: skill })} />
        </section>
    );
    const stepsFirst = setupFirst || wantsSetup(setup.status) || setup.steps.some((s) => s.live);
    const shownLines = all ? lines : lines.slice(0, FEW);
    const signedIn = setup.steps.some((s) => (s.kind === 'sign_in' || s.kind === 'token') && s.state === 'done');

    return (
        <>
            <div className="skill-head">
                <SkillStatusMark status={setup.status} />
                {setup.status !== 'off' && !wantsSetup(setup.status) && (
                    <button type="button" className="link-btn" onClick={() => void act('test')} disabled={setup.steps.some((s) => s.live)}>{t('skill.checkAgain')}</button>
                )}
            </div>
            {(error || setupError) && <p className="settings-error" role="alert"><bdi>{error || setupError}</bdi></p>}
            {access && !access.code_on && (
                <div className="skill-safety is-review">
                    <span>{t('skill.scriptsOff')} {access.safety.why && whyText(access.safety.why, access.safety.detail, t)}</span>
                    <button type="button" className="btn-secondary" onClick={() => void trust()} disabled={busy || checking}>{t('skill.checkScripts')}</button>
                </div>
            )}
            {stepsFirst && steps}
            {setup.health.checks.length > 0 && (
                <ul className="skill-checks" aria-label={t('skill.health')}>
                    {setup.health.checks.map((c) => (
                        <li key={c.id} className={c.ok ? 'is-ok' : 'is-bad'}>
                            {c.ok ? <Check size={13} aria-hidden="true" /> : <X size={13} aria-hidden="true" />}
                            <span>{t(CHECK_LABEL[c.id] ?? 'skill.check.test')}{c.detail && <>: <bdi>{c.detail}</bdi></>}</span>
                        </li>
                    ))}
                </ul>
            )}
            {access && (
                <section aria-labelledby="skill-level">
                    <h3 id="skill-level" className="skill-section">{t('skill.level.title')}</h3>
                    <div className="skill-levels" role="group" aria-labelledby="skill-level">
                        {LEVELS.map((l) => (
                            <button
                                key={l} type="button" aria-pressed={level === l} disabled={busy}
                                onClick={() => {
                                    if (l === level) return;
                                    if (l === 'read-write') setAsk({ kind: 'level', level: l });
                                    else void apply(() => api.setSkillAccess(name, l));
                                }}
                            >{t(LEVEL_LABEL[l])}</button>
                        ))}
                    </div>
                    <p className="settings-hint">{t(level ? LEVEL_NOTE[level] : 'skill.level.unset')}</p>
                </section>
            )}
            {access && access.always_run.length > 0 && (
                <section aria-label={t('skill.always.title')}>
                    <h3 className="skill-section">{t('skill.always.title')}</h3>
                    <ul className="skill-commands">
                        {access.always_run.map((a) => {
                            const label = a.all_changes ? t('skill.always.all') : a.label || a.action;
                            return (
                                <li key={a.action || 'all'} className="skill-line">
                                    <bdi>{label}</bdi>
                                    <button type="button" className="link-btn" disabled={busy} aria-label={t('skill.always.askAgainAria', { action: label })}
                                        onClick={() => void apply(() => api.dropSkillAlwaysRun(name, a.action, a.all_changes))}>{t('skill.always.askAgain')}</button>
                                </li>
                            );
                        })}
                    </ul>
                </section>
            )}
            {access && access.commands.length > 0 && (
                <details className="skill-details">
                    <summary>{t('skill.can.title')}</summary>
                    <ul className="skill-commands">
                        {access.commands.map((c) => (
                            <li key={c.id}>
                                <span className="skill-line">
                                    <bdi>{c.label || c.id}</bdi>
                                    <span className="skill-kind">{t(c.kind === 'read' ? 'skill.can.read' : c.kind === 'change' ? 'skill.can.change' : 'skill.can.irreversible')}</span>
                                    <button type="button" className="link-btn" disabled={busy}
                                        onClick={() => { if (c.kind === 'read') void apply(() => api.sortSkillCommand(name, c.id, 'change')); else setAsk({ kind: 'read', command: c }); }}>
                                        {t(c.kind === 'read' ? 'skill.can.isChange' : 'skill.can.isRead')}
                                    </button>
                                </span>
                                <code dir="ltr">{c.command}</code>
                            </li>
                        ))}
                    </ul>
                </details>
            )}
            {access && access.overlaps.length > 0 && (
                <label className="skill-instead">
                    <input type="checkbox" checked={access.used_instead} disabled={busy} onChange={(e) => { const on = e.target.checked; void apply(() => api.replaceBuiltIn(name, on)); }} />
                    <span>{t('skill.useInstead', { names: access.overlaps.join(', ') })}</span>
                </label>
            )}
            {!stepsFirst && steps}
            {lines.length > 0 && (
                <section aria-label={t('skill.activity.title')}>
                    <h3 className="skill-section">{t('skill.activity.title')}</h3>
                    <ul className="skill-activity">
                        {shownLines.map((l, i) => (
                            <li key={`${l.at}-${i}`}>
                                <time dateTime={l.at}>{new Intl.DateTimeFormat(t.locale, { dateStyle: 'short', timeStyle: 'short' }).format(new Date(l.at))}</time>
                                <span>
                                    {OUTCOME[l.outcome] && <>{t(OUTCOME[l.outcome]!)}: </>}
                                    <bdi>{l.text || l.action}</bdi>
                                    {l.kind === 'setting' && l.by && l.by !== 'desktop' && <> · {t('skill.activity.fromPhone')}</>}
                                </span>
                            </li>
                        ))}
                    </ul>
                    {lines.length > FEW && <button type="button" className="link-btn" onClick={() => setAll((v) => !v)}>{t(all ? 'settings.skills.less' : 'skill.activity.all')}</button>}
                </section>
            )}
            <div className="skill-dialog-actions">
                <button type="button" className="btn-secondary" onClick={() => setAsk({ kind: 'remove' })} disabled={busy}>{t('settings.skills.remove')}</button>
                {signedIn && <button type="button" className="btn-secondary" onClick={() => void act('disconnect')} disabled={busy}>{t('skill.disconnect')}</button>}
                <button type="button" className="btn-primary" onClick={() => onTry(name)} disabled={level === 'off' || wantsSetup(setup.status)}>{t('settings.skills.try')}</button>
            </div>
            {ask?.kind === 'level' && (
                <ConfirmSheet title={t('skill.confirm.writeTitle', { name })} confirmLabel={t('skill.confirm.write')} cancelLabel={t('settings.skills.link.cancel')}
                    busy={busy} onCancel={() => setAsk(null)} onConfirm={() => void apply(() => api.setSkillAccess(name, ask.level, true))}>
                    <p>{t('skill.confirm.writeBody')}</p>
                </ConfirmSheet>
            )}
            {ask?.kind === 'read' && (
                <ConfirmSheet title={t('skill.confirm.readTitle')} confirmLabel={t('skill.can.isRead')} cancelLabel={t('settings.skills.link.cancel')}
                    busy={busy} onCancel={() => setAsk(null)} onConfirm={() => void apply(() => api.sortSkillCommand(name, ask.command.id, 'read', true))}>
                    <p>{t('skill.confirm.readBody')}</p>
                    <pre dir="ltr" className="skill-pre">{ask.command.command}</pre>
                </ConfirmSheet>
            )}
            {ask?.kind === 'remove' && (
                <ConfirmSheet title={t('settings.skills.removeTitle', { name })} confirmLabel={t('settings.skills.remove')} cancelLabel={t('settings.skills.keep')}
                    danger busy={busy} onCancel={() => setAsk(null)} onConfirm={() => void remove()}>
                    <p>{t('skill.confirm.removeBody')}</p>
                </ConfirmSheet>
            )}
        </>
    );
}
