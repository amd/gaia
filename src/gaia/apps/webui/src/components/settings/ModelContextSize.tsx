// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { ChevronDown, Loader2 } from 'lucide-react';
import { useT } from '../../i18n/useT';
import { useAnnounce } from '../LiveAnnouncer';
import { ctxLabel, formatWindow } from '../modelMeta';
import { isServerDown } from './ErrorNotice';
import { AUTOMATIC, useContextChoice } from './useContextChoice';

/** Context size for one local model: Automatic, or a size up to the most that fits this PC. */
export function ModelContextSize({ model }: { model: string }) {
    const t = useT();
    const { view, error, busy, notice, noticeTone, apply } = useContextChoice(model);
    useAnnounce(notice);

    if (error && !view) {
        if (isServerDown(error)) return <p className="settings-hint">{t('settings.ctx.serverDown')}</p>;
        return <p className="settings-error" role="alert">{error}</p>;
    }
    if (!view) return <p className="settings-hint"><Loader2 size={13} className="spin" /> {t('settings.ctx.checking')}</p>;

    const selected = view.chosen != null ? String(view.chosen) : AUTOMATIC;
    const loadedDiffers = view.chosen != null && view.loaded_ctx != null && view.loaded_ctx !== view.chosen;
    return (
        <>
            <div className="model-in-use-field">
                <label className="settings-label" htmlFor="ctx-size">{t('settings.ctx.label')}</label>
                <select
                    id="ctx-size"
                    className="settings-input"
                    value={selected}
                    onChange={(e) => void apply(e.target.value)}
                    disabled={busy || view.options.length === 0}
                >
                    <option value={AUTOMATIC}>
                        {view.automatic ? t.bare('settings.ctx.automaticAt', { size: formatWindow(view.automatic) }) : t.bare('settings.ctx.automatic')}
                    </option>
                    {view.options.map((o) => (
                        <option key={o} value={String(o)}>{t.bare('settings.ctx.tokens', { size: ctxLabel(o) })}</option>
                    ))}
                </select>
            </div>
            {view.note && <span className="settings-hint"><bdi>{view.note}</bdi></span>}
            {!view.note && !!view.max_fit && (
                <details className="settings-more">
                    <summary><ChevronDown size={13} className="settings-disclosure-chevron" aria-hidden="true" /> {t('settings.ctx.about')}</summary>
                    <span className="settings-hint">
                        {t('settings.ctx.explain', { size: ctxLabel(view.max_fit), name: view.display_name, memory: view.memory_source })}
                    </span>
                </details>
            )}
            {loadedDiffers && <span className="settings-hint">{t('settings.ctx.loadedAt', { size: formatWindow(view.loaded_ctx ?? 0) })}</span>}
            {busy && <span className="settings-hint"><Loader2 size={13} className="spin" /> {t('settings.ctx.applying')}</span>}
            {notice && <p className={noticeTone === 'ok' ? 'settings-ok' : 'settings-hint'}>{notice}</p>}
            {error && <p className="settings-error" role="alert">{error}</p>}
        </>
    );
}
