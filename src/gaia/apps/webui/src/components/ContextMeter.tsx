// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from 'react';
import { AlertTriangle, X } from 'lucide-react';
import { Popover } from './Popover';
import { ContextPanel } from './ContextPanel';
import { pluralKey } from '../i18n/registry';
import { useT } from '../i18n/useT';
import { formatTokens } from '../utils/format';
import { formatWindow } from './modelMeta';
import * as api from '../services/api';
import { log } from '../utils/logger';
import type { ContextUsage } from '../types';
import './ContextMeter.css';

const PARTS = [
    { key: 'system', label: 'ctx.meter.part.system' },
    { key: 'tools', label: 'ctx.meter.part.tools' },
    { key: 'documents', label: 'ctx.meter.part.documents' },
    { key: 'history', label: 'ctx.meter.part.history' },
    { key: 'query', label: 'ctx.meter.part.query' },
    { key: 'thinking', label: 'ctx.meter.part.thinking' },
    { key: 'other', label: 'ctx.meter.part.other' },
] as const;

/** Parts listed only when they hold something. */
const SHOWN_WHEN_USED: ReadonlySet<string> = new Set(['query', 'thinking', 'other']);

interface ContextMeterProps {
    usage: ContextUsage | null;
    /** With a session, the popover links to the full Context & performance panel. */
    sessionId?: string;
    busy?: boolean;
    onUsage?: (usage: ContextUsage) => void;
    /** Show the details somewhere else (the session panel) instead of a sheet. */
    onDetails?: () => void;
}

/** How full the model's context window is, with a breakdown on click. */
export function ContextMeter({ usage, sessionId, busy = false, onUsage, onDetails }: ContextMeterProps) {
    const t = useT();
    const anchor = useRef<HTMLButtonElement>(null);
    const [open, setOpen] = useState(false);
    const [details, setDetails] = useState(false);
    const panel = details && sessionId
        ? <ContextPanel sessionId={sessionId} busy={busy} onUsage={onUsage} live={usage} onClose={() => setDetails(false)} />
        : null;
    if (!usage) return null;
    const pct = Math.min(100, Math.round((usage.used / usage.window) * 100));
    const start = busy ? usage.live?.start_tokens : undefined;
    const warn = usage.at_risk.length > 0;
    const free = Math.max(0, usage.window - usage.used - usage.reply_reserve);
    // The meter fills against GAIA's admitted window, which can be far below a cloud model's own.
    const modelWindow = usage.model_window != null && usage.model_window > usage.window ? usage.model_window : null;
    const cap = modelWindow ? { gaia: formatWindow(usage.window), model: formatWindow(modelWindow) } : null;
    // A new chat already reads 16-36%: say that most of it is GAIA's own set-up, not the user's doing.
    const setup = usage.system + usage.tools;
    const mostlySetup = usage.used > 0 && setup / usage.used >= 0.6;
    const setupNote = mostlySetup
        ? t('ctx.meter.mostlySetup', { setup: formatTokens(setup), chat: formatTokens(usage.history + usage.query + usage.documents) })
        : null;
    return (
        <div className="composer-chip-wrap context-meter-wrap">
            <button
                ref={anchor}
                type="button"
                className={`context-meter${warn ? ' is-warning' : ''}`}
                onClick={() => setOpen((v) => !v)}
                aria-expanded={open}
                aria-label={t.compose((say) => {
                    const fill = say('ctx.meter.aria', { pct, used: formatTokens(usage.used), window: formatWindow(usage.window) });
                    const label = cap ? `${fill} (${say('ctx.meter.capNote', cap)})` : fill;
                    return start == null ? label : `${label} · ${say('ctx.meter.start', { start: formatTokens(start) })}`;
                })}
                title={[cap ? t('ctx.meter.titleCapped', cap) : t('ctx.meter.title'), setupNote].filter(Boolean).join('\n')}
            >
                <span className="context-meter-word">{t('ctx.meter.word')}</span>
                {start != null && (
                    <bdi className="context-meter-live" dir="ltr">
                        {formatTokens(start)} → {formatTokens(usage.used)}
                    </bdi>
                )}
                <span className="context-meter-bar" aria-hidden="true"><span style={{ width: `${pct}%` }} /></span>
                <span className="context-meter-label"><bdi dir="ltr">{pct}%</bdi></span>
            </button>
            <Popover open={open} onClose={() => setOpen(false)} anchor={anchor} label={t('ctx.meter.window')} align="end">
                <div className="context-meter-panel">
                    <div className="context-meter-head">
                        <strong><bdi dir="ltr">{formatTokens(usage.used)}</bdi></strong> {t.bare('ctx.of')} <bdi dir="ltr">{formatWindow(usage.window)}</bdi> {t.bare('ctx.tokensWord')}
                        {cap && (
                            <span className="context-meter-cap" title={t('ctx.windowTitle')}>
                                {' · '}{t.bare('ctx.gaiaUses')} <bdi dir="ltr">{cap.gaia}</bdi>
                                {' '}{t.bare('ctx.ofModel')} <bdi dir="ltr">{cap.model}</bdi>
                            </span>
                        )}
                    </div>
                    {setupNote && <p className="context-meter-note is-setup">{setupNote}</p>}
                    <div className="context-meter-stack" aria-hidden="true">
                        {PARTS.map(({ key }) => (
                            <span key={key} className={`part-${key}`} style={{ width: `${((usage[key] ?? 0) / usage.window) * 100}%` }} />
                        ))}
                    </div>
                    <dl className="context-meter-rows">
                        {PARTS.filter(({ key }) => !SHOWN_WHEN_USED.has(key) || (usage[key] ?? 0) > 0).map(({ key, label }) => (
                            <div key={key} className="context-meter-row">
                                <dt><span className={`swatch part-${key}`} aria-hidden="true" />{t(label)}</dt>
                                <dd><bdi dir="ltr">{formatTokens(usage[key] ?? 0)}</bdi></dd>
                            </div>
                        ))}
                        <div className="context-meter-row is-quiet">
                            <dt>{t('ctx.meter.reserve')}</dt>
                            <dd><bdi dir="ltr">{formatTokens(usage.reply_reserve)}</bdi></dd>
                        </div>
                        <div className="context-meter-row is-quiet">
                            <dt>{t('ctx.freeRow')}</dt>
                            <dd><bdi dir="ltr">{formatTokens(free)}</bdi></dd>
                        </div>
                    </dl>
                    <p className="context-meter-note">
                        {t.compose((say) => [
                            say(pluralKey('ctx.meter.inView', usage.turns_in_view), { n: usage.turns_in_view }),
                            usage.turns_summarized ? say(pluralKey('ctx.meter.summarized', usage.turns_summarized), { n: usage.turns_summarized }) : '',
                            usage.turns_hidden > 0 ? say(pluralKey('ctx.meter.hidden', usage.turns_hidden), { n: usage.turns_hidden }) : '',
                            '. ',
                            say(usage.measured?.source === 'provider' ? 'ctx.meter.measuredProvider'
                                : usage.measured ? 'ctx.meter.measured' : usage.tokenizer?.exact ? 'ctx.meter.exact' : 'ctx.meter.estimates'),
                            ' ',
                            say('ctx.meter.saved'),
                        ].join(''))}
                    </p>
                    {sessionId && (
                        <div className="context-meter-links">
                            <button
                                type="button"
                                className="context-meter-details"
                                onClick={() => {
                                    setOpen(false);
                                    if (onDetails) onDetails();
                                    else setDetails(true);
                                }}
                            >
                                {t('ctx.meter.details')}
                            </button>
                            {/* The size control sits at the top of the session panel's context section. */}
                            {onDetails && (
                                <button
                                    type="button"
                                    className="context-meter-details"
                                    onClick={() => {
                                        setOpen(false);
                                        onDetails();
                                    }}
                                >
                                    {t('ctx.meter.changeSize')}
                                </button>
                            )}
                        </div>
                    )}
                </div>
            </Popover>
            {panel}
        </div>
    );
}

