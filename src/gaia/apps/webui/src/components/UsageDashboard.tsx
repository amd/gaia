// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The Usage panel: answers, tokens, speed and cost, on this PC and in the cloud. */

import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { X } from 'lucide-react';
import { useEscapeToClose } from '../hooks/useEscapeToClose';
import { dateLocale, useT, type Translate } from '../i18n/useT';
import * as api from '../services/api';
import { readPref, useChatStore, writePref } from '../stores/chatStore';
import { displayModelName } from '../stores/modelStore';
import type { RateCard, UsageReport, UsageSpeedSeries, UsageTimeSplit, UsageTokens } from '../types';
import { formatTokens, formatUsd, minimumUsd } from '../utils/format';
import { log } from '../utils/logger';
import './UsageDashboard.css';

/** The cloud model local work is priced as; empty until the person picks one. */
const PRICE_KEY = 'gaia-usage-price-as';

export const WINDOWS = [7, 30, 90] as const;

export interface Savings {
    fresh: number;
    reused: number;
    written: number;
    usd: number;
}

/**
 * What this PC's answers would have cost at *card*, billed the way a cloud
 * provider bills: new prompt text at the input price, re-sent context at the
 * cached price, the answer at the output price. Input whose reuse wasn't
 * reported is priced as reused, so the figure is then a floor.
 */
export function localSavings(tokens: UsageTokens, card: RateCard): Savings {
    const reused = tokens.tokens_cached + tokens.tokens_reuse_unknown;
    const fresh = Math.max(0, tokens.tokens_in - reused);
    const written = tokens.tokens_out;
    return { fresh, reused, written, usd: (fresh * card.input + reused * card.cached + written * card.output) / 1e6 };
}

/** The next round step at or above *v*, for a chart's top. */
export function niceMax(v: number): number {
    if (v <= 0) return 1;
    const decade = 10 ** Math.floor(Math.log10(v));
    return [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].map((m) => m * decade).find((x) => x >= v)!;
}

/** Runs of consecutive dates, for one shaded band per slower stretch. */
export function runs(dates: string[], all: string[]): string[][] {
    const out: string[][] = [];
    for (const date of all) {
        if (!dates.includes(date)) continue;
        const last = out[out.length - 1];
        const prev = last?.[last.length - 1];
        if (prev && all.indexOf(date) === all.indexOf(prev) + 1) last.push(date);
        else out.push([date]);
    }
    return out;
}

/**
 * Which centred labels of width *width* fit left to right between *from* and *to*
 * without touching each other: the indices of those to draw.
 */
export function spacedLabels(centres: number[], width: number, from: number, to: number, gap = 4): number[] {
    const keep: number[] = [];
    let edge = from;
    centres.forEach((c, i) => {
        if (c - width / 2 < edge + gap || c + width / 2 > to) return;
        keep.push(i);
        edge = c + width / 2;
    });
    return keep;
}

function dayLabel(t: Translate, iso: string): string {
    return new Date(`${iso}T00:00:00`).toLocaleDateString(dateLocale(t), { month: 'short', day: 'numeric' });
}

// An option is plain text, so the price pair needs an isolate of its own to read left to right in Arabic.
const LRI = '\u2066';
const PDI = '\u2069';

const SERIES_TONES = ['cyan', 'green', 'blue', 'purple'] as const;

/** Rounding 1999 up to 2K would overstate a confirmed minimum. */
function tokenCount(t: Translate, value: number, missing: number): string {
    if (!missing) return formatTokens(value);
    return value ? `≥ ${value.toLocaleString(dateLocale(t))}` : '–';
}

function savingsAmount(tokens: UsageTokens, usd: number): string {
    return tokens.uncounted || tokens.tokens_reuse_unknown ? minimumUsd(usd) : formatUsd(usd);
}

