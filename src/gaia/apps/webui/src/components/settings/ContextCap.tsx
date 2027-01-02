// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState } from 'react';
import { Loader2 } from 'lucide-react';
import * as api from '../../services/api';
import { useT } from '../../i18n/useT';
import { formatWindow } from '../modelMeta';
import { ModelThinkingLevel } from './ModelThinkingLevel';
import type { ContextCap as ContextCapView } from '../../types/contextCap';

const NO_CAP = 'none';
const REPLY_SIZES = [4096, 8192, 16384, 32768, 65536, 131072];

/** The largest window GAIA gives any model, local or cloud. No cap by default. */
export function ContextCap({ model, cloud = false }: { model: string | null; cloud?: boolean }) {
    const t = useT();
    const [view, setView] = useState<ContextCapView | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const [saved, setSaved] = useState<'context' | 'reply' | null>(null);

    useEffect(() => {
        setError(null);
        setSaved(null);
        api.getContextCap(model)
            .then(setView)
            .catch((err) => setError(err instanceof Error ? err.message : String(err)));
    }, [model]);

    const apply = useCallback(async (value: string, change: 'context' | 'reply') => {
        if (busy) return;
        setBusy(true);
        setError(null);
        setSaved(null);
        try {
            const limit = value === NO_CAP ? null : Number(value);
            if (change === 'reply') {
                if (!model) return;
                setView(await api.setReplyLimit(model, limit));
            } else {
                setView(await api.setContextCap(limit, model));
            }
            setSaved(change);
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setBusy(false);
        }
    }, [model, busy]);

    if (!view) {
        if (error) return <p className="settings-error" role="alert">{error}</p>;
        return null;
    }

    const cap = view.max_context_tokens;
    const reply = view.reply_limit;
    const sizes = reply != null && !REPLY_SIZES.includes(reply)
        ? [...REPLY_SIZES, reply].sort((a, b) => a - b)
        : REPLY_SIZES;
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
                    onChange={(e) => void apply(e.target.value, 'context')}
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
            {saved === 'context' && <p className="settings-ok" role="status">{t('settings.cap.saved')}</p>}
            {model && reply !== undefined && (
                <>
                    <div className="model-in-use-field">
                        <label className="settings-label" htmlFor="reply-limit">{t('settings.reply.label')}</label>
                        <select
                            id="reply-limit"
                            className="settings-input"
                            value={reply == null ? NO_CAP : String(reply)}
                            aria-describedby={view.reply_limit_locked ? 'reply-hint reply-locked' : 'reply-hint'}
                            disabled={busy || view.reply_limit_locked}
                            onChange={(e) => void apply(e.target.value, 'reply')}
                        >
                            <option value={NO_CAP}>{t.bare('settings.think.automatic')}</option>
                            {sizes.map((size) => (
                                <option key={size} value={String(size)}>{t.bare('settings.ctx.tokens', { size: size % 1024 ? String(size) : formatWindow(size) })}</option>
                            ))}
                        </select>
                    </div>
                    <span id="reply-hint" className="settings-hint">{t('settings.reply.hint')}</span>
                    {view.reply_limit_locked && <span id="reply-locked" className="settings-hint">{t('settings.reply.locked')}</span>}
                    {saved === 'reply' && <p className="settings-ok" role="status">{t('settings.reply.saved')}</p>}
                </>
            )}
            {busy && <span className="settings-hint"><Loader2 size={13} className="spin" /> {t('settings.ctx.applying')}</span>}
            {cloud && model && view.cloud_thinking && <ModelThinkingLevel key={model} model={model} cloud />}
            {error && <p className="settings-error" role="alert">{error}</p>}
        </>
    );
}
