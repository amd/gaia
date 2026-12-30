// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { Popover } from './Popover';
import * as api from '../services/api';
import { useChatStore } from '../stores/chatStore';
import { useModelStore, selectChipModel } from '../stores/modelStore';
import { dateLocale, useT } from '../i18n/useT';
import { log } from '../utils/logger';
import type { ChatSpending, ContextUsage } from '../types';
import { formatTokens, minimumUsd } from '../utils/format';
import './ContextMeter.css';
import './SpendMeter.css';

/** Four places when any amount is a share of a cent, so none reads as "$0.00"; else two. */
export function usdDigits(...amounts: number[]): number {
    return amounts.some((usd) => usd > 0 && usd < 0.01) ? 4 : 2;
}

/** "$0.04"; pass `digits` so amounts shown side by side keep the same precision. */
export function formatUsd(usd: number, digits: number = usdDigits(usd)): string {
    if (usd > 0 && usd < 10 ** -digits) return `<$${(10 ** -digits).toFixed(digits)}`;
    return `$${usd.toFixed(digits)}`;
}

/** The start of the viewer's local day, as the instant the backend compares against. */
export function startOfLocalDay(now: Date = new Date()): string {
    const day = new Date(now);
    day.setHours(0, 0, 0, 0);
    return day.toISOString();
}

interface SpendMeterProps {
    sessionId: string;
    live?: ContextUsage['live'];
    /** A reply is running; the totals refresh once it ends. */
    busy: boolean;
}

/** This chat's and today's cloud spending, shown only while a priced cloud model is in use. */
export function SpendMeter({ sessionId, busy, live }: SpendMeterProps) {
    const t = useT();
    const active = useModelStore((s) => s.active);
    const model = useChatStore((s) => selectChipModel(active, s.sessions, s.currentSessionId));
    const openSettings = useChatStore((s) => s.openSettings);
    const anchor = useRef<HTMLButtonElement>(null);
    const [open, setOpen] = useState(false);
    const [saved, setSaved] = useState<{ session: string; data: ChatSpending } | null>(null);
    const revision = useRef(0);
    const close = useCallback(() => setOpen(false), []);

    const load = useCallback(() => {
        const request = ++revision.current;
        void (async () => {
            try {
                const s = await api.getChatSpending(sessionId, startOfLocalDay(), model ?? null);
                if (request === revision.current) setSaved(s ? { session: sessionId, data: s } : null);
            } catch (err) {
                if (request === revision.current) log.chat.error(`Could not read cloud spending for session=${sessionId}`, err);
            }
        })();
    }, [sessionId, model]);

    useEffect(() => {
        load();
        window.addEventListener('focus', load);
        return () => {
            ++revision.current;
            window.removeEventListener('focus', load);
        };
    }, [load]);
    const wasBusy = useRef(busy);
    useEffect(() => {
        const ended = wasBusy.current && !busy;
        wasBusy.current = busy;
        if (ended) load();
    }, [busy, load]);
    // Opening re-reads, so a chat left open past midnight starts a new "today".
    useEffect(() => { if (open) load(); }, [open, load]);

    // The measured model can differ from a hybrid chat's selection. A
    // priced frame is self-contained, even if saved spending is unavailable.
    const current = busy && live?.usd != null && Number.isFinite(live.usd) && live.usd >= 0
        ? formatUsd(live.usd, 4) : null;
    const spend = saved?.session === sessionId && saved.data.model === (model ?? null) && saved.data.paid
        ? saved.data : null;
    if (!current && !spend) return null;
    const chat = spend?.chat;
    const today = spend?.today;
    const digits = usdDigits(chat?.usd ?? 0, today?.usd ?? 0);
    // A completed answer can also contain a call whose usage never arrived.
    const floor = (s: { usd: number; unpriced_answers: number }) =>
        s.unpriced_answers > 0 ? minimumUsd(s.usd, digits) : formatUsd(s.usd, digits);
    const excluded = chat && today && chat.unpriced_answers + today.unpriced_answers > 0;
    const savedLabel = chat && today ? t('spend.aria', { chat: floor(chat), today: floor(today) }) : undefined;
    const answers = chat ? [...chat.items].reverse() : [];
    const at = (iso: string) => new Date(iso).toLocaleTimeString(dateLocale(t), { hour: 'numeric', minute: '2-digit' });

    return (
        <div className="composer-chip-wrap spend-meter-wrap">
            <button
                ref={anchor}
                type="button"
                className="context-meter spend-meter"
                onClick={() => setOpen((v) => !v)}
                aria-expanded={open}
                aria-label={current ? t('spend.live', { cost: current }) : savedLabel}
                title={current ? t('spend.liveNote') : t(excluded ? 'spend.titleExcluded' : 'spend.title')}
            >
                {current ? <span>{t.bare('spend.live', { cost: current })}</span> : chat && today && <>
                    <bdi dir="ltr">{floor(chat)}</bdi>
                    <span className="spend-meter-today">
                        · {t.bare('spend.today')} <bdi dir="ltr">{floor(today)}</bdi>
                    </span>
                </>}
            </button>
            <Popover open={open} onClose={close} anchor={anchor} label={t('spend.window')} align="end">
                <div className="context-meter-panel spend-meter-panel">
                    {current && <>
                        <strong>{t('spend.live', { cost: current })}</strong>
                        {live?.input_tokens != null && live.cached_tokens != null && live.output_tokens != null && (
                            <p className="context-meter-note">{t('spend.liveTokens', {
                                input: formatTokens(live.input_tokens), cached: formatTokens(live.cached_tokens),
                                output: formatTokens(live.output_tokens),
                            })}</p>
                        )}
                        <p className="context-meter-note">{t('spend.liveNote')}</p>
                    </>}
                    {chat && today && <>
                        <dl className="context-meter-rows">
                            <div className="context-meter-row">
                                <dt>{t('spend.thisChat')}</dt>
                                <dd><bdi dir="ltr">{floor(chat)}</bdi></dd>
                            </div>
                            <div className="context-meter-row">
                                <dt>{t.plural('spend.todayChats', today.chats)}</dt>
                                <dd><bdi dir="ltr">{floor(today)}</bdi></dd>
                            </div>
                        </dl>
                        {excluded && (
                            <p className="context-meter-note spend-meter-excluded" role="note">
                                {t('spend.excluded', { chat: chat.unpriced_answers, today: today.unpriced_answers })}
                            </p>
                        )}
                        {answers.length > 0 && (
                            <>
                                <div className="spend-meter-heading">{t('spend.perAnswer')}</div>
                                <dl className="context-meter-rows spend-meter-answers">
                                    {answers.map((a) => (
                                        <div key={a.message_id} className="context-meter-row">
                                            <dt><bdi dir="ltr">{at(a.created_at)}</bdi></dt>
                                            <dd>
                                                {(a.kind === 'estimate' || a.kind === 'partial') && a.usd != null
                                                    ? <bdi dir="ltr">{a.kind === 'partial' ? minimumUsd(a.usd) : formatUsd(a.usd)}</bdi>
                                                    : <span className="spend-meter-unknown">{t(a.kind === 'unreported' ? 'ctx.costUnreported' : 'ctx.unknown')}</span>}
                                            </dd>
                                        </div>
                                    ))}
                                </dl>
                            </>
                        )}
                        <p className="context-meter-note">{t('spend.note')}</p>
                    </>}
                    <button
                        type="button"
                        className="context-meter-details"
                        onClick={() => { setOpen(false); openSettings('model'); }}
                    >
                        {t('spend.month')}
                    </button>
                </div>
            </Popover>
        </div>
    );
}
