// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState } from 'react';
import { Loader2 } from 'lucide-react';
import * as api from '../../services/api';
import { useT } from '../../i18n/useT';
import { formatWindow } from '../modelMeta';
import type { ContextCap as ContextCapView } from '../../types/contextCap';

const NO_CAP = 'none';

/** The largest window GAIA gives any model, local or cloud. No cap by default. */
export function ContextCap({ model }: { model: string | null }) {
    const t = useT();
    const [view, setView] = useState<ContextCapView | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const [saved, setSaved] = useState(false);

    useEffect(() => {
        setError(null);
        setSaved(false);
        api.getContextCap(model)
            .then(setView)
            .catch((err) => setError(err instanceof Error ? err.message : String(err)));
    }, [model]);

    const apply = useCallback(async (value: string) => {
        setBusy(true);
        setError(null);
        setSaved(false);
        try {
            setView(await api.setContextCap(value === NO_CAP ? null : Number(value), model));
            setSaved(true);
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setBusy(false);
        }
    }, [model]);

    if (!view) {
        if (error) return <p className="settings-error" role="alert">{error}</p>;
        return null;
    }

    const cap = view.max_context_tokens;
    // A cap set by hand or with `gaia config set` may not be one of the steps.
    const options = cap != null && !view.options.includes(cap)
        ? [...view.options, cap].sort((a, b) => a - b)
        : view.options;
    return (
        <>
            <div className="model-in-use-field">
                <label className="settings-label" htmlFor="ctx-cap">{t('settings.cap.label')}</label>
                <select
                    id="ctx-cap"
                    className="settings-input"
                    value={cap != null ? String(cap) : NO_CAP}
                    onChange={(e) => void apply(e.target.value)}
                    disabled={busy}
                >
                    <option value={NO_CAP}>{t.bare('settings.cap.none')}</option>
                    {options.map((o) => (
                        <option key={o} value={String(o)}>{t.bare('settings.ctx.tokens', { size: formatWindow(o) })}</option>
                    ))}
                </select>
            </div>
            <span className="settings-hint">{t('settings.cap.hint')}</span>
            {view.note && <span className="settings-hint"><bdi>{view.note}</bdi></span>}
            {busy && <span className="settings-hint"><Loader2 size={13} className="spin" /> {t('settings.ctx.applying')}</span>}
            {saved && <p className="settings-ok" role="status">{t('settings.cap.saved')}</p>}
            {error && <p className="settings-error" role="alert">{error}</p>}
        </>
    );
}
