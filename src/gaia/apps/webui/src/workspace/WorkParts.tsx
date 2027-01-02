// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { formatSize } from '../utils/format';
import { foldText, splitMatch } from '../utils/chatSearch';
import { visibleName } from '../utils/calendarApproval.core';
import { useCallback, useLayoutEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import { InfoBubble } from '../components/InfoBubble';
import { ArrowUpRight, ChevronRight, Eye, FileText, Folder, FolderPlus, MessagesSquare } from 'lucide-react';
import type { WorkLink } from '../types/api.gen';
import { useT } from '../i18n/useT';
import { dateLocale, type Translate } from '../i18n/translator';
import { useDesk } from './deskContext';
import { localDay } from './taskModel';
import { chatFileLabel, chatTag, distinguish, folderOf, readyFile, sourceKey, stamp, titleOf, type Print, type Source, type Sources } from './workModel';
import { WorkPrint } from './WorkPrint';

/** The original spelling stays visible even when the search ignores accents.
 * Keep matches near the start of clipped notes and long paths. */
/** A delete button swaps places with its question. Saying no puts the cursor back on it. */
export function useKeptFocus() {
    const kept = useRef(false);
    const take = useCallback((el: HTMLElement | null) => {
        if (!el || !kept.current) return;
        kept.current = false;
        el.focus({ preventScroll: true });
    }, []);
    return [kept, take] as const;
}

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

/** A date the way a person would say it. `exact` keeps the time of day where
 * two rows can otherwise read the same. */
export function when(value: string | number | null, t: Translate, exact = false) {
    if (!value) return '';
    const time = typeof value === 'number' ? value : stamp(value);
    if (!time) return '';
    const date = new Date(time);
    if (Number.isNaN(date.valueOf())) return '';
    const now = new Date();
    const day = localDay(time);
    const near = day === localDay(now.valueOf()) ? t.bare('work.task.today')
        : day === localDay(now.valueOf(), -1) ? t.bare('work.when.yesterday')
        : day === localDay(now.valueOf(), 1) ? t.bare('work.task.tomorrow') : undefined;
    const label = near ?? date.toLocaleDateString(dateLocale(t), { month: 'short', day: 'numeric',
        year: date.getFullYear() !== now.getFullYear() ? 'numeric' : undefined });
    // A chosen day is stored as its midnight. Nobody picked twelve o'clock.
    if (date.getHours() + date.getMinutes() === 0 || (!near && !exact)) return label;
    return t.bare('work.when.at', { day: label,
        // "7:00" and "AM" stay on one line.
        time: date.toLocaleTimeString(dateLocale(t), { hour: 'numeric', minute: '2-digit' }).replace(/\s/g, '\u00a0') });
}

export function FileStack({ group, count, tip, date }: {
    group: { print: Print; name: string; shared?: string }; count?: number; tip?: boolean; date?: string;
}) {
    const { query } = useDesk();
    const t = useT();
    return <div className="work-file-group">
        <span className="work-mini-print" aria-hidden="true">
            <WorkPrint name={group.print} title={group.name} />
        </span>
        <div>
            <strong><bdi>{workHit(group.name, query)}</bdi></strong>
            {group.shared && <small><bdi>{workHit(group.shared, query)}</bdi></small>}
            {count !== undefined && <small>{t.plural('work.fileCount', count, { n: count.toLocaleString(dateLocale(t)) })}</small>}
            {date && <small>{date}</small>}
        </div>
        {tip && <small>{t.bare('work.folderTip')}</small>}
    </div>;
}

export function WorkList<T>({ items, children, page = 36, empty, rowId, filter, pending, initialRow = 0, newest }: {
    initialRow?: number;
    /** A row just put first. The list goes back to its first page to show it. */
    newest?: string;
    rowId?: (item: T) => string; filter?: string; pending?: boolean;
    items: T[]; children: (item: T, i: number) => ReactNode; page?: number; empty?: ReactNode;
}) {
    const t = useT();
    const { returnTo, remember } = useDesk();
    const list = useRef<HTMLDivElement>(null);
    // Until transcript search settles, a title hit may still change pages.
    const anchor = returnTo && rowId && !pending ? items.findIndex(item => rowId(item) === returnTo.id) : -1;
    const [offset, go] = useState(() => Math.floor(Math.max(0, initialRow) / page) * page);
    const start = anchor >= 0 ? Math.floor(anchor / page) * page
        : Math.max(0, Math.min(offset, Math.floor((items.length - 1) / page) * page));
    const capture = (event: MouseEvent<HTMLDivElement>) => {
        const button = (event.target as Element).closest('button');
        if (!rowId || !button || button.closest('.work-set') !== list.current) return;
        const row = Array.from(event.currentTarget.children).findIndex(child => child.contains(button));
        if (row < 0 || row >= page || start + row >= items.length) return;
        remember({ id: rowId(items[start + row]), action: button.dataset.workAction ?? 'open', filter });
    };
    useLayoutEffect(() => {
        if (!returnTo || anchor < 0) return;
        go(start);
        const row = list.current?.children[anchor - start];
        if (!(row instanceof HTMLElement)) return;
        const actions = row.matches('button') ? [row] : Array.from(row.querySelectorAll('button'));
        const target = actions.find(el => !el.matches(':disabled') && (el.dataset.workAction ?? 'open') === returnTo.action);
        if (!target) return;
        target.focus({ preventScroll: true });
        target.scrollIntoView?.({ block: 'center' });
        row.classList.add('work-bookmark');
        target.addEventListener('blur', () => row.classList.remove('work-bookmark'), { once: true });
    }, [anchor, start, returnTo]);
    useLayoutEffect(() => {
        // Never take away the row someone has moved on to.
        if (newest && !list.current?.contains(document.activeElement)) go(0);
    }, [newest]);
    const paging = useRef(false);
    // Focus when the new rows mount. A deferred frame can steal focus
    // from the next action and send Enter to a different revision.
    useLayoutEffect(() => {
        if (!paging.current) return;
        paging.current = false;
        if (anchor >= 0) return;
        const first = list.current?.querySelector<HTMLElement>('button:not(:disabled), input:not(:disabled)');
        first?.focus({ preventScroll: true });
        first?.scrollIntoView?.({ block: 'nearest' });
    }, [offset, anchor]);
    const change = (delta: number) => {
        paging.current = true;
        go(start + delta);
    };
    if (!items.length) return <div className="work-empty">{empty ?? t('work.empty')}</div>;
    return <div className="work-set" ref={list} onClickCapture={rowId ? capture : undefined}>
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

export function SourceInfo({ link, detail, query, showFile = true }: {
    link: WorkLink; detail?: string; query?: string; showFile?: boolean;
}) {
    const t = useT();
    const { index } = useDesk();
    const doc = link.kind === 'document' ? index.docs.get(link.id) : undefined;
    const name = titleOf(link, index);
    const repeated = link.kind === 'chat' && index.repeatedTitles.has(link.id);
    const clue = repeated && showFile && link.message_id == null ? chatFileLabel(link.id, index) : undefined;
    const tag = repeated ? chatTag(link.id, index) : undefined;
    const time = repeated ? when(index.chats.get(link.id)?.updated_at ?? null, t, true) : '';
    const folder = doc && (index.folders.get(link.id) || folderOf(doc.filepath));
    const hint = doc && detail && !query ? [detail, folder].filter(Boolean).join(' · ') :
        detail || (doc ? folder :
        link.message_id ? t('work.exchange', { id: link.message_id }) : undefined);
    // Match the card. Keep the distinguishing name on its own line so a
    // date in the other reading direction cannot push it out of view.
    const lead = clue || name;
    const sub = clue ? [name, hint !== time && hint].filter(Boolean).join(' · ') :
        repeated ? [hint, time !== hint && time, tag].filter(Boolean).join(' · ') : hint;
    return <>
        {link.kind === 'document' ? <FileText size={17} /> : <MessagesSquare size={17} />}
        <span className="work-row-text" data-file-label={clue ? true : undefined}
            title={doc ? visibleName(doc.filepath) : clue ? [clue, name, time, tag].filter(Boolean).join(' · ') : tag}>
            <bdi>{lead ? workHit(lead, query) : t('work.unavailable')}</bdi>
            {name && sub && <small className={link.message_id && detail ? 'work-quote' : undefined}>
                <bdi>{workHit(sub, query)}</bdi>
                {clue && time && <span className="work-label-time"> · <bdi>{time}</bdi></span>}
            </small>}
        </span>
    </>;
}

export function sourceAction(action: string, source: Source, index: Sources) {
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
            data-followed={watched && !shelve || undefined} data-work-action="watch" title={description} aria-label={description} onClick={() => navigate({ view: 'watch', source, shelve })}>
            <Eye size={16} />
            {!compact && label}
        </button>
    );
}

export function LinkedRow({ link, detail, canAdd = false, watch = true, query, jumpTo, byFolder }: {
    byFolder?: boolean;
    link: WorkLink; detail?: string; canAdd?: boolean; watch?: boolean; query?: string;
    /** Search opens a turn. Add and watch still refer to the whole chat. */
    jumpTo?: { message_id: number; match: string };
}) {
    const t = useT();
    const { index, openChat, navigate } = useDesk();
    const available = !!titleOf(link, index);
    // Beside other buttons the arrow would look like one more.
    const actions = canAdd || watch;
    const doc = link.kind === 'document' ? index.docs.get(link.id) : null;
    const folder = byFolder && doc && index.folders.get(link.id);
    return (
        <div className="work-row">
            {link.kind === 'chat' && available ? (
                <button type="button" className="work-main"
                    onClick={() => openChat(jumpTo ? { ...link, ...jumpTo } : link)}>
                    <SourceInfo link={link} detail={detail} query={query} />{!actions && <ArrowUpRight size={15} />}
                </button>
            ) : doc && readyFile(doc) ? (
                <button className="work-main" title={visibleName(doc.filepath)}
                    aria-description={folder ? formatSize(doc.file_size) : undefined}
                    onClick={() => navigate({ view: 'brief', file: doc.id })}>
                    {folder ? <>
                        <Folder className="work-folder-icon" size={17} />
                        <span className="work-folder-name">
                            <span className="visually-hidden">{visibleName(doc.filename)} </span>
                            <bdi>{workHit(folder, query)}</bdi>
                            <small aria-hidden="true"><bdi>{visibleName(doc.filename)}</bdi> · <bdi dir="ltr">{formatSize(doc.file_size)}</bdi></small>
                        </span>
                        <small dir="ltr" aria-hidden="true">{formatSize(doc.file_size)}</small>
                    </> : <SourceInfo link={link} detail={detail} query={query} />}
                    {!actions && <ArrowUpRight size={15} />}
                </button>
            ) : (
                <span className="work-main" title={doc ? visibleName(doc.filepath) : undefined}>
                    <SourceInfo link={link} detail={detail} query={query} />
                </span>
            )}
            {available && canAdd && <button type="button" className="btn-icon" data-work-action="add" title={t('work.add')}
                aria-label={sourceAction(t('work.add'), link, index)}
                onClick={() => navigate({ view: 'choose', link })}><FolderPlus size={16} /></button>}
            {available && watch && <WatchButton source={link} compact />}
        </div>
    );
}

/** A heading whose explanation waits behind an info icon. */
export function Titled({ level: Level = 'h2', help, children }: { level?: 'h2' | 'h3'; help: ReactNode; children: ReactNode }) {
    const t = useT();
    return <span className="work-titled"><Level>{children}</Level>
        <InfoBubble label={t('settings.model.howItWorks')}>{help}</InfoBubble></span>;
}

export function Forward({ title, detail, go, query }: { title: string; detail?: string; go: () => void; query?: string }) {
    return (
        <button type="button" className="work-main work-forward" onClick={go}>
            <span className="work-row-text"><bdi>{workHit(title, query)}</bdi>{detail && <small><bdi>{workHit(detail, query)}</bdi></small>}</span>
            <ChevronRight size={17} />
        </button>
    );
}
