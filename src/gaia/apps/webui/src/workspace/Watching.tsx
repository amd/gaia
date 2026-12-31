// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { visibleName } from '../utils/calendarApproval.core';
import { useLayoutEffect, useRef, useState } from 'react';
import { ArrowUpRight, BookOpen, CalendarClock, Check, Eye, FileText, MessagesSquare, Pause, Pencil, Play, Undo2, X } from 'lucide-react';
import { InfoBubble } from '../components/InfoBubble';
import { useT } from '../i18n/useT';
import { formatSize } from '../utils/format';
import { dateLocale, type Translate } from '../i18n/translator';
import { useScheduleStore } from '../stores/scheduleStore';
import type { WorkDesk, WorkWatch } from '../types/api.gen';
import { useDesk } from './deskContext';
import { offerFile } from './groups';
import { Blank } from './ProjectStart';
import { Forward, LinkedRow, Titled, WorkList, matches, when } from './WorkParts';
import { changedLink, chatTag, projectChanges, completedKey, distinguish, observed, pendingFiles, searchableProject, searchableWatch, secret, sourceKey, titleOf, watchState, withWatch, type Source, type Sources } from './workModel';

function localDay(time: number): string {
    const d = new Date(time);
    return [d.getFullYear(), String(d.getMonth() + 1).padStart(2, '0'), String(d.getDate()).padStart(2, '0')].join('-');
}

function tomorrow() {
    const d = new Date();
    d.setDate(d.getDate() + 1);
    return localDay(d.valueOf());
}

/** Describe only differences in GAIA's local records. A higher count says
 * nothing about who wrote a message, whether someone approved a proposal
 * or whether an external file still exists. */
export function activityDetail(source: Source, seen: string, index: Sources, t: Translate): string {
    if (seen === observed(source, index)) return '';
    const fields = seen.split('/');
    const count = (s: string) => /^\d+$/.test(s) && Number.isSafeInteger(Number(s)) ? Number(s) : null;
    const previous = count(fields[0]);
    if (source.kind === 'chat') {
        const chat = index.chats.get(source.id);
        if (!chat || fields.length !== 2 || previous === null) return '';
        const delta = chat.message_count - previous;
        const status = chat.last_run_status;
        const run = status && status !== fields[1] && ['done', 'failed', 'stopped'].includes(status)
            ? t(`work.lastRun.${status}`) : '';
        return [delta > 0 ? t.plural('work.moreMessages', delta) :
            delta < 0 ? t.plural('work.fewerMessages', -delta) : '', run].filter(Boolean).join(' · ');
    }
    if (source.kind === 'document') {
        const file = index.docs.get(source.id);
        if (!file || fields.length !== 3) return '';
        const size = count(fields[2]);
        if (file.indexing_status === 'failed') return t('work.indexFailed');
        if (size !== null && formatSize(size) !== formatSize(file.file_size)) {
            return t('work.sizeChange', { before: formatSize(size), after: formatSize(file.file_size) });
        }
        if (file.indexing_status === 'complete' && fields[0] !== file.indexed_at && file.indexed_at) {
            const at = when(file.indexed_at, t, true);
            if (at) return t('work.indexedAt', { at });
        }
    }
    if (source.kind === 'schedule') {
        const schedule = index.schedules.get(source.id);
        if (!schedule || fields.length !== 3 || previous === null) return '';
        const delta = schedule.run_count - previous;
        const errors = count(fields[2]);
        return [delta > 0 ? t.plural('work.moreRuns', delta) : '',
            errors !== null && schedule.error_count > errors ? t('work.runError') : ''].filter(Boolean).join(' · ');
    }
    return '';
}

function shownTitle(source: Source, index: Sources, t: Translate): string {
    if (!secret(source, index)) return titleOf(source, index) || t('work.unavailable');
    if (!index.restricted.has(sourceKey(source))) return t('work.loading');
    return t(source.kind === 'document' ? 'work.privateFile' : 'work.unavailable');
}

