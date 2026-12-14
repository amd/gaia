// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { AlertTriangle, Loader2 } from 'lucide-react';
import * as api from '../../services/api';
import { useT } from '../../i18n/useT';
import { log } from '../../utils/logger';
import { formatWindow } from '../modelMeta';
import { formatTokens } from '../../utils/format';
import { AUTOMATIC, currentSize, targetSize, useContextChoice } from '../settings/useContextChoice';
import type { ChatCompacted, ContextFit } from '../../types';
import './ChatContextSize.css';

type LocalFit = Extract<ContextFit, { local: true }>;
type Fit = NonNullable<LocalFit['fit']>;

/** A smaller size this chat's history doesn't fit, waiting on the user's choice. */
interface Pending {
    value: string;
    fit: Fit;
}

const BLOCKER_KEYS = {
    harness: 'ctx.size.blocked.harness',
    locked: 'ctx.size.blocked.locked',
    off: 'ctx.size.blocked.off',
} as const;

const errorText = (err: unknown) => (err instanceof Error ? err.message : String(err));

/**
 * The chat's context size, changed from the chat itself. Growing applies at
 * once; shrinking below what the chat's history needs asks first, and where
 * summaries run, folds the older turns before the switch so none leave the
 * model's view.
 */
export function ChatContextSize({ sessionId, busy }: { sessionId: string; busy: boolean }) {
    const t = useT();
    const [chat, setChat] = useState<ContextFit | null>(null);
    const [readError, setReadError] = useState<string | null>(null);
    const [pending, setPending] = useState<Pending | null>(null);
    const [working, setWorking] = useState<'checking' | 'summarizing' | null>(null);
    const [failure, setFailure] = useState<string | null>(null);
    const [compacted, setCompacted] = useState<ChatCompacted | null>(null);
    const local = chat?.local ? chat : null;
    const choice = useContextChoice(local?.model ?? null);

    const read = useCallback(() => {
        let stale = false;
        api.getContextFit(sessionId)
            .then((fit) => {
                if (stale) return;
                setChat(fit);
                setReadError(null);
            })
            .catch((err) => {
                if (stale) return;
                log.chat.error(`Could not read the context fit for session=${sessionId}`, err);
                setReadError(errorText(err));
            });
        return () => { stale = true; };
    }, [sessionId]);

    useEffect(() => {
        setPending(null);
        setFailure(null);
        setCompacted(null);
        return read();
    }, [read]);
    // Re-read once each reply ends: the history just grew, and a reload may have finished.
    const wasBusy = useRef(busy);
    const refreshChoice = choice.refresh;
    useEffect(() => {
        const ended = wasBusy.current && !busy;
        wasBusy.current = busy;
        if (!ended) return undefined;
        void refreshChoice();
        return read();
    }, [busy, read, refreshChoice]);

    const switchTo = useCallback(async (value: string) => {
        setPending(null);
        if (await choice.apply(value)) read();
    }, [choice, read]);

    const pick = useCallback(async (value: string) => {
        const view = choice.view;
        if (!view || !local) return;
        setFailure(null);
        setCompacted(null);
        const target = targetSize(view, value);
        const now = currentSize(view) ?? local.window;
        if (target == null || target >= now) {
            await switchTo(value);
            return;
        }
        setWorking('checking');
        try {
            const checked = await api.getContextFit(sessionId, target);
            if (checked.local && checked.fit && !checked.fit.fits) {
                setChat(checked);
                setPending({ value, fit: checked.fit });
                return;
            }
        } catch (err) {
            setFailure(errorText(err));
            return;
        } finally {
            setWorking(null);
        }
        await switchTo(value);
    }, [choice.view, local, sessionId, switchTo]);

    const summarizeThenSwitch = useCallback(async () => {
        if (!pending) return;
        setFailure(null);
        setWorking('summarizing');
        let done: ChatCompacted;
        try {
            done = await api.compactChat(sessionId, pending.fit.ctx_size);
        } catch (err) {
            // The size stays as it was: a failed summary never switches.
            setFailure(errorText(err));
            return;
        } finally {
            setWorking(null);
        }
        setCompacted(done);
        if (!done.fits) {
            setFailure(t('ctx.size.stillTooBig', { size: formatWindow(pending.fit.ctx_size) }));
            setPending(null);
            read();
            return;
        }
        await switchTo(pending.value);
    }, [pending, sessionId, switchTo, read, t]);

    const turnOnSummaries = useCallback(async () => {
        setFailure(null);
        try {
            await api.updateSettings({ history_compaction: true });
        } catch (err) {
            setFailure(errorText(err));
            return;
        }
        if (pending) {
            const value = pending.value;
            setPending(null);
            await pick(value);
        } else {
            read();
        }
    }, [pending, pick, read]);

    if (readError && !chat) return <p className="cp-error" role="alert">{readError}</p>;
    if (!chat) return null;
    if (!local) return <p className="cp-note cs-cloud">{t('ctx.size.cloud')}</p>;
    const view = choice.view;
    if (choice.error && !view) return <p className="cp-error" role="alert">{choice.error}</p>;
    if (!view) return <p className="cp-note"><Loader2 size={13} className="spin" /> {t('settings.ctx.checking')}</p>;

    const selected = view.chosen != null ? String(view.chosen) : AUTOMATIC;
    const blocker = local.summaries.blocker;
    const disabled = choice.busy || working !== null || view.options.length === 0;
    return (
        <div className="cs-box">
            <div className="cs-field">
                <label className="cs-label" htmlFor={`cs-size-${sessionId}`}>{t('settings.ctx.label')}</label>
                <select
                    id={`cs-size-${sessionId}`}
                    className="cs-select"
                    value={selected}
                    onChange={(e) => void pick(e.target.value)}
                    disabled={disabled}
                >
                    <option value={AUTOMATIC}>
                        {view.automatic ? t.bare('settings.ctx.automaticAt', { size: formatWindow(view.automatic) }) : t.bare('settings.ctx.automatic')}
                    </option>
                    {view.options.map((o) => (
                        <option key={o} value={String(o)}>{t.bare('settings.ctx.tokens', { size: formatWindow(o) })}</option>
                    ))}
                </select>
            </div>
            {/* One sentence per line: in Arabic each carries its own English in brackets. */}
            <p className="cp-note">{t('ctx.size.uses', { history: formatTokens(local.history_tokens), budget: formatTokens(local.history_budget) })}</p>
            {view.loaded_ctx != null && <p className="cp-note">{t('settings.ctx.loadedAt', { size: formatWindow(view.loaded_ctx) })}</p>}
            {!local.overhead_measured && <p className="cp-note">{t('ctx.size.estimated')}</p>}
            {view.note && <p className="cp-note"><bdi>{view.note}</bdi></p>}

            {pending && (
                <div className="cp-warning cs-guard" role="alert">
                    <p className="cs-guard-lead">
                        <AlertTriangle size={13} aria-hidden="true" />
                        <span>{t('ctx.size.tooSmall', {
                            history: formatTokens(local.history_tokens),
                            size: formatWindow(pending.fit.ctx_size),
                            budget: formatTokens(pending.fit.history_budget),
                        })}</span>
                    </p>
                    {local.summaries.available ? (
                        <p className="cs-guard-text">{t('ctx.size.summarizeHint')}</p>
                    ) : (
                        <>
                            {blocker && <p className="cs-guard-text">{t(BLOCKER_KEYS[blocker])}</p>}
                            {/* gaiacpp summarizes what no longer fits itself, so nothing is hidden. */}
                            {blocker !== 'harness' && (
                                <p className="cs-guard-text">
                                    {pending.fit.turns_hidden > 0
                                        ? t.plural('ctx.size.hides', pending.fit.turns_hidden)
                                        : t('ctx.size.clips')}
                                </p>
                            )}
                        </>
                    )}
                    <div className="cs-actions">
                        {local.summaries.available ? (
                            <button type="button" className="btn-primary" onClick={() => void summarizeThenSwitch()} disabled={working !== null}>
                                {working === 'summarizing' && <Loader2 size={13} className="spin" aria-hidden="true" />}
                                {t('ctx.size.summarizeFirst')}
                            </button>
                        ) : (
                            <>
                                {blocker === 'off' && (
                                    <button type="button" className="btn-primary" onClick={() => void turnOnSummaries()}>
                                        {t('ctx.size.turnOn')}
                                    </button>
                                )}
                                <button type="button" className="btn-secondary" onClick={() => void switchTo(pending.value)} disabled={choice.busy}>
                                    {t('ctx.size.switchAnyway')}
                                </button>
                            </>
                        )}
                        <button type="button" className="btn-secondary" onClick={() => setPending(null)} disabled={working === 'summarizing'}>
                            {t('sp.cancel')}
                        </button>
                    </div>
                </div>
            )}

            {working === 'checking' && <p className="cp-note"><Loader2 size={13} className="spin" /> {t('settings.ctx.checking')}</p>}
            {working === 'summarizing' && <p className="cp-note" role="status">{t('ctx.size.summarizing')}</p>}
            {choice.busy && <p className="cp-note"><Loader2 size={13} className="spin" /> {t('settings.ctx.applying')}</p>}
            {compacted && compacted.turns_folded > 0 && (
                <p className="cp-note" role="status">
                    {t.plural('ctx.size.summarized', compacted.turns_folded, {
                        before: formatTokens(compacted.tokens_before),
                        after: formatTokens(compacted.tokens_after),
                    })}
                </p>
            )}
            {choice.notice && <p className={choice.noticeTone === 'ok' ? 'cp-note cs-ok' : 'cp-note'} role="status">{choice.notice}</p>}
            {(failure || choice.error) && <p className="cp-error" role="alert">{failure ?? choice.error}</p>}
        </div>
    );
}