function TokensChart({ report, t }: { report: UsageReport; t: Translate }) {
    const W = 720, H = 210, L = 48, B = 24, T = 10, R = 8;
    const days = report.by_day;
    const totals = days.map((d) => ({
        date: d.date,
        local: d.local.tokens_in + d.local.tokens_out,
        cloud: d.cloud.tokens_in + d.cloud.tokens_out,
    }));
    const top = niceMax(Math.max(...totals.map((d) => d.local + d.cloud), 0));
    const y = (v: number) => H - B - (v / top) * (H - B - T);
    const slot = (W - L - R) / days.length;
    const bar = Math.max(2, slot * 0.68);
    const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => top * f);
    const labelled = [0, Math.floor((days.length - 1) / 2), days.length - 1];
    return (
        <svg className="usage-chart is-wide" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={t('usage.tokensPerDay')}>
            {ticks.map((v) => (
                <g key={v}>
                    <line className="usage-grid" x1={L} x2={W - R} y1={y(v)} y2={y(v)} />
                    <text className="usage-ytick" x={L - 6} y={y(v) + 3} textAnchor="end">{formatTokens(v)}</text>
                </g>
            ))}
            {totals.map((d, i) => {
                const x = L + i * slot + (slot - bar) / 2;
                return (
                    <g key={d.date}>
                        <title>{`${dayLabel(t, d.date)}: ${tokenCount(t, d.local, days[i].local.uncounted)} · ${tokenCount(t, d.cloud, days[i].cloud.uncounted)}`}</title>
                        {d.local > 0 && <rect className="usage-bar-local" x={x} y={y(d.local)} width={bar} height={H - B - y(d.local)} rx={1} />}
                        {d.cloud > 0 && <rect className="usage-bar-cloud" x={x} y={y(d.local + d.cloud)} width={bar} height={y(d.local) - y(d.local + d.cloud)} rx={1} />}
                    </g>
                );
            })}
            {labelled.map((i, n) => (
                <text key={i} x={L + i * slot + slot / 2} y={H - 7} textAnchor={n === 0 ? 'start' : n === 2 ? 'end' : 'middle'}>
                    {dayLabel(t, days[i].date)}
                </text>
            ))}
            <line className="usage-axis" x1={L} x2={W - R} y1={H - B} y2={H - B} />
        </svg>
    );
}

/** *wide* when it has the row to itself: a wider drawing, so its labels keep their size. */
function SpeedChart({ report, series, wide, t }: { report: UsageReport; series: UsageSpeedSeries[]; wide: boolean; t: Translate }) {
    const W = wide ? 720 : 420, H = 200, L = 36, B = 24, T = 18, R = 10;
    const dates = report.by_day.map((d) => d.date);
    const top = niceMax(Math.max(...series.flatMap((s) => s.days.map((p) => p.tokens_per_second)), 0) * 1.1);
    const x = (date: string) => L + (dates.length === 1 ? 0 : dates.indexOf(date) / (dates.length - 1)) * (W - L - R);
    const y = (v: number) => H - B - (v / top) * (H - B - T);
    const slower = [...new Set(series.flatMap((s) => s.days.filter((p) => p.slower).map((p) => p.date)))];
    const band = Math.max(6, (W - L - R) / Math.max(1, dates.length - 1));
    const bands = runs(slower, dates).map((run) => ({
        key: run[0],
        x0: x(run[0]) - band / 2,
        x1: x(run[run.length - 1]) + band / 2,
    }));
    // Close stretches on a long range would stack their labels, and one at the start would cover the unit.
    const glyph = 5.6;
    const unitEnd = L + t('usage.rateUnit').length * glyph;
    const labelled = new Set(spacedLabels(bands.map((b) => (b.x0 + b.x1) / 2), t('usage.speed.slower').length * glyph, unitEnd, W));
    return (
        <svg className={`usage-chart${wide ? ' is-wide' : ''}`} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={t('usage.speed')}>
            {[0, 0.5, 1].map((f) => (
                <g key={f}>
                    <line className="usage-grid" x1={L} x2={W - R} y1={y(top * f)} y2={y(top * f)} />
                    <text x={L - 6} y={y(top * f) + 3} textAnchor="end">{Math.round(top * f)}</text>
                </g>
            ))}
            {bands.map(({ key, x0, x1 }, i) => (
                <g key={key}>
                    <rect className="usage-slower" x={x0} y={T} width={x1 - x0} height={H - B - T}>
                        <title>{t('usage.speed.slower')}</title>
                    </rect>
                    {labelled.has(i) && <text className="usage-slower-label" x={(x0 + x1) / 2} y={T - 5} textAnchor="middle">{t('usage.speed.slower')}</text>}
                </g>
            ))}
            {series.map((s, i) => {
                const tone = SERIES_TONES[i % SERIES_TONES.length];
                // Days without answers break the line rather than bridging the gap.
                const segments: string[] = [];
                let pen = '';
                dates.forEach((date) => {
                    const p = s.days.find((d) => d.date === date);
                    if (!p) { if (pen) segments.push(pen); pen = ''; return; }
                    pen += `${pen ? 'L' : 'M'}${x(date).toFixed(1)} ${y(p.tokens_per_second).toFixed(1)} `;
                });
                if (pen) segments.push(pen);
                return (
                    <g key={s.model} className={`usage-series tone-${tone}`}>
                        {segments.map((d) => <path key={d} d={d} />)}
                        {s.days.map((p) => (
                            <circle key={p.date} cx={x(p.date)} cy={y(p.tokens_per_second)} r={2.4}>
                                <title>{`${dayLabel(t, p.date)}: ${t('usage.rate', { n: p.tokens_per_second.toFixed(1) })}`}</title>
                            </circle>
                        ))}
                    </g>
                );
            })}
            <text className="usage-unit" x={L} y={10}>{t('usage.rateUnit')}</text>
            <text x={L} y={H - 7}>{dayLabel(t, dates[0])}</text>
            <text x={W - R} y={H - 7} textAnchor="end">{dayLabel(t, dates[dates.length - 1])}</text>
            <line className="usage-axis" x1={L} x2={W - R} y1={H - B} y2={H - B} />
        </svg>
    );
}