export function Watching() {
    const t = useT();
    const { desk, index, query, navigate, now, schedule, returnFilter } = useDesk();
    const [choosing, setChoosing] = useState(returnFilter === 'choose');
    const detail = (s: Source, row = false) => s.kind === 'document' ? visibleName(index.docs.get(s.id)?.filepath ?? '')
        : s.kind === 'chat' && index.repeatedTitles.has(s.id)
            ? [distinguish(s, index), row ? when(index.chats.get(s.id)?.updated_at ?? null, t, true) : chatTag(s.id, index)].filter(Boolean).join(' · ')
            : undefined;
    // An archived project keeps its reminder for when it is restored.
    const kept = desk.watches.filter((w) => w.kind !== 'project' || !index.projects.get(w.id)?.archived);
    const watches = kept.filter((w) => !query ||
        (searchableWatch(w, index) && matches(query, titleOf(w, index), w.note, detail(w))));
    const schedules = [...index.schedules.values()].filter((s) => matches(query, s.name));
    const list: Source[] = choosing ? [
        ...desk.projects.filter((p) => !p.archived && (!query || searchableProject(p, index))).map(({ id }) => ({ kind: 'project' as const, id })),
        ...[...index.chats.keys()].map((id) => ({ kind: 'chat' as const, id })),
        ...[...index.docs.values()].filter(doc => offerFile(doc, index)).map(({ id }) => ({ kind: 'document' as const, id })),
    ].filter((s) => !query || matches(query, titleOf(s, index), detail(s))) : [];
    const due = (w: WorkWatch) => ['changed', 'due'].includes(watchState(w, index, now));
    return <>
        <div className="work-editor-head">
            <Titled help={t('work.watchHelp')}>{t('work.tab.watching')}</Titled>
            <button className="work-primary" onClick={() => setChoosing(!choosing)}>
                <Eye size={16} />{t(choosing ? 'work.cancel' : 'work.newWatch')}
            </button>
        </div>
        {choosing ? <WorkList items={list} key={'choose:' + query} rowId={sourceKey} filter="choose">
            {(s) => <Forward title={titleOf(s, index) ?? t('work.unavailable')} key={sourceKey(s)}
                detail={detail(s, true) || t(`work.kind.${s.kind}`)}
                go={() => navigate({ view: 'watch', source: s })} />}
        </WorkList> : <>
            <WorkList rowId={w => 'watch:' + sourceKey(w)} key={query} items={watches.sort((a, b) => Number(due(b)) - Number(due(a)) || (a.due ?? Infinity) - (b.due ?? Infinity))}
                empty={query ? undefined : <Blank print="check-in">{t('work.noWatches')}</Blank>}>
                {(w) => {
                    const state = watchState(w, index, now);
                    const updates = state === 'changed' ? projectChanges(w, index) : [];
                    const activity = state !== 'changed' ? '' : updates.length > 1
                        ? t('work.sourceChanges', { count: updates.length })
                        : updates.length ? titleOf(updates[0].link, index) : activityDetail(w, w.seen, index, t);
                    const hidden = secret(w, index);
                    const title = shownTitle(w, index, t);
                    const Kind = kindIcons[w.kind];
                    return <div className="work-row work-follows" key={sourceKey(w)}>
                        <button type="button" className="work-main" onClick={() => navigate({ view: 'watch', source: w })}>
                            <Kind size={17} />
                            <span className="work-row-text">
                                <bdi>{title}</bdi>
                                <small>{hidden ? t(`work.kind.${w.kind}`) : [distinguish(w, index), w.shelved && t('work.away'), w.note, activity, when(w.due, t)].filter(Boolean).join(' · ') || t(`work.kind.${w.kind}`)}</small>
                            </span>
                            <span className={due(w) ? 'work-changed' : 'work-caption'}>{t(`work.state.${state}`)}</span>
                        </button>
                    </div>;
                }}
            </WorkList>
            <div className="work-row work-section">
                <Titled level="h3" help={t('work.scheduleHelp')}>{t('work.scheduled')}</Titled>
                <button className="work-secondary" onClick={() => schedule()}>{t('work.manageSchedules')}<ArrowUpRight size={14} /></button>
            </div>
            {(schedules.length > 0 || query) && <WorkList items={schedules} rowId={s => 'schedule:' + s.id} key={'schedule:' + query}>
                {(s) => <Forward key={s.id} title={s.name}
                    detail={s.status !== 'active' ? t('work.state.inactive')
                        : s.last_error ? t('work.reason.failed') : when(s.next_run_at, t, true)}
                    go={() => navigate({ view: 'watch', source: { kind: 'schedule', id: s.id } })} />}
            </WorkList>}
        </>}
    </>;
}

