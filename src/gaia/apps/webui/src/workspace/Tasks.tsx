// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Check, ChevronRight, CornerUpLeft, Plus, X } from 'lucide-react';
import { dateLocale } from '../i18n/translator';
import { useT } from '../i18n/useT';
import type { WorkProject, WorkTask } from '../types/api.gen';
import { useDesk } from './deskContext';
import { WorkList, matchTerms, workHit } from './WorkParts';
import { searchableProject } from './workModel';
import { byAgenda, dayLabel, dueLabel, progress, statusChange, taskDay, taskTiming, writeTask, type TimedTask } from './taskModel';
import './Tasks.css';

const filters = ['open', 'today', 'upcoming', 'waiting', 'done'] as const;
type Filter = typeof filters[number];
function includes(filter: Filter, row: TimedTask) {
    if (filter === 'done') return row.task.status === 'done';
    if (row.task.status === 'done') return false;
    if (filter === 'today') return row.group <= 2;
    if (filter === 'upcoming') return row.group === 3;
    if (filter === 'waiting') return row.task.status === 'waiting';
    return true;
}

export function TaskProgress({ tasks }: { tasks: WorkTask[] }) {
    const t = useT();
    const { done, total } = progress(tasks);
    if (!total) return null;
    const label = t('work.task.progress', { done, total });
    return <span className="work-task-progress" title={label}>
        <span className="work-task-meter" aria-hidden="true">
            <span style={{ transform: 'scaleX(' + done / total + ')' }} />
        </span>
        <span aria-label={label}>{done}/{total}</span>
    </span>;
}

function TaskDates({ row }: { row: TimedTask }) {
    const t = useT();
    const { now } = useDesk();
    const { task, late } = row;
    const done = task.completed_at !== null;
    const due = dueLabel(task, now, t, done);
    return <span className="work-task-dates">
        {done && <span>{t('work.task.finished', {
            when: new Date(task.completed_at!).toLocaleString(dateLocale(t), { dateStyle: 'medium', timeStyle: 'short' }),
        })}</span>}
        {due && <span data-late={late || undefined}>
            {t(late ? 'work.task.overdue' : 'work.task.dueOn', { when: due })}
        </span>}
        {!done && task.planned_date && task.planned_date !== taskDay(task)
            && <span>{t('work.task.plannedOn', { when: dayLabel(task.planned_date, now, t) })}</span>}
    </span>;
}

/** The project and agenda always address the same tasks. No shadow copies
 * in chats or automatic messages to the people named in them. */
