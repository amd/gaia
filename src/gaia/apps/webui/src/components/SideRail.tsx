// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The latest answer's sources, model, sites contacted and cost. */

import type { ReactNode } from 'react';
import { AlertTriangle, Building2, Cloud, ExternalLink, FileText, Globe } from 'lucide-react';
import { displayModelName, useModelNames } from '../stores/modelStore';
import { safeUrlTransform } from '../utils/markdown';
import type { Message, TurnSummary } from '../types';
import { pluralKey, type Say } from '../i18n/registry';
import { tEn, useT, type Translate } from '../i18n/useT';
import { minimumUsd } from '../utils/format';
import './SideRail.css';
import { GATEWAY_PROVIDER } from '../utils/providerText';
import { visibleName } from './CalendarApproval';

/** What the rail shows: the latest answer's summary, a turn in progress, or nothing. */
export type RailState = { kind: 'turn'; turn: Message } | { kind: 'busy' } | null;

export function railState(messages: Message[], busy: boolean): RailState {
    // A running turn never shows the previous answer's data as its own.
    if (busy) return messages.some((m) => m.turnSummary) ? { kind: 'busy' } : null;
    const last = messages[messages.length - 1];
    if (!last || last.role !== 'assistant' || !last.turnSummary) return null;
    return { kind: 'turn', turn: last };
}

/** Every internet tool this turn failed, so the answer has no live data. */
export function liveDataFailed(summary: TurnSummary): boolean {
    const attempted = summary.live_data?.attempted ?? 0;
    return attempted > 0 && (summary.live_data?.failed ?? 0) >= attempted;
}

function hostOf(url: string): string {
    try {
        return new URL(url).hostname.replace(/^www\./, '');
    } catch {
        return url;
    }
}

/** "pp. 5, 6, 8 · 6 passages", written once per language. */
function documentMeta(say: Say, pages: number[] | undefined, passages: number): string {
    const parts: string[] = [];
    if (pages && pages.length > 0) parts.push(say(pluralKey('rail.pages', pages.length), { list: pages.join(', ') }));
    parts.push(say(pluralKey('rail.passages', passages), { n: passages }));
    return parts.join(' · ');
}

/** The turn's cost, or null when GAIA doesn't know it, so no row is shown. */
function costText(summary: TurnSummary, t: Translate = tEn, stopped = false): string | null {
    const { cost } = summary;
    if (cost.kind === 'local') return t('rail.costLocal');
    if (cost.kind === 'no_reply') return t('rail.costNoReply');
    if (cost.kind === 'unreported') return t(stopped ? 'rail.costUnreportedStopped' : 'rail.costUnreported');
    if (cost.kind === 'partial' && typeof cost.usd === 'number') return minimumUsd(cost.usd);
    if (cost.kind === 'estimate' && typeof cost.usd === 'number') {
        const usd = cost.usd < 0.01 ? cost.usd.toFixed(4) : cost.usd.toFixed(2);
        // The "$" rides inside the value so the bidi isolate keeps it left of the digits in Arabic.
        return t('rail.costAbout', { usd: `$${usd}` });
    }
    return null;
}

interface ThisAnswerProps {
    messages: Message[];
    /** A turn is running, so the latest answer is not the one being written. */
    busy?: boolean;
}

/** The latest answer's sources and where its data went. */
export function ThisAnswer({ messages, busy = false }: ThisAnswerProps) {
    const t = useT();
    const state = railState(messages, busy);
    if (!state) return null;
    // A running turn shows nothing here: the previous answer's facts are not its own.
    const summary = state.kind === 'turn' ? state.turn.turnSummary ?? null : null;
    if (!summary) return null;
    const noLiveData = liveDataFailed(summary);
    return (
        <div className="side-rail-body">
            {noLiveData && (
                <div className="side-rail-warn" role="status">
                    <AlertTriangle size={14} aria-hidden="true" />
                    <div>
                        <strong>{t('rail.noLive')}</strong>
                        <span>{t('rail.noLiveWhy')}</span>
                    </div>
                </div>
            )}
            {summary && (summary.error ? (
                <p className="side-rail-error" role="alert">
                    {t('rail.error', { error: summary.error })}
                </p>
            ) : (
                <>
                    <SourcesSection summary={summary} />
                    <ThisTurnSection
                        summary={summary}
                        stopped={state.kind === 'turn' && !!state.turn.stopState}
                        alone={(summary.pages ?? []).length === 0 && (summary.documents ?? []).length === 0}
                    />
                </>
            ))}
        </div>
    );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
    // A plain label: the panel section around it is the one thing that collapses.
    return (
        <section className="side-rail-section">
            <h4 className="side-rail-section-head">{title}</h4>
            <div className="side-rail-section-body">{children}</div>
        </section>
    );
}

