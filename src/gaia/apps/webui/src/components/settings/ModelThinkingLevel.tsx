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
    const [busy, setBusy] = useState(false);
    const [saved, setSaved] = useState(false);
    const [feedbackFor, setFeedbackFor] = useState<'thinking' | 'sampling'>('thinking');

    useEffect(() => {
        thinkingApi.getThinkingChoice(model)
            .then(setView)
            .catch((err) => setError(err instanceof Error ? err.message : String(err)));
    }, [model]);

    const apply = async (value: string | SamplingValues | null) => {
        setFeedbackFor(typeof value === 'string' ? 'thinking' : 'sampling');
        setBusy(true);
        setError(null);
        setSaved(false);
        try {
            const next = value === null
                ? await thinkingApi.resetModelChoices(model)
                : typeof value === 'string'
                    ? await thinkingApi.setThinkingChoice(model, value === AUTOMATIC ? null : value)
                    : await thinkingApi.setSampling(model, value);
            setView(next);
            setSaved(true);
            return true;
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
            return false;
        } finally {
            setBusy(false);
        }
    };

    if (error && !view) {
        if (isServerDown(error)) return null;
        return <p className="settings-error" role="alert">{error}</p>;
    }
    if (!view) return null;

    const label = (level: string) => {
        if (cloud && level === 'none') return t.bare('env.off');
        return Object.prototype.hasOwnProperty.call(LEVEL_LABEL, level) ? t.bare(LEVEL_LABEL[level]) : level;
    };
    const feedback = (<>
        {busy && <span className="settings-hint"><Loader2 size={13} className="spin" /> {t('settings.ctx.applying')}</span>}
        {saved && <p className="settings-ok" role="status">{t('settings.think.saved')}</p>}
        {error && <p className="settings-error" role="alert">{error}</p>}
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
            {!cloud && view.sampling && (
                <ModelSampling
                    values={view.sampling}
                    defaults={view.defaults}
                    busy={busy}
                    hasThinkingChoice={!!(view.chosen || view.stale)}
                    onSave={apply}
                    onEdit={() => setSaved(false)}
                />
            )}
            {feedbackFor === 'sampling' && feedback}
        </>
    );
}
