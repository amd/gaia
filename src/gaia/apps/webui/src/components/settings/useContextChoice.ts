// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import * as api from '../../services/api';
import { ref } from '../../i18n/registry';
import { useT } from '../../i18n/useT';
import { formatWindow } from '../modelMeta';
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

/** How often, and how many times, GAIA checks whether a reload has finished. */
export const RELOAD_POLL_MS = 2000;
export const RELOAD_POLLS = 90;

export type NoticeTone = 'ok' | 'info';

export interface ContextChoiceState {
    view: ContextChoice | null;
    error: string | null;
    busy: boolean;
    /** What the last change did: reloading, saved for the next load, … */
    notice: string | null;
    /** How to show the notice: a result (ok) or a state still in flight or unconfirmed (info). */
    noticeTone: NoticeTone;
    /** Save a select value (Automatic or a size) and reload the model if GAIA can. */
    apply: (value: string) => Promise<boolean>;
    /** Read the sizes again, e.g. after a reply; ends a reload notice once the model is back at its size. */
    refresh: () => Promise<void>;
}

/** A local model's context sizes and the one in force, shared by Settings and the session panel. */
export function useContextChoice(model: string | null): ContextChoiceState {
    const t = useT();
    const [view, setView] = useState<ContextChoice | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const [notice, setNoticeText] = useState<string | null>(null);
    const [noticeTone, setNoticeTone] = useState<NoticeTone>('ok');
    const setNotice = useCallback((text: string | null, tone: NoticeTone = 'ok') => {
        setNoticeText(text);
        setNoticeTone(tone);
    }, []);

    // The size a reload was started at, until the model reports it loaded.
    const reloadingTo = useRef<number | null>(null);
    // Bumped to end an earlier poll when the model or the choice changes.
    const generation = useRef(0);

    useEffect(() => {
        generation.current += 1;
        reloadingTo.current = null;
        setView(null);
        setError(null);
        setNotice(null);
        if (!model) return;
        let stale = false;
        api.getContextChoice(model)
            .then((v) => { if (!stale) setView(v); })
            .catch((err) => { if (!stale) setError(err instanceof Error ? err.message : String(err)); });
        return () => { stale = true; generation.current += 1; };
    }, [model, setNotice]);

    /** Read the sizes; true once a pending reload is done. */
    const check = useCallback(async (gen: number): Promise<boolean> => {
        if (!model) return true;
        const v = await api.getContextChoice(model);
        if (gen !== generation.current) return true;
        setView(v);
        if (reloadingTo.current != null && v.loaded_ctx === reloadingTo.current) {
            reloadingTo.current = null;
            setNotice(null);
        }
        return reloadingTo.current == null;
    }, [model, setNotice]);

    const refresh = useCallback(async () => {
        try {
            await check(generation.current);
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        }
    }, [check]);

    const watchReload = useCallback(async (gen: number, name: string, size: string) => {
        for (let i = 0; i < RELOAD_POLLS; i++) {
            await new Promise((resolve) => setTimeout(resolve, RELOAD_POLL_MS));
            if (gen !== generation.current) return;
            try {
                if (await check(gen)) return;
            } catch (err) {
                if (gen === generation.current) setError(err instanceof Error ? err.message : String(err));
                return;
            }
        }
        if (gen !== generation.current || reloadingTo.current == null) return;
        reloadingTo.current = null;
        setNotice(t('settings.ctx.reloadUnconfirmed', { name, size }), 'info');
    }, [check, setNotice, t]);

    const apply = useCallback(async (value: string) => {
        if (!model) return false;
        setBusy(true);
        setError(null);
        setNotice(null);
        const gen = ++generation.current;
        reloadingTo.current = null;
        try {
            const next = await api.setContextChoice(model, value === AUTOMATIC ? null : Number(value));
            setView(next);
            const params = {
                name: next.display_name,
                size: next.chosen ? formatWindow(next.chosen) : ref('settings.ctx.automaticSize'),
            };
            const reason = next.reload?.reason;
            if (next.reload?.started) {
                setNotice(t('settings.ctx.reloading', params), 'info');
                reloadingTo.current = next.chosen ?? next.automatic;
                if (reloadingTo.current != null) void watchReload(gen, next.display_name, formatWindow(reloadingTo.current));
            }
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
    }, [model, setNotice, t, watchReload]);

    return { view, error, busy, notice, noticeTone, apply, refresh };
}
