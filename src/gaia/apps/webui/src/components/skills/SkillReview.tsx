// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from 'react';
import { Loader2, ShieldAlert, ShieldCheck, ShieldX } from 'lucide-react';
import type { SkillLinkAddResponse, SkillLinkEntry, SkillLinkPreviewResponse, SkillSafety } from '../../types/api.gen';
import * as api from '../../services/skillsApi';
import type { MessageKey } from '../../i18n/registry';
import { useT, type Translate } from '../../i18n/useT';
import { requestErrorText } from '../../utils/requestErrors';

const WHY: Record<string, MessageKey> = {
    scripted_blocked: 'skill.why.scriptedBlocked',
    scripted_review: 'skill.why.scriptedReview',
    review_harmful: 'skill.why.harmful',
    review_concern: 'skill.why.concern',
    no_model: 'skill.why.noModel',
    unproven_model: 'skill.why.unproven',
    unreadable_answer: 'skill.why.unreadable',
    too_long: 'skill.why.tooLong',
    model_failed: 'skill.why.failed',
    running: 'skill.why.running',
};

export const whyText = (why: string, detail: string, t: Translate) => (WHY[why] ? t(WHY[why]) : detail);

const blocked = (s: SkillLinkEntry) => s.safety?.result === 'blocked' || s.verdict === 'BLOCK';
const addable = (s: SkillLinkEntry) => !s.error && !blocked(s);
/** Installed from somewhere else: adding it replaces that copy, so the person says so. */
const elsewhere = (s: SkillLinkEntry) => s.installed && !s.update;

function SafetyLine({ skill }: { skill: SkillLinkEntry }) {
    const t = useT();
    const safety = skill.safety;
    if (!safety) return null;
    const running = safety.why === 'running';
    const Icon = running ? Loader2 : safety.result === 'passed' ? ShieldCheck : safety.result === 'blocked' ? ShieldX : ShieldAlert;
    return (
        <p className={`skill-safety is-${running ? 'running' : safety.result}`} role="status">
            <Icon size={14} className={running ? 'spin' : undefined} aria-hidden="true" />
            <span>
                {safety.result === 'passed' ? t('skill.safety.passed') : whyText(safety.why, safety.detail, t)}
                {safety.result === 'review' && skill.has_code && <> {t(running ? 'skill.safety.scriptsWait' : 'skill.safety.scriptsOff')}</>}
            </span>
        </p>
    );
}

function CommandGroup({ title, commands }: { title: string; commands: SkillSafety['commands'] }) {
    if (commands.length === 0) return null;
    return (
        <div>
            <h4 className="skill-subhead">{title}</h4>
            <ul className="skill-commands">
                {commands.map((c) => (
                    <li key={c.id}>
                        <bdi>{c.label || c.id}</bdi>
                        <code dir="ltr">{c.command}</code>
                        {c.flagged && <span className="skill-flag"><bdi>{c.flagged}</bdi></span>}
                    </li>
                ))}
            </ul>
        </div>
    );
}

function ReviewDetails({ skill }: { skill: SkillLinkEntry }) {
    const t = useT();
    const safety = skill.safety;
    if (!safety) return null;
    const reads = safety.commands.filter((c) => c.kind === 'read');
    const changes = safety.commands.filter((c) => c.kind !== 'read');
    return (
        <details className="skill-details">
            <summary>{t('settings.skills.link.details')}</summary>
            <CommandGroup title={t('skill.review.reads')} commands={reads} />
            <CommandGroup title={t('skill.review.changes')} commands={changes} />
            {safety.unsorted.length > 0 && (
                <div>
                    <h4 className="skill-subhead">{t('skill.review.unsorted')}</h4>
                    <ul className="skill-commands">{safety.unsorted.map((c) => <li key={c}><code dir="ltr">{c}</code></li>)}</ul>
                </div>
            )}
            {(safety.concerns.length > 0 || safety.scripted_notes.length > 0) && (
                <div>
                    <h4 className="skill-subhead">{t('skill.review.noticed')}</h4>
                    <ul className="skill-notes">
                        {safety.concerns.map((c) => (
                            <li key={`${c.check}-${c.file}-${c.line}`}><bdi>{c.why}</bdi> <code dir="ltr">{c.file}:{c.line}</code></li>
                        ))}
                        {safety.scripted_notes.map((n) => (
                            <li key={`${n.file}-${n.line}-${n.message}`}><bdi>{n.message}</bdi> <code dir="ltr">{n.file}:{n.line}</code></li>
                        ))}
                    </ul>
                </div>
            )}
            {safety.model && (
                <p className="settings-hint">{t(safety.hosted ? 'skill.review.readByHosted' : 'skill.review.readBy', { model: safety.model })}</p>
            )}
        </details>
    );
}

/** What the skill can do, in one sentence. */
function sentence(skill: SkillLinkEntry, t: Translate): string {
    const commands = skill.safety?.commands ?? [];
    if (commands.length === 0) return t('skill.review.instructionsOnly');
    return t(commands.some((c) => c.kind !== 'read') ? 'skill.review.readsAndChanges' : 'skill.review.readsOnly');
}