const PARTS = ['loading', 'model', 'tools', 'other'] as const;

function TimeSplit({ models, t }: { models: Array<{ label: string; time: UsageTimeSplit }>; t: Translate }) {
    const total = (s: UsageTimeSplit) => PARTS.reduce((sum, k) => sum + (s[k] ?? 0), 0);
    const timed = models.filter((m) => m.time.answers > 0);
    const longest = Math.max(...timed.map((m) => total(m.time)), 0.001);
    return (
        <div className="usage-split">
            {timed.map((m) => {
                const sum = total(m.time);
                return (
                    <div key={m.label} className="usage-split-row">
                        <span className="usage-split-name"><bdi>{m.label}</bdi></span>
                        <span className="usage-split-bar" style={{ width: `${(sum / longest) * 100}%` }}>
                            {PARTS.map((k) => (m.time[k] ?? 0) > 0 && (
                                <span key={k} className={`usage-part-${k}`} style={{ width: `${((m.time[k] ?? 0) / sum) * 100}%` }} title={`${t(`usage.time.${k}`)}: ${(m.time[k] ?? 0).toFixed(1)} s`} />
                            ))}
                        </span>
                        <bdi dir="ltr" className="usage-split-total">{sum.toFixed(1)} s</bdi>
                    </div>
                );
            })}
        </div>
    );
}

function Info({ text, label }: { text: string; label: string }) {
    const id = useId();
    return (
        <button type="button" className="usage-info" aria-label={label} aria-describedby={id}>
            i<span className="usage-tip" role="tooltip" id={id}>{text}</span>
        </button>
    );
}