const kindIcons = { project: BookOpen, chat: MessagesSquare, document: FileText, schedule: CalendarClock };

type FollowAction = 'complete' | 'review' | 'later';
type Receipt = {
    previous: WorkWatch;
    dismissed: string[];
    action: FollowAction;
    revision: number;
    due?: number | null;
};

/** A returning item is for acting on. Only show the setup form when editing. */
function FollowUp({ item, receipt, act, edit }: {
    item: WorkWatch;
    receipt?: Receipt;
    act: (action: FollowAction | 'undo') => void;
    edit: () => void;
}) {
    const t = useT();
    const { index, desk, navigate, saving, openChat, schedule } = useDesk();
    const hidden = secret(item, index);
    const title = hidden ? undefined : titleOf(item, index);
    const note = hidden ? '' : item.note;
    const Kind = kindIcons[item.kind];
    const file = !hidden && item.kind === 'document' && index.docs.get(item.id);
    const updated = projectChanges(item, index);
    const old = receipt && desk.revision !== receipt.revision;
    const due = receipt?.due ?? item.due;
    const date = due ? new Date(due) : null;
    const focus = useRef<HTMLHeadingElement>(null);
    useLayoutEffect(() => { focus.current?.focus({ preventScroll: true }); }, [receipt]);
    const summary = !item.due && !receipt && activityDetail(item, item.seen, index, t);
    const reason = item.due ? t('work.watchDue') : summary || (item.kind === 'chat' ? t('work.watchChatChange')
        : item.kind === 'document' ? t('work.watchFileChange')
        : item.kind === 'project' ? t('work.watchProjectChange') : t('work.watchScheduleChange'));
    const detail = file ? visibleName(file.filepath) : distinguish(item, index);
    const actOn = () => {
        if (item.kind === 'project') navigate({ view: 'project', id: item.id });
        else if (item.kind === 'chat') openChat({ kind: 'chat', id: item.id, message_id: null });
        else if (item.kind === 'document') navigate({ view: 'brief', file: item.id });
        else schedule();
    };
    const openLabel = item.kind === 'project' ? t('work.reason.continueProject') : item.kind === 'chat' ? t('work.openChat')
        : file ? t('work.reason.file') : t('work.manageSchedules');
    const doneLabel = receipt?.action === 'later' ? t('work.watchTomorrow') :
        receipt?.action === 'review' ? t('work.watchReviewDone') : t('work.watchDone');
    return <section className="work-follow" data-receipt={receipt?.action}>
        <div className="work-return-note">
            <div className="work-calendar" key={receipt?.action ?? 'ready'} aria-hidden="true">
                {receipt ? receipt.action === 'later' ? <CalendarClock size={36} /> : <Check size={42} /> :
                    date ? <><span>{date.toLocaleString(dateLocale(t), { month: 'short' })}</span>
                        <strong>{date.toLocaleString(dateLocale(t), { day: 'numeric' })}</strong></> : <Kind size={34} />}
            </div>
            <div>
                <span className="work-caption">
                    {date && <time dateTime={localDay(date.valueOf())}>{date.toLocaleDateString(dateLocale(t),
                        { weekday: 'short', day: 'numeric', month: 'long', year: 'numeric' })}</time>}
                    {!date && !receipt && (updated.length > 1 ? t('work.sourceChanges', { count: updated.length }) : t('work.state.changed'))}
                </span>
                <h2 tabIndex={-1} ref={focus}><bdi>{receipt ? doneLabel : shownTitle(item, index, t)}</bdi></h2>
                {receipt && <p><bdi>{shownTitle(item, index, t)}</bdi></p>}
                {detail && <small><bdi>{detail}</bdi></small>}
                {!receipt && (note || !updated.length) && <p dir="auto" className="work-follow-note">{note || reason}</p>}
                {!receipt && note && !date && !updated.length && <p className="work-hint">{reason}</p>}
            </div>
        </div>
        {!receipt && updated.length > 0 && <fieldset className="work-fields" disabled={saving}>
            <WorkList items={updated} page={10}>
                {({ link, seen }) => <LinkedRow key={sourceKey(link)} link={link} watch={false}
                    detail={activityDetail(link, seen, index, t)} />}
            </WorkList>
        </fieldset>}
        {old && <p role="status">{t('work.watchChanged')}</p>}
        <div className="work-actions">
            {receipt ? <>
                <button className="work-primary" disabled={saving} onClick={() => navigate({ view: 'list', tab: 'watching' })}>
                    {t('work.watchList')}
                </button>
                {!old && <button className="work-secondary" disabled={saving} onClick={() => act('undo')}>
                    <Undo2 size={15} />{t('work.undo')}
                </button>}
            </> : <>
                {title && <button className="work-primary" onClick={actOn} disabled={saving}>
                    <ArrowUpRight size={15} />{openLabel}
                </button>}
                <button className="work-secondary" disabled={saving} onClick={() => act(item.due ? 'complete' : 'review')}>
                    <Check size={15} />{item.due ? t('work.complete') : updated.length > 1
                        ? t('work.watchReviewAll', { count: updated.length }) : t('work.acknowledge')}
                </button>
                {date && <button className="work-secondary" disabled={saving} onClick={() => act('later')}>
                    <CalendarClock size={15} />{t('work.remindTomorrow')}
                </button>}
                {title && <button className="work-secondary" disabled={saving} onClick={edit}>
                    <Pencil size={14} />{t('work.watchEdit')}
                </button>}
            </>}
        </div>
    </section>;
}

