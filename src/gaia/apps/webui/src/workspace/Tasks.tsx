// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Check, ChevronRight, CornerUpLeft, X } from 'lucide-react';
import { dateLocale } from '../i18n/translator';
import { useT } from '../i18n/useT';
import type { WorkProject, WorkTask } from '../types/api.gen';
import { useWorkStore } from '../stores/workStore';
import { useDesk } from './deskContext';
import { WorkList, matchTerms, workHit } from './WorkParts';
import { sameProject, sourceKey } from './workModel';
import { QuickTask } from './QuickTask';
import { canShow, forget, isHidden, notSaved, useQuickLine, type Filed } from './quickLine';
import { Blank } from './ProjectStart';
import { byAgenda, dayLabel, dueText, localDay, progress, sections, statusChange, taskDay, taskTiming, writeTask, type TimedTask } from './taskModel';
import './Tasks.css';

const filters = ['open', 'today', 'upcoming', 'waiting', 'done'] as const;
type Filter = typeof filters[number];
/** Long enough to see the tick land before its row leaves the list. */
const SETTLE_MS = 320;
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
    const { task, late, plannedNow } = row;
    const slipped = !!task.planned_date && task.planned_date < localDay(now);
    const done = task.completed_at !== null;
    const due = dueText(task, now, t, late);
    return <span className="work-task-dates">
        {done && <span>{t('work.task.finished', {
            when: new Date(task.completed_at!).toLocaleString(dateLocale(t), { dateStyle: 'medium', timeStyle: 'short' }),
        })}</span>}
        {due && <span data-overdue={late || undefined}>{due}</span>}
        {!done && task.planned_date && (!plannedNow || (slipped && !late)) && task.planned_date !== taskDay(task)
            && <span>{t.bare('work.task.plannedOn', { when: dayLabel(task.planned_date, now, t) })}</span>}
    </span>;
}

/** An acknowledged edit that can be taken back. `before` is absent for a new task. */
interface Step extends Filed { before?: WorkTask; after: WorkTask }
/** A tick on its way to disk. The row keeps its place until it settles. */
interface Held { place: WorkTask; shown: WorkTask }

const DOUBLE_CLICK_MS = 600;

/** The project and agenda always address the same tasks. No shadow copies
 * in chats or automatic messages to the people named in them. */
