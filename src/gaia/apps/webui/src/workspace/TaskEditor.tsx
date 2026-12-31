// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from 'react';
import { CalendarDays, Check, ChevronRight, Mail, Trash2 } from 'lucide-react';
import { dateLocale } from '../i18n/translator';
import { useT } from '../i18n/useT';
import { useWorkStore } from '../stores/workStore';
import type { WorkTask } from '../types/api.gen';
import { useDesk, type Page } from './deskContext';
import { canShow, fileTask, forget, homeList, isHidden, notSaved, useQuickLine } from './quickLine';
import { projectOption } from './workModel';
import { useKeptFocus } from './WorkParts';
import { dueLabel, localDay, localTime, statusChange, taskDay, timedDeadline, writeTask } from './taskModel';

type Editor = Extract<Page, { view: 'task' }>;

export function TaskEditor({ page }: { page: Editor }) {
    const t = useT();
    const { index, desk, save, saving, now, dirty, cancel, finish, prepare } = useDesk();
    const [copying, setCopying] = useState(false);
    const parent = copying ? undefined : page.project;
    const ready = useWorkStore(s => s.sessionsReady);
    useQuickLine(s => s.known); // canShow reads it
    const projects = desk.projects.filter(p => parent ? p.id === parent : !p.archived && canShow(p, index));
    // My tasks is made with its first task. Until then the form still offers it.
    const inbox = t.bare('work.task.inbox');
    const home = homeList(desk.projects, inbox, index);
    const offerHome = !parent && !home.checking && !projects.some(p => p.id === home.id);
    const [submitted, setSubmitted] = useState<WorkTask>();
    const editing = !!page.id && !copying;
    // Reload can discover a successful create whose response was lost.
    // Reconcile only our own submitted ID. A changed copy needs review.
    const candidate = editing ? page.id : submitted?.id;
    const current = candidate ? desk.tasks?.find(item => item.id === candidate
        && item.project_id === (editing ? parent : submitted?.project_id)) : undefined;
    const [original] = useState(current);
    const [startedArchived] = useState(() => !!parent && !!index.projects.get(parent)?.archived);
    const [newId, setNewId] = useState(() => crypto.randomUUID());
    const id = current?.id ?? newId;
    const [start] = useState(() => ({
        project: page.project ?? (projects.length === 1 ? projects[0].id : ''),
        title: original?.title ?? '',
        owner: original?.owner ?? '',
        notes: original?.notes ?? '',
        status: original?.status ?? 'open',
        plan: original?.planned_date ?? '',
        date: original ? taskDay(original) ?? '' : '',
        time: original?.due_at != null ? localTime(original.due_at) : '',
    }));
    const [form, setForm] = useState(() => ({ ...start, ...(!original && page.draft) }));
    const [detailed] = useState(() => !!(start.owner || start.notes || start.status !== 'open'));
    const [removing, setRemoving] = useState(false);
    const [completing, setCompleting] = useState(false);
    const open = useRef(true);
    useEffect(() => { open.current = true; return () => { open.current = false; }; }, []);
    const [kept, focusKept] = useKeptFocus();
    const [accepted, setAccepted] = useState<number>();
    const changed = (value: typeof form) => (Object.keys(start) as (keyof typeof start)[]).some(k => start[k] !== value[k]);
    const patch = (delta: Partial<typeof form>) => {
        const value = { ...form, ...delta };
        setForm(value);
        dirty(copying || changed(value));
        setRemoving(false);
    };
    // Words carried over from the quick line are unsaved work too.
    useEffect(() => { if (page.draft?.title) dirty(true); }, [page, dirty]);
    const project = projects.find(p => p.id === form.project);
    const placed = !!project || (offerHome && form.project === home.id);
    if (page.id && !original) return <p role="alert">{t('work.unavailable')}</p>;
    const archived = !!project?.archived && startedArchived;
    // A conflict reload can remove the task or its whole project. Preserve
    // the draft, but never re-create deleted data without a separate choice.
    const missing = (!!parent && !project) || (editing && !current) || (!!project?.archived && !startedArchived)
        || (!!current && current.project_id !== form.project);
    const previous = editing ? original : submitted;
    const stale = !missing && current && current.updated !== previous?.updated && current.updated !== accepted;
    const timed = form.date === start.date && form.time === start.time && original?.due_at != null
        ? original.due_at : timedDeadline(form.date, form.time);
    const invalidTime = !!form.time && timed === null;
    const blocked = missing || !placed || !form.title.trim() || archived || saving || stale || invalidTime
        || (editing && !changed(form));
    /** An earlier change that failed no longer matters. */
    const settle = () => { forget(id); finish(); };
    const submit = async () => {
        if (blocked || removing) return;
        const at = Date.now();
        const draft: WorkTask = {
            id, project_id: form.project, title: form.title.trim(), notes: form.notes.trim(), owner: form.owner.trim(),
            planned_date: form.plan || null, due_date: timed === null && form.date ? form.date : null, due_at: timed,
            created_at: current?.created_at ?? at, updated: current?.updated ?? at - 1,
            completed_at: current?.completed_at ?? null, status: form.status,
        };
        const after = statusChange(draft, form.status, at);
        if (!current) setSubmitted(after);
        if (await save(d => project ? writeTask(d, current, after)
            : fileTask(d, after, inbox, index))) settle();
    };
    const remove = async () => {
        if (!current || !removing || saving || stale || archived || missing) return;
        if (await save(d => writeTask(d, current, undefined))) settle();
    };
    const complete = async () => {
        if (!current || saving || completing || stale || archived || missing || changed(form)) return;
        // The same save as the list's own tick: tried again on the newest copy, and able to be undone.
        const hidden = isHidden(current.project_id, index);
        const after = statusChange(current, 'done', Math.max(Date.now(), current.updated + 1));
        forget(id);
        setCompleting(true);
        const saved = await save(d => writeTask(d, current, after), 'task');
        setCompleting(false);
        const now = useWorkStore.getState().desk?.tasks?.find(item => item.id === id);
        if (!saved && now?.status !== 'done') return notSaved({ id, title: current.title, project_id: current.project_id, hidden, edit: true });
        if (!open.current) return;
        if (saved) useQuickLine.setState({ finished: { before: current, after, at: Date.now() } });
        settle();
    };
    const when = (at: number) => new Date(at).toLocaleString(dateLocale(t), { dateStyle: 'medium', timeStyle: 'short' });
    const draft = (kind: 'message' | 'followUp' | 'calendar') => {
        if (!current || changed(form) || stale) return;
        const deadline = dueLabel(current, now, t, true);
        const target = [current.title, deadline && t.bare('work.task.dueOn', { when: deadline })].filter(Boolean).join(' · ');
        // The user may edit this in the composer. No project links, owner
        // labels, private notes, or recipients are carried to the new chat.
        prepare(t.bare(`work.task.${kind}`, { title: target }), []);
    };
    return <form className="work-task-form" onSubmit={e => { e.preventDefault(); void submit(); }}
        onKeyDown={e => {
            if (e.key !== 'Enter' || !(e.ctrlKey || e.metaKey) || e.nativeEvent.isComposing) return;
            e.preventDefault();
            // The browser's own checks stop a half-typed date here too.
            e.currentTarget.requestSubmit();
        }}>
        <div className="work-editor-head">
            <h2>{t(archived ? 'work.tab.tasks' : current ? 'work.task.edit' : 'work.task.add')}</h2>
            <div className="work-actions">
                <button type="button" className="work-secondary" disabled={saving} onClick={cancel}>
                    {t(archived ? 'work.back' : 'work.cancel')}
                </button>
                {!archived && <button type="submit" className="work-primary" disabled={blocked || removing}>
                    {t('work.save')}
                </button>}
            </div>
        </div>
        {missing && <div className="work-status" role="alert">
            <p>{t('work.task.lost')}</p>
            <button type="button" className="work-secondary" onClick={() => {
                setCopying(true);
                setSubmitted(undefined);
                setAccepted(undefined);
                setNewId(crypto.randomUUID());
                setRemoving(false);
                setForm({ ...form, project: '', status: 'open' });
                dirty(true);
            }}>{t('work.task.copy')}</button>
        </div>}
        {stale && <div role="alert" className="work-status">
            <div><strong>{t('work.task.conflict')}</strong>
                <p><bdi>{current.title}</bdi> · {t(`work.task.${current.status}`)} · <bdi>{current.owner}</bdi></p>
                <p>{[current.planned_date, dueLabel(current, now, t, true)].filter(Boolean).join(' · ')}</p>
                <p className="work-note">{current.notes}</p>
            </div>
            <button type="button" className="work-secondary" onClick={() => setAccepted(current.updated)}>
                {t('work.useEdits')}
            </button>
        </div>}
        <fieldset className="work-fields" disabled={saving || completing || archived}>
            {parent && <p className="work-caption"><bdi>{project?.name}</bdi></p>}
            <label className="work-field">{t('work.task.title')}
                <input data-focus dir="auto" required maxLength={240} value={form.title} onChange={e => patch({ title: e.target.value })} />
            </label>
            {!parent &&
                <label className="work-field">{t('work.kind.project')}
                    <select required disabled={!!current && !missing} value={placed ? form.project : ''} onChange={e => patch({ project: e.target.value })}>
                        <option value="" disabled>{t.bare('work.task.select')}</option>
                        {projects.map(p => <option key={p.id} value={p.id}>{projectOption(p, projects, when)}</option>)}
                        {offerHome && <option value={home.id}>{home.name}</option>}
                    </select>
                </label>}
            <div className="work-task-fields">
                <label className="work-field">{t('work.task.plan')}
                    <input type="date" max="9999-12-31" value={form.plan} onChange={e => patch({ plan: e.target.value })} />
                </label>
                <label className="work-field">{t('work.task.due')}
                    <input type="date" max="9999-12-31" value={form.date} onChange={e => patch({ date: e.target.value, time: e.target.value ? form.time : '' })} />
                </label>
                {form.date && <label className="work-field">{t('work.task.time')}
                    <input type="time" value={form.time} onChange={e => patch({ time: e.target.value })} />
                </label>}
            </div>
            {invalidTime && <p role="alert">{t('work.task.invalidTime')}</p>}
            {form.date && form.plan > form.date && <p className="work-hint" role="status">{t('work.task.afterDue')}</p>}
            <details className="work-task-more" open={detailed}>
            <summary><ChevronRight size={15} />{t('work.task.more')}</summary>
            <div className="work-task-fields">
                <label className="work-field">{t('work.task.owner')}
                    <input dir="auto" maxLength={100} value={form.owner} aria-describedby="work-owner-help"
                        onChange={e => patch({ owner: e.target.value })} />
                </label>
                <label className="work-field">{t('work.task.status')}
                    <select value={form.status} onChange={e => patch({ status: e.target.value as WorkTask['status'] })}>
                        {(['open', 'waiting', 'done'] as const).map(s => <option key={s} value={s}>{t.bare(`work.task.${s}`)}</option>)}
                    </select>
                </label>
            </div>
            <p className="work-hint" id="work-owner-help">{t('work.task.local')}</p>
            <label className="work-field">{t('work.task.notes')}
                <textarea dir="auto" rows={2} maxLength={2000} value={form.notes} onChange={e => patch({ notes: e.target.value })} />
            </label>
            </details>
        </fieldset>
        {current && !missing && <>
            <p className="work-caption">{t('work.task.created', { when: when(current.created_at) })}
                {current.completed_at !== null && <> · {t('work.task.finished', { when: when(current.completed_at) })}</>}
            </p>
            {!archived && !missing && <div className="work-actions">
                {removing ? <>
                    <span role="alert">{t('work.task.confirm')}</span>
                    <button key="keep" className="work-secondary" type="button" autoFocus disabled={saving} onClick={() => { kept.current = true; setRemoving(false); }}>{t('work.cancel')}</button>
                    <button className="work-secondary" type="button" disabled={saving || stale} onClick={() => void remove()}>{t('work.task.remove')}</button>
                </> : <>
                    {!changed(form) && current.status !== 'done' && <>
                        <button type="button" disabled={saving || completing || stale} className="work-secondary" onClick={() => void complete()}>
                            <Check size={15} />{t('work.task.markDone')}
                        </button>
                        <button type="button" disabled={saving || stale} className="work-secondary" onClick={() => draft(current.status === 'waiting' ? 'followUp' : 'message')}>
                            <Mail size={15} />{t('work.task.follow')}
                        </button>
                        <button type="button" disabled={saving || stale} className="work-secondary" onClick={() => draft('calendar')}>
                            <CalendarDays size={15} />{t('work.task.find')}
                        </button>
                    </>}
                    <button key="delete" type="button" ref={focusKept} className="work-secondary work-task-delete" disabled={saving || completing || stale} onClick={() => setRemoving(true)}>
                        <Trash2 size={15} />{t('work.task.remove')}
                    </button>
                </>}
            </div>}
        </>}
    </form>;
}
