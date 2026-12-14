// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import { AlertTriangle, Loader2 } from 'lucide-react';
import * as api from '../../services/api';
import { isMessageKey, ref } from '../../i18n/registry';
import { tEn, useT, type Translate } from '../../i18n/useT';
import { CLAIMS_ESCAPE } from '../../hooks/useEscapeToClose';
import { useAnnounce } from '../LiveAnnouncer';
import { requestErrorText } from '../../utils/requestErrors';
import { SkillDescription } from './SkillDescription';
import type { FeaturedLibrary, LinkAddResult, LinkPreview, LinkSkill } from '../../types';

/** A link with nothing behind it in the user's language, naming the link they pasted; other errors as sent. */
function linkErrorText(err: unknown, t: Translate): string {
    if (err instanceof api.ApiError && err.reason === 'link_not_found') {
        const link = err.body?.link;
        if (typeof link === 'string' && err.body?.hint === 'slashed_branch') {
            return `${t('settings.skills.link.notFound', { link })} ${t('settings.skills.link.notFoundSlashedBranch', { link })}`;
        }
        if (typeof link === 'string' && tEn('settings.skills.link.notFound', { link }) === err.detail) {
            return t('settings.skills.link.notFound', { link });
        }
    }
    return requestErrorText(err, t);
}

/** Ready to add: readable, not blocked, new or an update, and code only when allowed. */
const addable = (s: LinkSkill, allowCode: boolean) =>
    !s.error && (!s.installed || s.update) && (allowCode || !s.has_code);

function summarize(result: LinkAddResult, t: Translate): string {
    const updated = result.added.filter((a) => a.updated).map((a) => a.name);
    const added = result.added.filter((a) => !a.updated).map((a) => a.name);
    const part = (verb: 'added' | 'updated', names: string[]) =>
        names.length > 3
            ? t(`settings.skills.link.${verb}Count`, { n: names.length })
            : t(`settings.skills.link.${verb}`, { names: names.join(', ') });
    return [added.length ? part('added', added) : '', updated.length ? part('updated', updated) : ''].filter(Boolean).join(' ');
}