export function UsageDashboard() {
    const t = useT();
    const close = useChatStore((s) => s.setShowUsageDashboard);
    const [days, setDays] = useState<(typeof WINDOWS)[number]>(30);
    const [report, setReport] = useState<UsageReport | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [cardId, setCardId] = useState(() => readPref(PRICE_KEY, ''));
    const [confirmClear, setConfirmClear] = useState(false);
    const [clearing, setClearing] = useState(false);
    const [clearError, setClearError] = useState<string | null>(null);
    // Only the newest request may land, so a slow one never shows another range's numbers.
    const latest = useRef(0);

    useEscapeToClose(true, () => { if (confirmClear) setConfirmClear(false); else close(false); });

    const load = useCallback(() => {
        const request = ++latest.current;
        setError(null);
        api.getUsage(days)
            .then((r) => { if (request === latest.current) setReport(r); })
            .catch((err) => {
                if (request !== latest.current) return;
                log.ui.error(`Could not read usage for ${days} days`, err);
                setError(err instanceof Error ? err.message : String(err));
            });
    }, [days]);
    useEffect(() => {
        load();
        return () => { latest.current++; };
    }, [load]);

    const card = useMemo(() => report?.rate_cards.find((c) => c.model === cardId) ?? null, [report, cardId]);
    const priceAs = (model: string) => {
        setCardId(model);
        writePref(PRICE_KEY, model);
    };

    const clearHistory = async () => {
        setClearing(true);
        setClearError(null);
        try {
            await api.clearUsage();
            setConfirmClear(false);
            load();
        } catch (err) {
            log.ui.error('Could not clear the usage history', err);
            setClearError(err instanceof Error ? err.message : String(err));
        } finally {
            setClearing(false);
        }
    };

    const totals = report?.totals;
    const answers = totals ? totals.local.answers + totals.cloud.answers : 0;
    const saved = totals && card ? localSavings(totals.local, card) : null;
    // No dollars anywhere on the page until some work was paid for, or the person asks for a price.
    const money = !!card || (!!totals && (totals.cloud.usd > 0 || totals.cloud.unpriced > 0));
    const localTokens = totals ? totals.local.tokens_in + totals.local.tokens_out : 0;
    const allTokens = totals ? localTokens + totals.cloud.tokens_in + totals.cloud.tokens_out : 0;
    const missing = totals ? totals.local.uncounted + totals.cloud.uncounted : 0;
    const uncounted = totals && totals.local.uncounted > 0
        ? <p className="usage-note">{t.plural('usage.saved.uncounted', totals.local.uncounted)}</p>
        : null;
    const modelLabel = (m: string | null) => (m ? displayModelName(m) : t('resources.theModel'));

    return (
        <div className="usage-page">
            <header className="usage-header">
                <div className="usage-header-left">
                    <h1>{t('usage.title')}</h1>
                    <span className="usage-private">{t('usage.staysHere')}</span>
                </div>
                <button type="button" className="btn-icon-sm" onClick={() => close(false)} aria-label={t('usage.close')} title={t('usage.close')}>
                    <X size={16} aria-hidden="true" />
                </button>
            </header>
            <div className="usage-body">
                <div className="usage-inner">
                    <div className="usage-controls">
                        <div className="usage-seg" role="radiogroup" aria-label={t('usage.range')}>
                            {WINDOWS.map((n) => (
                                <button key={n} type="button" role="radio" aria-checked={days === n} className={days === n ? 'is-on' : undefined} onClick={() => setDays(n)}>
                                    {t('usage.days', { n })}
                                </button>
                            ))}
                        </div>
                        {report && report.rate_cards.length > 0 && (
                            <label className="usage-price-pick">
                                <span>{t('usage.priceAs')}</span>
                                <select value={card?.model ?? ''} onChange={(e) => priceAs(e.target.value)}>
                                    <option value="">{t.bare('usage.noPrice')}</option>
                                    {report.rate_cards.map((c, i) => (
                                        <option key={c.model} value={c.model}>
                                            {/* An option shows plain text, so no English gloss beside the translation. */}
                                            {i === 0 ? t.bare('usage.lowest', { model: c.model }) : c.model}{money && ` · ${LRI}$${c.input.toFixed(2)} / $${c.output.toFixed(2)}${PDI}`}
                                        </option>
                                    ))}
                                </select>
                            </label>
                        )}
                    </div>

                    {error ? (
                        <div className="usage-error" role="alert">
                            <p>{t('usage.error', { reason: error })}</p>
                            <button type="button" className="btn-secondary" onClick={() => load()}>{t('usage.retry')}</button>
                        </div>
                    ) : !report ? (
                        <p className="usage-note" role="status">{t('usage.loading')}</p>
                    ) : answers === 0 ? (
                        <p className="usage-empty">{t('usage.empty', { n: days })}</p>
                    ) : (
                        <>
                            <div className={`usage-kpis${money ? '' : ' is-unpriced'}`}>
                                <div className="usage-kpi">
                                    <span className="usage-kpi-label">{t('usage.kpi.answers')}</span>
                                    <bdi dir="ltr" className="usage-kpi-value">{answers.toLocaleString(dateLocale(t))}</bdi>
                                    <span className="usage-kpi-sub">{t('usage.kpi.answersSub', { pct: Math.round((totals!.local.answers / answers) * 100) })}</span>
                                </div>
                                <div className="usage-kpi">
                                    <span className="usage-kpi-label">{t('usage.kpi.tokens')}</span>
                                    <bdi dir="ltr" className="usage-kpi-value">
                                        {tokenCount(t, allTokens, missing)}
                                    </bdi>
                                    <span className="usage-kpi-sub">
                                        {t('usage.kpi.tokensSub', {
                                            read: tokenCount(t, totals!.local.tokens_in + totals!.cloud.tokens_in, missing),
                                            written: tokenCount(t, totals!.local.tokens_out + totals!.cloud.tokens_out, missing),
                                        })}
                                    </span>
                                </div>
                                {money && <div className="usage-kpi">
                                    <span className="usage-kpi-label">{t('usage.kpi.cloud')}</span>
                                    <bdi dir="ltr" className="usage-kpi-value">{totals!.cloud.unpriced > 0 ? minimumUsd(totals!.cloud.usd) : formatUsd(totals!.cloud.usd)}</bdi>
                                    <span className="usage-kpi-sub">
                                        {t.plural('usage.kpi.cloudSub', totals!.cloud.answers)}
                                        {totals!.cloud.unpriced > 0 && ` · ${t.plural('usage.kpi.cloudUnpriced', totals!.cloud.unpriced)}`}
                                    </span>
                                </div>}
                                {saved && card ? (
                                    <div className="usage-kpi is-saved">
                                        <span className="usage-kpi-label">{t('usage.kpi.saved')}</span>
                                        <bdi dir="ltr" className="usage-kpi-value">{savingsAmount(totals!.local, saved.usd)}</bdi>
                                        <span className="usage-kpi-sub">{t('usage.kpi.savedSub', { model: card.model })}</span>
                                    </div>
                                ) : (
                                    <div className="usage-kpi">
                                        <span className="usage-kpi-label">{t('usage.kpi.localTokens')}</span>
                                        <bdi dir="ltr" className="usage-kpi-value">{tokenCount(t, localTokens, totals!.local.uncounted)}</bdi>
                                        {!missing && <span className="usage-kpi-sub">{t('usage.kpi.localTokensSub', { pct: allTokens ? Math.round((localTokens / allTokens) * 100) : 0 })}</span>}
                                    </div>
                                )}
                            </div>
                            {!saved && uncounted}

                            <section className="usage-panel" aria-labelledby="usage-tokens">
                                <div className="usage-panel-head">
                                    <h2 id="usage-tokens">{t('usage.tokensPerDay')}</h2>
                                    <div className="usage-legend">
                                        <span><span className="usage-dot usage-bar-local" />{t('usage.legend.local')}</span>
                                        <span><span className="usage-dot usage-bar-cloud" />{t('usage.legend.cloud')}</span>
                                    </div>
                                </div>
                                <TokensChart report={report} t={t} />
                            </section>

                            <section className="usage-panel" aria-labelledby="usage-time">
                                <div className="usage-panel-head">
                                    <h2 id="usage-time">{t('usage.time')}<Info text={t('usage.time.tip')} label={t('usage.time')} /></h2>
                                    <div className="usage-legend">
                                        {/* "GAIA" is a name in every language. */}
                                        {PARTS.map((k) => <span key={k}><span className={`usage-dot usage-part-${k}`} /><bdi>{t(`usage.time.${k}`)}</bdi></span>)}
                                    </div>
                                </div>
                                <TimeSplit models={report.models.map((m) => ({ label: `${modelLabel(m.model)} · ${t(m.local ? 'usage.table.thisPc' : 'usage.table.cloud')}`, time: m.time }))} t={t} />
                            </section>

                            <div className={saved ? 'usage-two' : undefined}>
                                <section className="usage-panel" aria-labelledby="usage-speed">
                                    <div className="usage-panel-head">
                                        <h2 id="usage-speed">{t('usage.speed')}<Info text={t('usage.speed.tip')} label={t('usage.speed')} /></h2>
                                        <div className="usage-legend">
                                            {report.speed_by_day.map((s, i) => (
                                                <span key={s.model}>
                                                    <span className={`usage-dot tone-${SERIES_TONES[i % SERIES_TONES.length]}`} />
                                                    <bdi>{modelLabel(s.model)}</bdi> · {t(`usage.speed.band.${s.prompt_band}`)}
                                                </span>
                                            ))}
                                        </div>
                                    </div>
                                    {report.speed_by_day.length > 0
                                        ? <SpeedChart report={report} series={report.speed_by_day} wide={!saved} t={t} />
                                        : <p className="usage-note">{t('usage.speed.none')}</p>}
                                </section>
                                {saved && card && <section className="usage-panel" aria-labelledby="usage-saved">
                                    <div className="usage-panel-head">
                                        <h2 id="usage-saved">{t('usage.saved')}<Info text={t('usage.saved.tip', { source: report.price_source })} label={t('usage.saved')} /></h2>
                                    </div>
                                        <dl className="usage-math">
                                            {([
                                                ['usage.saved.new', saved.fresh, card.input],
                                                ['usage.saved.reused', saved.reused, card.cached],
                                                ['usage.saved.written', saved.written, card.output],
                                            ] as const).map(([key, tokens, price]) => (
                                                <div key={key}>
                                                    <dt>{t(key)}</dt>
                                                    <dd><bdi dir="ltr">{`${formatTokens(tokens)} × $${price.toFixed(price < 0.01 ? 3 : 2)}/M = ${formatUsd((tokens * price) / 1e6)}`}</bdi></dd>
                                                </div>
                                            ))}
                                            <div className="usage-math-total">
                                                <dt>{t('usage.saved.total')}</dt>
                                                <dd><bdi dir="ltr">{savingsAmount(totals!.local, saved.usd)}</bdi></dd>
                                            </div>
                                        </dl>
                                    {totals!.local.tokens_reuse_unknown > 0 && <p className="usage-note">{t('usage.saved.reuseUnknown')}</p>}
                                    {uncounted}
                                </section>}
                            </div>

                            <div className="usage-table-wrap">
                                <table className="usage-table">
                                    <thead>
                                        <tr>
                                            <th>{t('usage.table.model')}</th>
                                            <th>{t('usage.table.runsOn')}</th>
                                            <th className="num">{t('usage.table.answers')}</th>
                                            <th className="num">{t('usage.table.read')}</th>
                                            <th className="num">{t('usage.table.written')}</th>
                                            <th className="num">{t('usage.table.speed')}</th>
                                            <th className="num">{t('usage.table.first')}</th>
                                            {money && <th className="num">{t('usage.table.cost')}</th>}
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {report.models.map((m) => (
                                            <tr key={`${m.model}-${m.local}`}>
                                                <td><bdi>{modelLabel(m.model)}</bdi></td>
                                                <td>{t(m.local ? 'usage.table.thisPc' : 'usage.table.cloud')}</td>
                                                <td className="num"><bdi dir="ltr">{m.answers}</bdi></td>
                                                <td className="num"><bdi dir="ltr">{tokenCount(t, m.tokens_in, m.uncounted)}</bdi></td>
                                                <td className="num"><bdi dir="ltr">{tokenCount(t, m.tokens_out, m.uncounted)}</bdi></td>
                                                <td className="num"><bdi dir="ltr">{m.tokens_per_second != null ? t('usage.rate', { n: m.tokens_per_second.toFixed(1) }) : '–'}</bdi></td>
                                                <td className="num"><bdi dir="ltr">{m.first_token_seconds != null ? `${m.first_token_seconds.toFixed(1)} s` : '–'}</bdi></td>
                                                {money && <td className="num">
                                                    {m.local
                                                        ? card && t('usage.table.saved', { usd: savingsAmount(m, localSavings(m, card).usd) })
                                                        : m.unpriced === m.answers && !m.usd
                                                            ? null
                                                            : <bdi dir="ltr">{m.unpriced > 0 ? minimumUsd(m.usd ?? 0) : formatUsd(m.usd ?? 0)}</bdi>}
                                                </td>}
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                        </>
                    )}

                    {report && answers > 0 && (
                        <div className="usage-footer">
                            {confirmClear ? (
                                <div className="usage-confirm" role="group" aria-label={t('usage.clear')}>
                                    <span>{t('usage.clear.confirm')}</span>
                                    <button type="button" className="btn-secondary" disabled={clearing} onClick={() => void clearHistory()}>{t('usage.clear.yes')}</button>
                                    <button type="button" className="btn-secondary" disabled={clearing} onClick={() => { setConfirmClear(false); setClearError(null); }}>{t('usage.clear.cancel')}</button>
                                    {clearError && <p className="usage-clear-error" role="alert">{t('usage.clear.failed', { reason: clearError })}</p>}
                                </div>
                            ) : (
                                <button type="button" className="usage-link" onClick={() => setConfirmClear(true)}>{t('usage.clear')}</button>
                            )}
                        </div>
                    )}
                </div>
            </div>
        </div>
    );
}