export function WatchEditor({ source, shelve }: { source: Source; shelve?: boolean }) {
    const t = useT();
    const { desk, index, navigate, now, save, saving, dirty, cancel, openChat, schedule } = useDesk();
    const existing = desk.watches.find((w) => sourceKey(w) === sourceKey(source));
    const hidden = secret(source, index);
    const title = hidden ? undefined : titleOf(source, index);
    const scheduled = source.kind === 'schedule' ? index.schedules.get(source.id) : undefined;
    const [note, setNote] = useState(existing?.note ?? '');
    const [away, setAway] = useState(shelve || !!existing?.shelved);
    const [day, setDay] = useState(() => existing?.due && !(shelve && existing.due <= Date.now()) ? localDay(existing.due) : tomorrow());
    const empty = source.kind === 'project' && !index.projects.get(source.id)?.links.length;
    const [dated, setDated] = useState(!!existing?.due || empty || !!shelve);
    const [edited, setEdited] = useState(false);
    const [formOpen, setFormOpen] = useState(false);
    const [receipt, setReceipt] = useState<Receipt>();
    // A suggestion click also saves a new desk revision. Conflict only
    // with another edit to this particular follow-up.
    const current = JSON.stringify(existing ?? null);
    const [version, confirmVersion] = useState(current);
    const pendingSchedule = useScheduleStore((s) => s.draft);
    const state = existing && watchState(existing, index, now);
    const ready = state === 'due' || state === 'changed';
    const seen = observed(source, index);
    // What the follow was already comparing with, or what was on screen when this one was started.
    const [opened] = useState(source.kind === 'project' ? null : seen);
    const baseline = existing && existing.due === null && state !== 'missing' ? existing.seen : opened ?? seen;
    const change = existing && changedLink(existing, index);
    // A day that has come may stay on a reminder being edited, but nothing can be put away until then.
    const sameDay = !!existing?.due && day === localDay(existing.due)
        && (existing.due > Date.now() || !away || (existing.shelved && !shelve));
    const due = !dated ? null : sameDay ? existing.due : new Date(day + 'T00:00:00').valueOf();
    const past = dated && !!due && due <= Date.now() && !sameDay;
    const invalid = pendingFiles(source, index) || (dated ? !due || past : seen === null || empty);
    const stale = (edited || shelve) && version !== current;
    const mark = () => { dirty(true); setEdited(true); };
    /** Save only over the follow-up on screen, never over a newer one from another window. */
    const replace = (d: WorkDesk, next?: WorkWatch) => {
        const latest = d.watches.find((w) => sourceKey(w) === sourceKey(source));
        if (JSON.stringify(latest ?? null) !== current) throw new Error('Follow-up changed');
        return withWatch(d, source, next);
    };
    const finish = async (next?: WorkWatch) => {
        if (await save((d) => replace(d, next))) {
            navigate({ view: 'list', tab: 'watching' });
        }
    };
    const submit = () => {
        if (invalid || saving || stale || !title) return;
        // A new day or a new way to follow wakes a paused one. New words don't.
        const paused = !!existing?.paused && !shelve && due === existing.due && away === existing.shelved;
        void finish({ kind: source.kind, id: source.id, seen: baseline ?? '', due, note: note.trim(), paused, shelved: away });
    };
    const act = async (action: FollowAction | 'undo') => {
        if (saving) return;
        if (action === 'undo') {
            if (!receipt || receipt.revision !== desk.revision) return;
            if (await save(d => replace({ ...d, dismissed: receipt.dismissed }, receipt.previous))) {
                setReceipt(undefined);
            }
            return;
        }
        if (!existing || !ready || (action === 'review' && seen === null)) return;
        const next = action === 'later'
            ? { ...existing, due: new Date(tomorrow() + 'T00:00:00').valueOf(),
                // Putting a project away also takes it off the Projects list, which nobody asked for here.
                shelved: source.kind !== 'project' || existing.shelved }
            : action === 'review' ? { ...existing, seen: seen!, shelved: false } : undefined;
        const key = action !== 'later' && completedKey(source, index);
        // Opening a card can still have its choice queued. Undo must refer
        // to the revision and dismissals at the time our edit actually runs.
        let undo: Receipt | undefined;
        const saved = await save(d => {
            undo = { previous: existing, action, revision: d.revision + 1, dismissed: d.dismissed, due: next?.due };
            const dismissed = key && d.mode === 'personal'
                ? [key, ...d.dismissed.filter(k => k !== key)].slice(0, 200) : d.dismissed;
            return replace({ ...d, dismissed }, next);
        });
        if (saved) setReceipt(undo);
    };
    const returning = receipt?.previous ?? (ready && !edited && !formOpen && !shelve ? existing : undefined);
    if (returning) return <FollowUp item={returning} receipt={receipt}
        edit={() => setFormOpen(true)} act={(action) => void act(action)} />;
    return <section className="work-sheet">
        <span className="work-caption">{t(away ? 'work.shelve' : 'work.watch')}</span>
        <h2><bdi>{shownTitle(source, index, t)}</bdi></h2>
        {source.kind === 'chat' && index.repeatedTitles.has(source.id) &&
            <small><bdi>{distinguish(source, index)}</bdi> · {when(index.chats.get(source.id)?.updated_at ?? null, t, true)}</small>}
        {source.kind === 'document' && !hidden && <small><bdi>{visibleName(index.docs.get(source.id)?.filepath ?? '')}</bdi></small>}
        {existing && <div className="work-status">
            <span>{t(`work.state.${state!}`)} {when(existing.due, t)}</span>
        </div>}
        {!title && !hidden && existing?.note && <p dir="auto" className="work-follow-note">{existing.note}</p>}
        {change && !hidden && !edited && !saving && <LinkedRow link={change} watch={false} />}
        {!edited && !saving && title && <div className="work-actions">
            {source.kind === 'project' && <button className="work-secondary"
                onClick={() => navigate({ view: 'project', id: source.id })}>{t('work.reason.continueProject')}</button>}
            {source.kind === 'chat' && <button className="work-secondary"
                onClick={() => openChat({ id: source.id, kind: 'chat', message_id: null })}>{t('work.openChat')}</button>}
            {source.kind === 'document' && <button className="work-secondary"
                onClick={() => navigate({ view: 'brief', file: source.id })}>{t('work.reason.file')}</button>}
            {scheduled && <button className="work-secondary" onClick={() => schedule()}>{t('work.manageSchedules')}</button>}
        </div>}
        {title && <form onSubmit={(e) => { e.preventDefault(); submit(); }}>
            <fieldset className="work-fields" disabled={saving}>
                <label className="work-choice">
                    <input type="radio" name="watch-type" checked={!dated} disabled={!!empty || seen === null}
                        onChange={() => { setDated(false); mark(); }} />
                    <span>{t(`work.monitor.${source.kind}`)}<small>{t('work.watchHelp')}</small></span>
                </label>
                <label className="work-choice">
                    <input type="radio" name="watch-type" checked={dated} onChange={() => { setDated(true); mark(); }} />
                    <span>{t('work.byDate')}<small>{t('work.dateHelp')}</small></span>
                </label>
                {dated && <label className="work-field">{t('work.date')}
                    <input type="date" value={day} min={sameDay ? undefined : tomorrow()} required onChange={(e) => { setDay(e.target.value); mark(); }} />
                </label>}
                {past && <p role="alert">{t('work.futureDate')}</p>}
                {source.kind !== 'schedule' && <label className="work-choice">
                    <input type="checkbox" checked={away} onChange={(e) => { setAway(e.target.checked); mark(); }} />
                    <span>{t('work.hideUntil')}</span>
                </label>}
                <label className="work-field">{t('work.watchNote')}
                    <input value={note} maxLength={300} onChange={(e) => { setNote(e.target.value); mark(); }} />
                </label>
                {stale && <div role="alert" className="work-status">
                    <div><p>{t('work.watchChanged')}</p>
                        {existing && state && <p>{t(`work.state.${state}`)} · {when(existing.due, t)} <bdi>{existing.note}</bdi></p>}
                    </div>
                    <button type="button" className="work-secondary" onClick={() => confirmVersion(current)}>
                        {t('work.useEdits')}
                    </button>
                </div>}
                <div className="work-actions">
                    <button className="work-primary" type="submit" disabled={saving || !!invalid || stale || (!!existing && !edited && !shelve)}>
                        {t('work.save')}
                    </button>
                    <button type="button" className="work-secondary" onClick={cancel}>{t('work.cancel')}</button>
            </div>
            </fieldset>
        </form>}
        {existing && !edited && <div className="work-actions">
            {title && <button className="work-secondary" disabled={saving} onClick={() => void finish({ ...existing, paused: !existing.paused })}>
                {existing.paused ? <Play size={14} /> : <Pause size={14} />}{t(existing.paused ? 'work.resumeWatch' : 'work.pauseWatch')}
            </button>}
            <button className="work-secondary" disabled={saving} onClick={() => void finish()}><X size={14} />{t('work.stopWatch')}</button>
        </div>}
        {title && !scheduled && !edited && !saving && <>
            <div className="work-actions">
                <button type="button" className="work-secondary" onClick={() =>
                    schedule(t.bare('work.schedulePrompt', { name: title }), title)}>
                    <CalendarClock size={16} />{t(pendingSchedule ? 'work.scheduleDraft' : 'work.chooseSchedule')}
                </button>
                <InfoBubble label={t('settings.model.howItWorks')}>{t('work.scheduleHelp')}</InfoBubble>
            </div>
        </>}
    </section>;
}
