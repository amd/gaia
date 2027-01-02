// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import { ChevronDown, Loader2 } from 'lucide-react';
import * as thinkingApi from '../../services/thinkingApi';
import { useT } from '../../i18n/useT';
import type { MessageKey } from '../../i18n/types';
import { isServerDown } from './ErrorNotice';
import { ModelSampling } from './ModelSampling';
import type { SamplingValues, ThinkingChoice } from '../../types';

const AUTOMATIC = 'auto';

const LEVEL_LABEL: Record<string, MessageKey> = {
    on: 'env.on',
    off: 'env.off',
    none: 'settings.think.level.none',
    minimal: 'settings.think.level.minimal',
    max: 'settings.think.level.max',
    low: 'settings.think.level.low',
    medium: 'settings.think.level.medium',
    high: 'settings.think.level.high',
    xhigh: 'settings.think.level.xhigh',
};

/** Keyed by model so an old response cannot replace a new model’s settings. */
export function ModelThinkingLevel({ model, cloud = false }: { model: string; cloud?: boolean }) {
    const t = useT();
    const [view, setView] = useState<ThinkingChoice | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [saving, setSaving] = useState(false);
    const [retrying, setRetrying] = useState(false);
    const busy = saving || retrying;
    const [saved, setSaved] = useState(false);
    const [feedbackFor, setFeedbackFor] = useState<'thinking' | 'sampling'>('thinking');

    const [attempt, setAttempt] = useState(0);
    const retry = () => {
        setError(null);
        setSaved(false);
        setRetrying(true);
        setFeedbackFor('thinking');
        setAttempt(n => n + 1);
    };

    useEffect(() => {
        let active = true;
        thinkingApi.getThinkingChoice(model)
            .then(next => { if (active) setView(next); })
            .catch(err => { if (active) setError(err instanceof Error ? err.message : String(err)); })
            .finally(() => { if (active) setRetrying(false); });
        return () => { active = false; };
    }, [model, attempt]);

    const apply = async (value: string | SamplingValues | null) => {
        setFeedbackFor(typeof value === 'string' ? 'thinking' : 'sampling');
        setSaving(true);
        setError(null);
        setSaved(false);
        try {
            // Older servers ignore sampling/reset and interpret a missing level as
            // clearing thinking. Recheck support before writing after a restart.
            if (typeof value !== 'string') {
                const current = await thinkingApi.getThinkingChoice(model);
                if (current.model !== model) {
                    setError(t('settings.sampling.unavailable'));
                    return false;
                }
                if (!current.sampling) {
                    setView(current);
                    return false;
                }
            }
            const next = value === null
                ? await thinkingApi.resetModelChoices(model)
                : typeof value === 'string'
                    ? await thinkingApi.setThinkingChoice(model, value === AUTOMATIC ? null : value)
                    : await thinkingApi.setSampling(model, value);
            setView(next);
            // A legacy server can confirm thinking without supporting sampling.
            // Only a sampling save or reset needs the sampling fields back.
            if (typeof value !== 'string' && !next.sampling) return false;
            setSaved(true);
            return true;
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
            return false;
        } finally {
            setSaving(false);
        }
    };

    const retryButton = (
        <button type="button" className="link-btn" disabled={busy} onClick={retry}>
            {retrying && <Loader2 size={13} className="spin" aria-hidden="true" />}
            {t('runMode.settings.retry')}
        </button>
    );
    if (error && !view) {
        return (
            <p className="settings-error" role="alert">
                {isServerDown(error) ? t('serverDown.title') : error}{' '}{retryButton}
            </p>
        );
    }
    if (!view) return retrying ? retryButton : null;

    const label = (level: string) => {
        if (cloud && level === 'none') return t.bare('env.off');
        return Object.prototype.hasOwnProperty.call(LEVEL_LABEL, level) ? t.bare(LEVEL_LABEL[level]) : level;
    };
    const feedback = (<>
        {saving && <span className="settings-hint"><Loader2 size={13} className="spin" /> {t('settings.ctx.applying')}</span>}
        {saved && <p className="settings-ok" role="status">{t('settings.think.saved')}</p>}
        {error && <p className="settings-error" role="alert">{isServerDown(error) ? t('serverDown.title') : error}</p>}
    </>);

    return (
        <>
            {view.stale && (
                <p className="settings-error" role="alert">
                    {t('settings.think.stale', { name: view.display_name, level: view.stale })}{' '}
                    <button type="button" className="link-btn" onClick={() => void apply(AUTOMATIC)} disabled={busy}>
                        {t('settings.think.reset')}
                    </button>
                </p>
            )}
            {view.options.length > 0 && (<>
                <div className="model-in-use-field">
                    <label className="settings-label" htmlFor="thinking-level">{t('settings.think.label')}</label>
                    <select
                        id="thinking-level"
                        className="settings-input"
                        value={view.chosen ?? AUTOMATIC}
                        onChange={(e) => void apply(e.target.value)}
                        disabled={busy}
                    >
                        <option value={AUTOMATIC}>{t.bare('settings.think.automatic')}</option>
                        {view.options.map((o) => (
                            <option key={o} value={o}>{label(o)}</option>
                        ))}
                    </select>
                </div>
                <details className="settings-more">
                    <summary><ChevronDown size={13} className="settings-disclosure-chevron" aria-hidden="true" /> {t('settings.think.about')}</summary>
                    <span className="settings-hint">{cloud ? t('settings.think.hosted') : t('settings.think.explain', { name: view.display_name })}</span>
                </details>
            </>)}
            {feedbackFor === 'thinking' && feedback}
            {!cloud && (
                <ModelSampling
                    values={view.sampling}
                    defaults={view.sampling ? view.defaults : undefined}
                    busy={busy || !view.sampling}
                    hasThinkingChoice={!!(view.chosen || view.stale)}
                    onSave={apply}
                    onEdit={() => setSaved(false)}
                />
            )}
            {!cloud && !view.sampling && (
                <p className="settings-hint" role={feedbackFor === 'sampling' ? 'alert' : 'status'}>
                    {t('settings.sampling.unavailable')}{' '}{retryButton}
                </p>
            )}
            {feedbackFor === 'sampling' && feedback}
        </>
    );
}