export function Tasks({ project }: { project?: WorkProject }) {
    const t = useT();
    const { desk, index, now, query, save, navigate, returnFilter } = useDesk();
    const search = project ? '' : query;
    const [filter, setFilter] = useState<Filter>(() => filters.find(f => f === returnFilter) ?? 'open');
    const [steps, setSteps] = useState<Step[]>(() => {
        const { finished } = useQuickLine.getState();
        return finished && Date.now() - finished.at < 5000 ? [finished] : [];
    });
    useEffect(() => useQuickLine.setState({ finished: undefined }), []);
    const [opened] = useState(() => performance.now());
    const [held, setHeld] = useState<ReadonlyMap<string, Held>>(new Map());
    /** Just written down, newest first. They stay in sight at the top until the list is next opened. */
    const [fresh, setFresh] = useState<string[]>([]);
    const [landing, land] = useState<{ task?: string; row?: boolean }>();
    const ready = useWorkStore(s => s.sessionsReady);
    const latest = useRef(new Map<string, WorkTask>());
    const list = useRef<HTMLElement>(null);
    const known = useQuickLine(s => s.known);
    const again = index.library === 'checking';
    // A routine or failed check of the library must not empty the list under someone's hands.
    // `ready` and `known` decide what canShow answers.
    const projects = useMemo(() => project ? [project] : desk.projects.filter(p =>
        !p.archived && canShow(p, index)),
        [project, desk.projects, index, ready, known]); // eslint-disable-line react-hooks/exhaustive-deps
    const checking = !project && (!ready || again) && desk.projects.some(p => !p.archived && !projects.includes(p)
        && !p.links.some(link => index.restricted.has(sourceKey(link))) && desk.tasks?.some(task => task.project_id === p.id));
    const tasks = useMemo(() => {
        const allowed = new Set(projects.map(p => p.id));
        const matches = matchTerms(search);
        return (desk.tasks ?? []).filter(task => allowed.has(task.project_id)
            && matches(task.title, task.owner, task.notes, index.projects.get(task.project_id)?.name,
                taskDay(task) ?? '', task.planned_date ?? ''));
    }, [desk.tasks, projects, search, index]);
    const withheld = !project && ready && index.library === 'ready' && !search && desk.projects.some(p => !p.archived && !projects.includes(p)
        && desk.tasks?.some(task => task.project_id === p.id && task.status !== 'done'));
    const agenda = useMemo(() => tasks.map(task => taskTiming(held.get(task.id)?.place ?? task, now)), [tasks, held, now]);
    const rows = useMemo(() => {
        const listed = agenda.filter(row => includes(filter, row));
        if (filter === 'done') return listed.sort((a, b) => b.task.completed_at! - a.task.completed_at!);
        const age = (row: TimedTask) => { const at = fresh.indexOf(row.task.id); return at < 0 ? fresh.length : at; };
        return listed.sort((a, b) => age(a) - age(b) || byAgenda(a, b));
    }, [agenda, filter, fresh]);
    const order = useRef<string[]>([]);
    useEffect(() => { order.current = rows.map(row => row.task.id); }, [rows]);
    const recent = [...steps].reverse().find(({ after }) =>
        tasks.some(item => item.id === after.id && item.updated === after.updated));

    const settled = (id: string, after: WorkTask) => {
        if (latest.current.get(id) !== after) return false;
        latest.current.delete(id);
        setHeld(rows => {
            const next = new Map(rows);
            next.delete(id);
            return next;
        });
        return true;
    };
    const toggle = async (task: WorkTask) => {
        const place = held.get(task.id)?.place ?? task;
        const hidden = isHidden(task.project_id, index);
        const at = Math.max(Date.now(), task.updated + 1);
        // A second press before the first has settled puts back what was there.
        const done = task.status !== 'done';
        const after = place !== task && (place.status === 'done') === done ? { ...place, updated: at }
            : statusChange(task, done ? 'done' : 'open', at);
        latest.current.set(task.id, after);
        setHeld(rows => new Map(rows).set(task.id, { place, shown: after }));
        forget(task.id);
        const [saved] = await Promise.all([
            save(d => writeTask(d, task, after), 'task'),
            new Promise(resolve => window.setTimeout(resolve, SETTLE_MS)),
        ]);
        const box = Array.from(list.current?.querySelectorAll<HTMLElement>('[data-task]') ?? []).find(b => b.dataset.task === task.id);
        const mine = !!box && document.activeElement === box;
        const spot = order.current.indexOf(task.id);
        const next = order.current.slice(spot + 1).concat(order.current.slice(0, spot).reverse())
            .find(id => !latest.current.has(id));
        if (!settled(task.id, after)) return;
        // A lost reply or an untick can leave the task just as asked. Then nothing went wrong.
        if (!saved && useWorkStore.getState().desk?.tasks?.find(item => item.id === task.id)?.status !== after.status)
            return notSaved({ id: task.id, title: task.title, project_id: task.project_id, hidden, edit: true });
        if (after.status === place.status) return;
        setSteps(list => [...list, { before: place, after }]);
        // The ticked row leaves the list. Move on to the next one, as a finger would.
        if (mine) land({ task: next, row: true });
    };
    const undo = async (step: Step) => {
        const { before, after, list } = step;
        const hidden = isHidden(after.project_id, index);
        const back = before && { ...before, updated: Math.max(Date.now(), after.updated + 1) };
        setSteps(all => all.filter(other => other !== step));
        forget(after.id);
        land({});
        if (await save(d => {
            const next = writeTask(d, after, back);
            const others = next.tasks!.filter(item => item.project_id === after.project_id);
            // Take back the list this task made or restored, unless it has been used or changed since.
            const now = list && next.projects.find(p => p.id === after.project_id);
            if (!now || !sameProject(now, list.project)) return next;
            if (list.made && !others.length) return { ...next, projects: next.projects.filter(p => p !== now) };
            if (!list.made && others.every(item => item.updated < after.created_at))
                return { ...next, projects: next.projects.map(p => p === now ? { ...p, archived: true } : p) };
            return next;
        }, 'task')) return land({ task: back?.id, row: true });
        // Another window can already have removed the task this would take back.
        if (!before && !useWorkStore.getState().desk?.tasks?.some(item => item.id === after.id)) return;
        setSteps(list => [...list, step]);
        notSaved({ id: after.id, title: after.title, project_id: after.project_id, hidden, edit: true });
    };
    // Only when the focused control has gone. Never take the cursor from a
    // person who has already started something else.
    useLayoutEffect(() => {
        if (!landing || (document.activeElement !== document.body && document.activeElement !== list.current)) return;
        const boxes = Array.from(list.current?.querySelectorAll<HTMLElement>('[data-task]') ?? []);
        (boxes.find(b => b.dataset.task === landing.task)
            ?? list.current?.querySelector<HTMLElement>(landing.row ? '.work-task-undo button, .work-quick input' : '.work-task-undo button')
            // An undo is still on its way. Hold the place without opening a keyboard.
            ?? list.current)?.focus({ preventScroll: true });
    }, [landing]);
    if (project?.archived && !tasks.length) return null;
    const Heading = project ? 'h3' : 'h2';
    const Day = project ? 'h4' : 'h3';
    const counts = new Map(filters.map(f => [f, agenda.filter(row => includes(f, row)).length]));
    const shown = filters.filter(f => f === 'open' || f === filter || counts.get(f));
    return <section ref={list} tabIndex={-1} className="work-tasks"
        // The second press of a double-click on the page before this one is not meant for a task here.
        onClickCapture={e => { if (e.detail > 1 && performance.now() - opened < DOUBLE_CLICK_MS) e.stopPropagation(); }} aria-label={t('work.tab.tasks')} data-project={project ? true : undefined}>
        <div className="work-task-head">
            <Heading>{t('work.tab.tasks')}</Heading>
            <TaskProgress tasks={tasks} />
        </div>
        {!project?.archived && !search && <QuickTask project={project} onAdded={(task, filed) => {
            // Only leave the view the task was written in. A view chosen since then stays.
            setFilter(current => current === filter && !includes(filter, taskTiming(task, now)) ? 'open' : current);
            setFresh(list => [task.id, ...list]);
            // The new row can push the focused one off its page.
            land({ row: true });
            // The save can choose the project, so read back what it wrote.
            const after = useWorkStore.getState().desk?.tasks?.find(item => item.id === task.id);
            if (after) setSteps(list => [...list, { after, ...filed }]);
        }} />}
        {checking && (!ready || !tasks.length) && <p className="work-hint" role="status">{t('work.task.checking')}</p>}
        {!tasks.length ? !project && !checking && (search ? <p className="work-hint">{t('work.task.noMatches')}</p>
            : !withheld && <Blank print="planner">{t('work.task.start')}</Blank>) : <>
            {shown.length > 1 && <div className="work-task-filters" role="group" aria-label={t('work.task.show')}>
                {shown.map(f => <button type="button" key={f} aria-pressed={filter === f}
                    onClick={() => { setFilter(f); setSteps([]); setFresh([]); }}>
                    {t(`work.task.${f}`)} <span>{counts.get(f)}</span>
                </button>)}
            </div>}
            <WorkList key={search + ':' + filter} filter={filter} items={rows} newest={fresh[0]} rowId={row => 'task:' + row.task.id}
                page={project ? 6 : 24} empty={filter === 'open'
                    ? <span className="work-caught-up"><Check size={17} aria-hidden="true" />{t('work.task.caughtUp')}</span>
                    : t('work.task.noMatches')}>
                {(row, i) => {
                    const task = held.get(row.task.id)?.shown ?? row.task;
                    const done = task.status === 'done';
                    const meta = [!project && index.projects.get(task.project_id)?.name,
                        task.status === 'waiting' && t('work.task.waiting'), task.owner].filter(Boolean).join(' · ');
                    const headed = (item: TimedTask) => fresh.includes(item.task.id) ? 'added' : sections[item.group];
                    const section = filter === 'done' ? undefined : headed(row);
                    // Repeat the heading at the top of each page of a long list.
                    const starts = section && (i % (project ? 6 : 24) === 0 || headed(rows[i - 1]) !== section);
                    return <div className="work-task-entry" key={task.id}>
                        {starts && <Day className="work-task-day" data-overdue={section === 'late' || undefined}>{t(`work.task.${section}`)}</Day>}
                        <div className="work-row work-task-row" data-checked={done || undefined} data-fresh={task.id === fresh[0] || undefined}>
                            <button type="button" className="work-task-check" role="checkbox" data-task={task.id}
                                aria-checked={done} aria-label={t(done ? 'work.task.reopen' : 'work.task.check', { title: task.title })}
                                disabled={project?.archived} onClick={() => void toggle(task)}>
                                <span>{done && <Check size={14} strokeWidth={3} />}</span>
                            </button>
                            <button type="button" className="work-main" data-work-action="edit-task" disabled={held.has(task.id)}
                                onClick={() => navigate({ view: 'task', project: task.project_id, id: task.id })}>
                                <span className="work-row-text">
                                    <bdi>{workHit(task.title, search)}</bdi>
                                    {meta && <small><bdi>{workHit(meta, search)}</bdi></small>}
                                </span>
                                <TaskDates row={row} />
                                <ChevronRight size={14} />
                            </button>
                        </div>
                    </div>;
                }}
            </WorkList>
        </>}
        {withheld && <p className="work-hint">{t('work.task.withheld')}</p>}
        {recent && <div className="work-task-undo">
            <span role="status"><bdi>{recent.after.title}</bdi> · {t(recent.before ? `work.task.${recent.after.status}` : 'work.task.added')}</span>
            <button type="button" // The second press of a double-click must not take back another change.
                onClick={e => { if (e.detail < 2) void undo(recent); }}><CornerUpLeft size={14} />{t('work.undo')}</button>
            <button type="button" aria-label={t('work.dismiss')} onClick={() => setSteps([])}><X size={14} /></button>
        </div>}
    </section>;
}