/** Paste a link to a skill or a skills library, review what it holds, then add it. */
export function AddSkillsFromLink({ onAdded }: { onAdded: () => void }) {
    const t = useT();
    const [url, setUrl] = useState('');
    const [busy, setBusy] = useState<'preview' | 'add' | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [preview, setPreview] = useState<LinkPreview | null>(null);
    const [picked, setPicked] = useState<Set<string>>(new Set());
    const [allowCode, setAllowCode] = useState(false);
    const [result, setResult] = useState<LinkAddResult | null>(null);
    useAnnounce(result ? (result.added.length > 0 ? summarize(result, t) : t('settings.skills.link.notAdded', { n: Object.keys(result.failed).length })) : null);
    const [featured, setFeatured] = useState<FeaturedLibrary[]>([]);

    useEffect(() => {
        let cancelled = false;
        api.listFeaturedSkillLibraries()
            .then((r) => { if (!cancelled) setFeatured(r.libraries); })
            .catch((err) => { if (!cancelled) setError(t('settings.skills.link.featuredFailed', { error: requestErrorText(err, t) })); });
        return () => { cancelled = true; };
    }, [t]);

    const read = async (link: string) => {
        if (!link.trim()) return;
        setBusy('preview');
        setError(null);
        setPreview(null);
        setResult(null);
        try {
            const p = await api.previewSkillLink(link.trim());
            setPreview(p);
            setPicked(new Set(p.skills.filter((s) => addable(s, false)).map((s) => s.name)));
        } catch (err) {
            setError(linkErrorText(err, t));
        } finally {
            setBusy(null);
        }
    };

    const add = async () => {
        if (!preview || picked.size === 0) return;
        setBusy('add');
        setError(null);
        try {
            const r = await api.addSkillsFromLink(preview.link, [...picked], allowCode, preview.pin);
            setResult(r);
            setPreview(null);
            setUrl('');
            if (r.added.length) onAdded();
        } catch (err) {
            setError(linkErrorText(err, t));
        } finally {
            setBusy(null);
        }
    };

    const toggle = (name: string) => setPicked((prev) => {
        const next = new Set(prev);
        if (next.has(name)) next.delete(name); else next.add(name);
        return next;
    });

    const toggleCode = (on: boolean) => {
        setAllowCode(on);
        if (!on && preview) {
            const code = new Set(preview.skills.filter((s) => s.has_code).map((s) => s.name));
            setPicked((prev) => new Set([...prev].filter((n) => !code.has(n))));
        }
    };

    const selectable = preview?.skills.filter((s) => addable(s, allowCode)) ?? [];
    const allPicked = selectable.length > 0 && selectable.every((s) => picked.has(s.name));
    const hasCode = preview?.skills.some((s) => s.has_code && !s.error) ?? false;

    return (
        <div className="settings-card skill-link">
            <div className="skill-link-top">
                <span className="settings-label">{t('settings.skills.link.title')}</span>
                {featured.map((f) => {
                    // A library the UI has no words for keeps the description the backend sent.
                    const key = `settings.skills.link.featured.${f.id}`;
                    const known = isMessageKey(key);
                    return (
                        <button
                            key={f.id}
                            type="button"
                            className="btn-secondary skill-link-chip"
                            onClick={() => { setUrl(f.url); void read(f.url); }}
                            disabled={busy !== null}
                            title={known ? t(key) : f.description}
                            aria-label={t('settings.skills.link.getAria', { name: f.name, description: known ? ref(key) : f.description })}
                        >
                            {t('settings.skills.link.get', { name: f.name })}
                        </button>
                    );
                })}
            </div>
            <form className="skill-link-form" onSubmit={(e) => { e.preventDefault(); void read(url); }}>
                <input
                    className="settings-input"
                    type="text"
                    inputMode="url"
                    value={url}
                    onChange={(e) => setUrl(e.target.value)}
                    onKeyDown={(e) => {
                        if (e.key !== 'Escape' || busy !== null || !(preview || url)) return;
                        e.preventDefault();
                        if (preview) setPreview(null); else setUrl('');
                    }}
                    {...CLAIMS_ESCAPE}
                    onPaste={(e) => {
                        if (busy !== null) return;
                        const pasted = e.clipboardData.getData('text').trim();
                        if (pasted) { e.preventDefault(); setUrl(pasted); void read(pasted); }
                    }}
                    placeholder={t.bare('settings.skills.link.placeholder')}
                    title={t('settings.skills.link.hint')}
                    aria-label={t('settings.skills.link.aria')}
                    readOnly={busy !== null}
                    aria-busy={busy === 'preview'}
                />
                <button type="submit" className="btn-secondary" disabled={!url.trim() || busy !== null}>
                    {busy === 'preview' ? <><Loader2 size={13} className="spin" /> {t('settings.skills.link.reading')}</> : t('settings.skills.link.read')}
                </button>
            </form>
            {error && <p className="settings-error" role="alert">{error}</p>}

            {preview && (
                <div className="skill-link-preview">
                    <details className="skill-link-warning" role="note">
                        <summary>
                            <AlertTriangle size={14} aria-hidden="true" />
                            {t('settings.skills.link.trust')}
                        </summary>
                        <p><bdi>{preview.warning}</bdi></p>
                    </details>
                    <div className="skill-link-head">
                        <span>{t('settings.skills.link.found', { n: preview.skills.length, source: preview.source })}</span>
                        {selectable.length > 1 && (
                            <button
                                type="button"
                                className="btn-secondary"
                                onClick={() => setPicked(allPicked ? new Set() : new Set(selectable.map((s) => s.name)))}
                            >
                                {allPicked ? t('settings.skills.link.none') : t('settings.skills.link.all')}
                            </button>
                        )}
                    </div>
                    <ul className="skill-list skill-link-list">
                        {preview.skills.map((s) => {
                            const can = addable(s, allowCode);
                            const tag = s.error ? (s.verdict === 'BLOCK' ? t('settings.skills.link.tagBlocked') : t('settings.skills.link.tagUnreadable'))
                                : s.installed && !s.update ? t('settings.skills.link.tagElsewhere')
                                : s.update ? t('settings.skills.link.tagUpdate')
                                : null;
                            const why = s.error
                                ?? (s.installed && !s.update ? t('settings.skills.link.whyElsewhere')
                                    : s.update ? t('settings.skills.link.whyUpdate')
                                    : null);
                            const hasDetails = !!why || s.findings.length > 0 || (s.has_code && !allowCode);
                            return (
                                <li key={s.path} className="skill-row">
                                    <label className="skill-link-pick">
                                        <input
                                            type="checkbox"
                                            checked={can && picked.has(s.name)}
                                            disabled={!can}
                                            onChange={() => toggle(s.name)}
                                            aria-label={t('settings.skills.link.addAria', { name: s.name })}
                                        />
                                        <span className="skill-row-text">
                                            <span className="skill-row-name">
                                                {s.name}
                                                {tag && <span className={`skill-link-tag${s.error ? ' is-bad' : ''}`}>{tag}</span>}
                                                {s.has_code && <span className="skill-link-tag">{t('settings.skills.link.tagCode')}</span>}
                                                {s.verdict === 'REVIEW' && <span className="skill-link-tag">{t('settings.skills.link.tagReview')}</span>}
                                            </span>
                                            {s.description && <SkillDescription text={s.description} />}
                                            {s.permissions.length > 0 ? (
                                                <span className="skill-link-perms">
                                                    <span className="skill-link-perms-label">{t('settings.skills.link.can')}</span>
                                                    <ul aria-label={t('settings.skills.link.permsAria', { name: s.name })}>
                                                        {s.permissions.map((p) => (
                                                            <li key={p.grant}>
                                                                <bdi>{p.text}</bdi> <bdi dir="ltr"><code>{p.grant}</code></bdi>
                                                            </li>
                                                        ))}
                                                    </ul>
                                                </span>
                                            ) : (
                                                <span className="skill-link-perms">
                                                    {t(s.permissions_unreadable ? 'settings.skills.link.permissionsUnreadable' : 'settings.skills.link.noPermissions')}
                                                </span>
                                            )}
                                            {hasDetails && (
                                                <details className="skill-link-findings">
                                                    <summary>{t('settings.skills.link.details')}</summary>
                                                    {why && <p><bdi>{why}</bdi></p>}
                                                    {s.has_code && !allowCode && <p>{t('settings.skills.link.shipsCode')}</p>}
                                                    {s.findings.length > 0 && <ul>{s.findings.map((f) => <li key={f}><bdi>{f}</bdi></li>)}</ul>}
                                                </details>
                                            )}
                                        </span>
                                    </label>
                                </li>
                            );
                        })}
                    </ul>
                    <div className="skill-link-actions">
                        {hasCode && (
                            <label className="skill-link-code" title={t('settings.skills.link.codeHint')}>
                                <input type="checkbox" checked={allowCode} onChange={(e) => toggleCode(e.target.checked)} />
                                <span>{t('settings.skills.link.includeCode')}</span>
                            </label>
                        )}
                        <button type="button" className="btn-secondary" onClick={() => setPreview(null)} disabled={busy !== null}>
                            {t('settings.skills.link.cancel')}
                        </button>
                        <button type="button" className="btn-primary" onClick={() => void add()} disabled={picked.size === 0 || busy !== null}>
                            {busy === 'add' ? <><Loader2 size={13} className="spin" /> {t('settings.skills.link.adding')}</> : t('settings.skills.link.add', { n: picked.size })}
                        </button>
                    </div>
                </div>
            )}

            {result && (
                <div className="skill-link-result">
                    {result.added.length > 0 && <p>{summarize(result, t)}</p>}
                    {Object.keys(result.failed).length > 0 && (
                        <details>
                            <summary>{t('settings.skills.link.notAdded', { n: Object.keys(result.failed).length })}</summary>
                            <ul className="grant-list">
                                {Object.entries(result.failed).map(([name, why]) => <li key={name}><bdi><strong>{name}</strong></bdi> — <bdi>{why}</bdi></li>)}
                            </ul>
                        </details>
                    )}
                </div>
            )}
        </div>
    );
}
