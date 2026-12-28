// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { foldText, splitMatch } from '../utils/chatSearch';
import { visibleName } from '../utils/calendarApproval.core';
import { useRef, useState, type ReactNode } from 'react';
import { ArrowUpRight, Check, ChevronRight, Eye, FileText, FolderPlus, MessagesSquare } from 'lucide-react';
import type { WorkLink } from '../types/api.gen';
import { useT } from '../i18n/useT';
import { dateLocale, type Translate } from '../i18n/translator';
import { useDesk } from './deskContext';
import { distinguish, folderOf, readyFile, sourceKey, stamp, titleOf, type Source, type Sources } from './workModel';

/** The original spelling stays visible even when the search ignores accents.
 * Keep matches near the start of clipped notes and long paths. */
export function workHit(text: string, query?: string) {
    if (!query) return text;
    const hit = splitMatch(text, query) ?? (query.includes(' ') ? splitMatch(text, query.split(/\s+/)[0]) : null);
    if (!hit) return text;
    const before = hit.before.length > 30 ? '…' + Array.from(hit.before).slice(-22).join('') : hit.before;
    return <>{before}<mark className="work-match">{hit.match}</mark>{hit.after}</>;
}

export function matchTerms(query: string) {
    const terms = foldText(query.trim()).split(/\s+/);
    return (...fields: (string | undefined)[]) => {
        if (!query) return true;
        const text = foldText(fields.filter(Boolean).join(' '));
        return !!terms[0] && terms.every((part) => text.includes(part));
    };
}

export function matches(query: string, ...fields: (string | undefined)[]) {
    return matchTerms(query)(...fields);
}

export function when(value: string | number | null, t: Translate) {
    if (!value) return '';
    const time = typeof value === 'number' ? value : stamp(value);
    if (!time) return '';
    const date = new Date(time);
    if (Number.isNaN(date.valueOf())) return '';
    return date.toLocaleString(dateLocale(t), { year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

export function WorkList<T>({ items, children, page = 36, empty }: {
    items: T[]; children: (item: T, i: number) => ReactNode; page?: number; empty?: ReactNode;
}) {
    const t = useT();
    const [offset, go] = useState(0);
    const list = useRef<HTMLDivElement>(null);
    const start = Math.max(0, Math.min(offset, Math.floor((items.length - 1) / page) * page));
    const change = (delta: number) => {
        go(start + delta);
        requestAnimationFrame(() => {
            const first = list.current?.querySelector<HTMLElement>('button:not(:disabled), input:not(:disabled)');
            first?.focus({ preventScroll: true });
            first?.scrollIntoView?.({ block: 'nearest' });
        });
    };
    if (!items.length) return <div className="work-empty">{empty ?? t('work.empty')}</div>;
    return <div className="work-set" ref={list}>
        {items.slice(start, start + page).map((item, i) => children(item, start + i))}
        {items.length > page && <div className="work-pages">
            <button type="button" className="work-secondary" disabled={!start} onClick={() => change(-page)}>
                {t.bare('work.prev')}
            </button>
            <span role="status" dir="ltr">{start + 1}–{Math.min(start + page, items.length)} / {items.length}</span>
            <button type="button" className="work-secondary" disabled={start + page >= items.length} onClick={() => change(page)}>
                {t.bare('work.next')}
            </button>
        </div>}
    </div>;
}

export function SourceInfo({ link, detail, query }: { link: WorkLink; detail?: string; query?: string }) {
    const t = useT();
    const { index } = useDesk();
    const doc = link.kind === 'document' ? index.docs.get(link.id) : undefined;
    const name = titleOf(link, index);
    const repeated = link.kind === 'chat' && index.repeatedTitles.has(link.id);
    const time = repeated ? when(index.chats.get(link.id)?.updated_at ?? null, t) : '';
    const folder = doc && (index.folders.get(link.id) || folderOf(doc.filepath));
    const hint = doc && detail && !query ? [detail, folder].filter(Boolean).join(' · ') :
        detail || (doc ? folder :
        link.message_id ? t('work.exchange', { id: link.message_id }) : undefined);
    const sub = repeated ? [hint, time !== hint && time, '#' + link.id.slice(-6)].filter(Boolean).join(' · ') : hint;
    return <>
        {link.kind === 'document' ? <FileText size={17} /> : <MessagesSquare size={17} />}
        <span className="work-row-text" title={doc ? visibleName(doc.filepath) : undefined}>
            <bdi>{name ? workHit(name, query) : t('work.unavailable')}</bdi>
            {name && sub && <small className={link.message_id && detail ? 'work-quote' : undefined}><bdi>{workHit(sub, query)}</bdi></small>}
        </span>
    </>;
}

function sourceAction(action: string, source: Source, index: Sources) {
    return [action, titleOf(source, index), distinguish(source, index)].filter(Boolean).join(' · ');
}

export function WatchButton({ source, shelve = false, compact = false }: { source: Source; shelve?: boolean; compact?: boolean }) {
    const { navigate, desk, index } = useDesk();
    const t = useT();
    const watched = desk.watches.some((w) => sourceKey(w) === sourceKey(source));
    const label = t(shelve ? 'work.shelve' : watched ? 'work.editWatch' : 'work.watch');
    const description = compact ? sourceAction(label, source, index) : label;
    return (
        <button type="button" className={compact ? 'btn-icon' : 'work-secondary'}
            title={description} aria-label={description} onClick={() => navigate({ view: 'watch', source, shelve })}>
            {watched && !shelve ? <Check size={16} /> : <Eye size={16} />}
            {!compact && label}
        </button>
    );
}

export function LinkedRow({ link, detail, canAdd = false, watch = true, query, jumpTo }: {
    link: WorkLink; detail?: string; canAdd?: boolean; watch?: boolean; query?: string;
    /** Search opens a turn. Add and watch still refer to the whole chat. */
    jumpTo?: { message_id: number; match: string };
}) {
    const t = useT();
    const { index, openChat, navigate } = useDesk();
    const available = !!titleOf(link, index);
    const doc = link.kind === 'document' ? index.docs.get(link.id) : null;
    return (
        <div className="work-row">
            {link.kind === 'chat' && available ? (
                <button type="button" className="work-main"
                    onClick={() => openChat(jumpTo ? { ...link, ...jumpTo } : link)}>
                    <SourceInfo link={link} detail={detail} query={query} /><ArrowUpRight size={15} />
                </button>
            ) : doc && readyFile(doc) ? (
                <button className="work-main" title={visibleName(doc.filepath)}
                    onClick={() => navigate({ view: 'brief', file: doc.id })}>
                    <SourceInfo link={link} detail={detail} query={query} /><ArrowUpRight size={15} />
                </button>
            ) : (
                <span className="work-main" title={doc ? visibleName(doc.filepath) : undefined}>
                    <SourceInfo link={link} detail={detail} query={query} />
                </span>
            )}
            {available && canAdd && <button type="button" className="btn-icon" title={t('work.add')}
                aria-label={sourceAction(t('work.add'), link, index)}
                onClick={() => navigate({ view: 'choose', link })}><FolderPlus size={16} /></button>}
            {available && watch && <WatchButton source={link} compact />}
        </div>
    );
}

export function Forward({ title, detail, go, query }: { title: string; detail?: string; go: () => void; query?: string }) {
    return (
        <button type="button" className="work-main work-forward" onClick={go}>
            <span className="work-row-text"><bdi>{workHit(title, query)}</bdi>{detail && <small><bdi>{workHit(detail, query)}</bdi></small>}</span>
            <ChevronRight size={17} className="work-back" />
        </button>
    );
}
