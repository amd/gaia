// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState } from 'react';
import * as api from '../../services/api';
import { ref } from '../../i18n/registry';
import { useT } from '../../i18n/useT';
import { ctxLabel } from '../modelMeta';
import type { ContextChoice } from '../../types';

/** The select's value for GAIA's automatic size. */
export const AUTOMATIC = 'auto';

/** The window a select value stands for; null when Automatic has no known size. */
export function targetSize(view: ContextChoice, value: string): number | null {
    return value === AUTOMATIC ? view.automatic : Number(value);
}

/** The window the model runs at now: loaded, else chosen, else automatic. */
export function currentSize(view: ContextChoice): number | null {
    return view.loaded_ctx ?? view.chosen ?? view.automatic;
}

export interface ContextChoiceState {
    view: ContextChoice | null;
    error: string | null;
    busy: boolean;
    /** What the last change did: reloading, saved for the next load, … */
    notice: string | null;
    /** Save a select value (Automatic or a size) and reload the model if GAIA can. */
    apply: (value: string) => Promise<boolean>;
}

/** A local model's context sizes and the one in force, shared by Settings and the session panel. */
export function useContextChoice(model: string | null): ContextChoiceState {
    const t = useT();
    const [view, setView] = useState<ContextChoice | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const [notice, setNotice] = useState<string | null>(null);

    useEffect(() => {
        setView(null);
        setError(null);
        setNotice(null);
        if (!model) return;
        let stale = false;
        api.getContextChoice(model)
            .then((v) => { if (!stale) setView(v); })
            .catch((err) => { if (!stale) setError(err instanceof Error ? err.message : String(err)); });
        return () => { stale = true; };
    }, [model]);

    const apply = useCallback(async (value: string) => {
        if (!model) return false;
        setBusy(true);
        setError(null);
        setNotice(null);
        try {
            const next = await api.setContextChoice(model, value === AUTOMATIC ? null : Number(value));
            setView(next);
            const params = {
                name: next.display_name,
                size: next.chosen ? ctxLabel(next.chosen) : ref('settings.ctx.automaticSize'),
            };
            const reason = next.reload?.reason;
            if (next.reload?.started) setNotice(t('settings.ctx.reloading', params));
            else if (reason === 'already_loaded') setNotice(t('settings.ctx.alreadyLoaded', params));
            else if (reason === 'warm_up') setNotice(t('settings.ctx.warmUp', params));
            else if (reason === 'busy') setNotice(t('settings.ctx.busy', params));
            else if (reason === 'not_gaias_server') setNotice(t('settings.ctx.ownServer', params));
            else if (reason === 'restarting') setNotice(t('settings.ctx.restarting'));
            else setNotice(t('settings.ctx.nextLoad'));
            return true;
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
            return false;
        } finally {
            setBusy(false);
        }
    }, [model, t]);

    return { view, error, busy, notice, apply };
}