/**
 * One line above the composer when older turns are about to leave the model's
 * view; details on request. Where the chat summarizes, it says they fold into
 * the summary instead.
 */
export function ContextWarning({ usage, sessionId }: { usage: ContextUsage | null; sessionId: string }) {
    const t = useT();
    const [open, setOpen] = useState(false);
    // Dismissed for these turns only; another turn coming up to the edge shows it again.
    const [dismissed, setDismissed] = useState<string | null>(null);
    const [summarized, setSummarized] = useState(false);
    const key = usage && usage.at_risk.length > 0 ? usage.at_risk.join('\n') : null;

    // The same check the session panel's size picker uses.
    useEffect(() => {
        setSummarized(false);
        if (key == null) return;
        let stale = false;
        Promise.resolve(api.getContextFit(sessionId))
            .then((fit) => { if (!stale) setSummarized(fit?.summaries?.available === true); })
            .catch((err) => log.chat.error(`Could not read whether session=${sessionId} summarizes; the warning says turns drop`, err));
        return () => { stale = true; };
    }, [sessionId, key]);

    if (!usage || key == null || dismissed === key) return null;
    const n = usage.at_risk.length;
    return (
        <div className="context-warning" role="status">
            <AlertTriangle size={13} aria-hidden="true" />
            <div className="context-warning-body">
                <span>{summarized ? t('ctx.warning.shortSummarized') : t('ctx.warning.short')}</span>{' '}
                <button type="button" className="link-btn" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
                    {open ? t('ctx.warning.hideDetails') : t('ctx.warning.details')}
                </button>
                {open && (
                    <p className="context-warning-details">
                        {summarized ? t.plural('ctx.meter.warningSummarized', n) : t.plural('ctx.meter.warning', n)}{' '}
                        {usage.at_risk.map((q, i) => (
                            <span key={i}>{i > 0 && ', '}<q>{q}</q></span>
                        ))}
                        {'. '}{t('ctx.meter.warningSaved')}
                    </p>
                )}
            </div>
            <button
                type="button"
                className="btn-icon-sm context-warning-close"
                onClick={() => { setDismissed(key); setOpen(false); }}
                aria-label={t('ctx.warning.dismiss')}
                title={t('ctx.warning.dismiss')}
            >
                <X size={12} aria-hidden="true" />
            </button>
        </div>
    );
}