export function Tasks({ project }: { project?: WorkProject }) {
    const t = useT();
    const { desk, index, now, query, save, saving, navigate, returnFilter } = useDesk();
    const search = project ? '' : query;
    const [filter, setFilter] = useState<Filter>(() => filters.find(f => f === returnFilter) ?? 'open');
    const [undo, setUndo] = useState<{ before: WorkTask; after: WorkTask }>();
    const list = useRef<HTMLElement>(null);
    const restore = useRef<string | null>(null);
    const projects = useMemo(() => project ? [project] : desk.projects.filter(p =>
        !p.archived && searchableProject(p, index)), [project, desk.projects, index]);
    const tasks = useMemo(() => {
        const allowed = new Set(projects.map(p => p.id));
        const matches = matchTerms(search);
        return (desk.tasks ?? []).filter(task => allowed.has(task.project_id)
            && matches(task.title, task.owner, task.notes, index.projects.get(task.project_id)?.name,
                taskDay(task) ?? '', task.planned_date ?? ''));
    }, [desk.tasks, projects, search, index]);
    const agenda = useMemo(() => tasks.map(task => taskTiming(task, now)), [tasks, now]);
    const rows = useMemo(() => agenda.filter(row => includes(filter, row)).sort(filter === 'done'
        ? (a, b) => b.task.completed_at! - a.task.completed_at! : byAgenda), [agenda, filter]);
    const recent = undo && tasks.some(item => item.id === undo.after.id && item.updated === undo.after.updated) ? undo : null;
    const change = async (task: WorkTask, reverse = false) => {
        const after = reverse && recent ? { ...recent.before, updated: Math.max(Date.now(), task.updated + 1) }
            : statusChange(task, task.status === 'done' ? 'open' : 'done', Date.now());
        const opener = document.activeElement;
        if (!await save(d => writeTask(d, task, after))) return;
        // Disabling the pressed control can leave focus on the body. Do not
        // move it back if the person has already started another interaction.
        if (document.activeElement === opener || document.activeElement === document.body)
            restore.current = reverse ? task.id : 'undo';
        setUndo(reverse ? undefined : { before: task, after });
    };
    useLayoutEffect(() => {
        if (saving || !restore.current) return;
        const target = restore.current;
        restore.current = null;
        if (document.activeElement !== document.body && !list.current?.contains(document.activeElement)) return;
        const button = target === 'undo' ? list.current?.querySelector<HTMLButtonElement>('.work-task-undo button')
            : Array.from(list.current?.querySelectorAll<HTMLButtonElement>('[data-task]') ?? []).find(b => b.dataset.task === target);
        (button ?? list.current?.querySelector<HTMLButtonElement>('[aria-pressed="true"]'))?.focus({ preventScroll: true });
    }, [undo, saving]);
    if (project?.archived && !tasks.length) return null;
    const Heading = project ? 'h3' : 'h2';
    return <section ref={list} className="work-tasks" aria-label={t('work.tab.tasks')} data-project={project ? true : undefined}>
        <div className="work-task-head">
            <Heading>{t('work.tab.tasks')}</Heading>
            <TaskProgress tasks={tasks} />
            {!project?.archived && <button type="button" className={project ? 'work-secondary' : 'work-primary'}
                disabled={saving} onClick={() => navigate(projects.length
                    ? { view: 'task', project: project?.id } : { view: 'edit' })}>
                <Plus size={15} />{t(projects.length ? 'work.task.add' : 'work.newProject')}
            </button>}
        </div>
        {!tasks.length ? !project && <p className="work-hint">
            {t(search ? 'work.task.noMatches' : projects.length ? 'work.task.empty' : 'work.task.start')}
        </p> : <>
            <div className="work-task-filters" role="group" aria-label={t('work.task.show')}>
                {filters.map(f => <button type="button" key={f} aria-pressed={filter === f}
                    onClick={() => { setFilter(f); setUndo(undefined); }}>
                    {t(`work.task.${f}`)} <span>{agenda.filter(row => includes(f, row)).length}</span>
                </button>)}
            </div>
            <WorkList key={search + ':' + filter} filter={filter} items={rows} rowId={row => 'task:' + row.task.id}
                page={project ? 6 : 24} empty={t(filter === 'open' ? 'work.task.caughtUp' : 'work.task.noMatches')}>
                {row => {
                    const task = row.task;
                    const done = task.status === 'done';
                    const meta = [!project && index.projects.get(task.project_id)?.name,
                        task.status === 'waiting' && t('work.task.waiting'), task.owner].filter(Boolean).join(' · ');
                    return <div className="work-row work-task-row" key={task.id} data-checked={done || undefined}>
                        <button type="button" className="work-task-check" role="checkbox" data-task={task.id}
                            aria-checked={done} aria-label={t(done ? 'work.task.reopen' : 'work.task.check', { title: task.title })}
                            disabled={saving || project?.archived} onClick={() => void change(task)}>
                            <span>{done && <Check size={14} strokeWidth={3} />}</span>
                        </button>
                        <button type="button" className="work-main" data-work-action="edit-task"
                            onClick={() => navigate({ view: 'task', project: task.project_id, id: task.id })}>
                            <span className="work-row-text">
                                <bdi>{workHit(task.title, search)}</bdi>
                                {meta && <small><bdi>{workHit(meta, search)}</bdi></small>}
                            </span>
                            <TaskDates row={row} />
                            <ChevronRight size={14} className="work-back" />
                        </button>
                    </div>;
                }}
            </WorkList>
            {recent && <div className="work-task-undo">
                <span role="status"><bdi>{recent.after.title}</bdi> · {t(`work.task.${recent.after.status}`)}</span>
                <button type="button" disabled={saving} onClick={() => void change(recent.after, true)}>
                    <CornerUpLeft size={14} />{t('work.undo')}
                </button>
                <button type="button" aria-label={t('work.dismiss')} onClick={() => setUndo(undefined)}><X size={14} /></button>
            </div>}
        </>}
    </section>;
}