function SourcesSection({ summary }: { summary: TurnSummary }) {
    const t = useT();
    const pages = summary.pages ?? [];
    const documents = summary.documents ?? [];
    if (pages.length === 0 && documents.length === 0) return null;
    return (
        <Section title={t('rail.sources')}>
            <ul className="side-rail-list">
                {pages.map((p) => (
                    <li key={p.url} className="side-rail-item">
                        <Globe size={13} className="side-rail-item-icon" aria-hidden="true" />
                        <div className="side-rail-item-text">
                            <a href={safeUrlTransform(p.url) || undefined} target="_blank" rel="noopener noreferrer" className="side-rail-link" title={p.url}>
                                <span className="side-rail-link-text">{p.title || hostOf(p.url)}</span>
                                <ExternalLink size={10} aria-hidden="true" className="side-rail-link-icon" />
                            </a>
                            <span className="side-rail-meta">
                                {hostOf(p.url)}{p.kind === 'search_result' ? ` · ${t('rail.searchResult')}` : ''}
                            </span>
                        </div>
                    </li>
                ))}
                {documents.map((d) => {
                    const count = d.passages ?? 0;
                    return (
                        <li key={d.path} className="side-rail-item">
                            <FileText size={13} className="side-rail-item-icon" aria-hidden="true" />
                            <div className="side-rail-item-text">
                                <span className="side-rail-name" title={visibleName(d.name)} dir="ltr">{visibleName(d.name)}</span>
                                <span className="side-rail-meta">
                                    {t.compose((say) => documentMeta(say, d.pages, count))}
                                </span>
                            </div>
                        </li>
                    );
                })}
            </ul>
        </Section>
    );
}

/** Whether the turn left anything worth a line: a local turn with no sources or sites did not. */
export function turnHasDetails(summary: TurnSummary): boolean {
    return !!summary.error
        || liveDataFailed(summary)
        || (summary.pages ?? []).length > 0
        || (summary.documents ?? []).length > 0
        || (summary.sites ?? []).length > 0
        || summary.model?.remote !== false
        || summary.cost.kind !== 'local';
}

/** Where the turn's data went. Only what happened gets a row: no cost for a model on this PC, no sites when none were contacted. */
function ThisTurnSection({ summary, stopped, alone }: { summary: TurnSummary; stopped: boolean; alone: boolean }) {
    const t = useT();
    useModelNames();
    const { model } = summary;
    const sites = summary.sites ?? [];
    const usedDocs = (summary.documents ?? []).length > 0;
    const remote = model?.remote === true;
    const cost = summary.cost.kind !== 'local' ? costText(summary, t, stopped) : null;
    const priced = cost !== null;
    if (model && !remote && !usedDocs && sites.length === 0 && !priced) return null;
    const facts = (
        <dl className="side-rail-facts">
            {remote && (
                <>
                    <dt>{t('rail.model')}</dt>
                    <dd>
                        <span className="side-rail-where remote">
                            {model.provider === GATEWAY_PROVIDER ? (
                                <><Building2 size={12} aria-hidden="true" />{t('runMode.gateway')}</>
                            ) : (
                                <><Cloud size={12} aria-hidden="true" />{t('rail.cloudModel', { name: model.provider_name })}</>
                            )}
                        </span>
                        {model.name && (
                            <span className="side-rail-meta" title={model.name} dir="ltr">
                                {model.name.includes('/') ? model.name : displayModelName(model.name)}
                            </span>
                        )}
                    </dd>
                </>
            )}
            {!model && (
                <>
                    <dt>{t('rail.model')}</dt>
                    <dd><span className="side-rail-where">{t('rail.notReported')}</span></dd>
                </>
            )}
            {usedDocs && (
                <>
                    <dt>{t('rail.documents')}</dt>
                    <dd>
                        {remote
                            ? t('rail.docsSent', { provider: model.provider_name })
                            : t(model ? 'rail.docsLocal' : 'rail.docsSearched')}
                    </dd>
                </>
            )}
            {sites.length > 0 && (
                <>
                    <dt>{t('rail.websites')}</dt>
                    <dd><span dir="ltr">{sites.join(', ')}</span></dd>
                </>
            )}
            {priced && (
                <>
                    <dt>{t('rail.cost')}</dt>
                    <dd>{cost}</dd>
                </>
            )}
        </dl>
    );
    // Alone under "This answer", a second heading only repeats it.
    return alone ? facts : <Section title={t('rail.thisTurn')}>{facts}</Section>;
}