/** The one decision about a dropped skill: what it is, whether it passed, and Add. */
export function SkillReview({ file, onAdded, onCancel }: {
    file: File;
    onAdded: (result: SkillLinkAddResponse) => void;
    onCancel: () => void;
}) {
    const t = useT();
    const [preview, setPreview] = useState<SkillLinkPreviewResponse | null>(null);
    const [picked, setPicked] = useState<Set<string>>(new Set());
    const [error, setError] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const live = useRef(true);

    useEffect(() => {
        live.current = true;
        api.previewSkillPackage(file)
            .then((p) => {
                if (!live.current) return;
                setPreview(p);
                const several = p.skills.length > 1;
                setPicked(new Set(p.skills.filter((s) => addable(s) && !(several && elsewhere(s))).map((s) => s.name)));
            })
            .catch((err) => { if (live.current) setError(requestErrorText(err, t)); });
        return () => { live.current = false; };
        // The file is read once; a language change must not upload it again.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [file]);

    const running = preview?.skills.filter((s) => s.check_id && s.safety?.why === 'running').map((s) => s.check_id!) ?? [];
    const runningKey = running.join(' ');
    useEffect(() => {
        if (!runningKey) return;
        const timer = setInterval(() => {
            for (const id of runningKey.split(' ')) {
                api.getSkillPackageCheck(id)
                    .then((state) => {
                        if (!live.current || !state.done) return;
                        setPreview((p) => p && { ...p, skills: p.skills.map((s) => (s.check_id === id ? { ...s, safety: state.safety } : s)) });
                    })
                    .catch((err) => { if (live.current) setError(requestErrorText(err, t)); });
            }
        }, 1500);
        return () => clearInterval(timer);
    }, [runningKey, t]);

    const add = async () => {
        if (!preview) return;
        const names = preview.skills.filter((s) => addable(s) && picked.has(s.name));
        setBusy(true);
        setError(null);
        try {
            const result = await api.addSkillPackage(file, preview.pin, names.map((s) => s.name), names.filter(elsewhere).map((s) => s.name));
            const failed = Object.entries(result.failed);
            if (result.added.length > 0) onAdded(result);
            else setError(failed.map(([name, why]) => `${name}: ${why}`).join(' '));
        } catch (err) {
            setError(requestErrorText(err, t));
        } finally {
            if (live.current) setBusy(false);
        }
    };

    if (!preview) {
        return (
            <>
                {error
                    ? <><p className="settings-error" role="alert"><bdi>{error}</bdi></p><p className="settings-hint">{t('skill.review.attachHint')}</p></>
                    : <p className="settings-hint" role="status"><Loader2 size={13} className="spin" /> {t('skill.review.reading', { name: file.name })}</p>}
                <div className="skill-dialog-actions">
                    <button type="button" className="btn-secondary" onClick={onCancel}>{t(error ? 'skill.close' : 'settings.skills.link.cancel')}</button>
                </div>
            </>
        );
    }

    const one = preview.skills.length === 1 ? preview.skills[0] : null;
    const toggle = (name: string) => setPicked((prev) => {
        const next = new Set(prev);
        if (next.has(name)) next.delete(name); else next.add(name);
        return next;
    });
    const chosen = preview.skills.filter((s) => addable(s) && picked.has(s.name));
    const withoutScripts = chosen.some((s) => s.has_code && s.safety?.result !== 'passed');
    const action = one && elsewhere(one) ? t('skill.review.replace')
        : one?.update ? t('skill.review.update')
        : withoutScripts ? t('skill.review.addWithoutScripts')
        : t('skill.review.add');

    return (
        <>
            {preview.skills.map((s) => (
                <section key={s.path || s.name} className="skill-review" aria-label={s.name}>
                    <h3 className="skill-review-name">
                        {one ? <bdi>{s.name}</bdi> : (
                            <label>
                                <input type="checkbox" checked={addable(s) && picked.has(s.name)} disabled={!addable(s) || busy} onChange={() => toggle(s.name)} />
                                <bdi>{s.name}</bdi>
                            </label>
                        )}
                        {s.version && <bdi dir="ltr" className="skill-review-version">{s.update && s.installed_version && s.installed_version !== s.version ? `${s.installed_version} → ${s.version}` : s.version}</bdi>}
                    </h3>
                    {s.description && <p><bdi>{s.description}</bdi></p>}
                    {s.error ? <p className="settings-error" role="alert"><bdi>{s.error}</bdi></p> : (
                        <>
                            <p>{sentence(s, t)} {!s.update && t('skill.review.startsReadOnly')}</p>
                            {s.has_code && <p className="settings-hint">{t('skill.review.runsPrograms')}</p>}
                            {!!s.untested?.length && <p className="skill-safety is-review">{t('skill.review.untested')}</p>}
                            {elsewhere(s) && <p className="skill-safety is-review">{t('skill.review.elsewhere', { from: s.installed_from || s.name })}</p>}
                            <SafetyLine skill={s} />
                        </>
                    )}
                    <ReviewDetails skill={s} />
                </section>
            ))}
            {error && <p className="settings-error" role="alert"><bdi>{error}</bdi></p>}
            {preview.skills.some(addable) && <p className="settings-hint">{t('settings.skills.link.trust')}</p>}
            <div className="skill-dialog-actions">
                <button type="button" className="btn-secondary" onClick={onCancel} disabled={busy}>
                    {t(one && elsewhere(one) ? 'skill.review.keepOld' : preview.skills.some(addable) ? 'settings.skills.link.cancel' : 'skill.close')}
                </button>
                {preview.skills.some(addable) && (
                    <button type="button" className="btn-primary" onClick={() => void add()} disabled={busy || chosen.length === 0}>
                        {busy ? <><Loader2 size={13} className="spin" /> {t('settings.skills.link.adding')}</> : action}
                    </button>
                )}
            </div>
        </>
    );
}
