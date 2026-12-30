// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState } from 'react';
import { ChevronDown, Loader2 } from 'lucide-react';
import * as thinkingApi from '../../services/thinkingApi';
import { useT } from '../../i18n/useT';
import type { MessageKey } from '../../i18n/types';
import { isServerDown } from './ErrorNotice';
import type { ThinkingChoice } from '../../types';

const AUTOMATIC = 'auto';

const LEVEL_LABEL: Record<string, MessageKey> = {
    none: 'settings.think.level.none',
    low: 'settings.think.level.low',
    medium: 'settings.think.level.medium',
    high: 'settings.think.level.high',
    xhigh: 'settings.think.level.xhigh',
};

/** How hard one model thinks before it answers. Renders nothing for a model with no levels. */
export function ModelThinkingLevel({ model, cloud = false }: { model: string; cloud?: boolean }) {
    const t = useT();
    const [view, setView] = useState<ThinkingChoice | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const [saved, setSaved] = useState(false);

    useEffect(() => {
        setView(null);
        setError(null);
        setSaved(false);
        thinkingApi.getThinkingChoice(model)
            .then(setView)
            .catch((err) => setError(err instanceof Error ? err.message : String(err)));
    }, [model]);

    const apply = useCallback(async (value: string) => {
        setBusy(true);
        setError(null);
        setSaved(false);
        try {
            setView(await thinkingApi.setThinkingChoice(model, value === AUTOMATIC ? null : value));
            setSaved(true);
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setBusy(false);
        }
    }, [model]);

    if (error && !view) {
        if (isServerDown(error)) return null;
        return <p className="settings-error" role="alert">{error}</p>;
    }
    if (!view || (view.options.length === 0 && !view.stale)) return null;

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
                        <option key={o} value={o}>{LEVEL_LABEL[o] ? t.bare(LEVEL_LABEL[o]) : o}</option>
                    ))}
                </select>
            </div>
            <details className="settings-more">
                <summary><ChevronDown size={13} className="settings-disclosure-chevron" aria-hidden="true" /> {t('settings.think.about')}</summary>
                <span className="settings-hint">{cloud ? t('settings.think.hosted') : t('settings.think.explain', { name: view.display_name })}</span>
            </details>
            </>)}
            {busy && <span className="settings-hint"><Loader2 size={13} className="spin" /> {t('settings.ctx.applying')}</span>}
            {saved && <p className="settings-ok" role="status">{t('settings.think.saved')}</p>}
            {error && <p className="settings-error" role="alert">{error}</p>}
        </>
    );
}
