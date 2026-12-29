// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { dateLocale, type Translate } from '../i18n/translator';
import type { WorkDesk, WorkProject, WorkTask } from '../types/api.gen';

const pad = (n: number) => String(n).padStart(2, '0');

/** Input days are local calendar dates, never UTC-midnight strings. An actual
 * appointment or timed deadline keeps its instant across time zones. */
export function localDay(at: number, offset = 0) {
    const d = new Date(at);
    if (offset) d.setDate(d.getDate() + offset);
    return String(d.getFullYear()).padStart(4, '0') + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
}

export function localTime(at: number) {
    const d = new Date(at);
    return pad(d.getHours()) + ':' + pad(d.getMinutes());
}

export function timedDeadline(day: string, time: string): number | null {
    if (!day || !time) return null;
    const at = Date.parse(day + 'T' + time);
    // A spring-forward gap must never silently move a deadline.
    return Number.isFinite(at) && localDay(at) === day && localTime(at) === time ? at : null;
}

export function deadline(task: WorkTask) {
    if (task.due_at !== null) return task.due_at;
    if (!task.due_date) return Infinity;
    const d = new Date(task.due_date + 'T00:00');
    // Midnight tomorrow, even for 23/25-hour days.
    d.setHours(24, 0, 0, 0);
    return d.getTime();
}

export function taskDay(task: WorkTask) {
    return task.due_at === null ? task.due_date : localDay(task.due_at);
}

export function taskTiming(task: WorkTask, now: number) {
    const day = taskDay(task);
    const today = localDay(now);
    const due = deadline(task);
    const planned = task.planned_date;
    const late = task.status !== 'done' && due <= now;
    const todayDue = day === today;
    const plannedNow = !!planned && planned <= today;
    // Urgent deadlines stay ahead of the plan, including while waiting.
    const group = late ? 0 : todayDue ? 1 : plannedNow ? 2 : day || planned ? 3 : 4;
    const order = group <= 1 || !planned ? due : Math.min(due, Date.parse(planned + 'T00:00'));
    return { task, group, order, late, todayDue, plannedNow };
}

/** The headings a list is read by. A task planned for today sits with the
 * ones due today. Only a deadline, or a plan that has slipped, says its day. */
export const sections = ['late', 'today', 'today', 'upcoming', 'someday'] as const;

export type TimedTask = ReturnType<typeof taskTiming>;
export const byAgenda = (a: TimedTask, b: TimedTask) =>
    a.group - b.group || a.order - b.order || deadline(a.task) - deadline(b.task)
    || a.task.created_at - b.task.created_at || a.task.id.localeCompare(b.task.id);

export function dayLabel(day: string, now: number, t: Translate, absolute = false) {
    if (!absolute && day === localDay(now)) return t.bare('work.task.today');
    if (!absolute && day === localDay(now, 1)) return t.bare('work.task.tomorrow');
    if (!absolute && day === localDay(now, -1)) return t.bare('work.when.yesterday');
    const d = new Date(day + 'T12:00');
    return d.toLocaleDateString(dateLocale(t), { day: 'numeric', month: 'short',
        year: absolute || d.getFullYear() !== new Date(now).getFullYear() ? 'numeric' : undefined });
}

export function dueLabel(task: WorkTask, now: number, t: Translate, absolute = false) {
    const day = taskDay(task);
    if (!day) return '';
    const label = dayLabel(day, now, t, absolute);
    if (task.due_at === null) return label;
    return label + ' · ' + new Date(task.due_at).toLocaleTimeString(dateLocale(t),
        { hour: 'numeric', minute: '2-digit', timeZoneName: absolute ? 'short' : undefined });
}

/** The short date beside a task. The heading above it already says Overdue,
 * and a plan for today adds nothing under Today. */
export function dueText(task: WorkTask, now: number, t: Translate, late = false) {
    const day = taskDay(task);
    if (!day) return '';
    if (late) return dueLabel(task, now, t);
    const near = day === localDay(now) ? t.bare('work.reason.task')
        : day === localDay(now, 1) ? t.bare('work.task.dueTomorrow') : undefined;
    if (!near) return t.bare('work.task.dueOn', { when: dueLabel(task, now, t) });
    return task.due_at === null ? near : near + ' · ' + new Date(task.due_at).toLocaleTimeString(dateLocale(t),
        { hour: 'numeric', minute: '2-digit' });
}

export function progress(tasks: WorkTask[] = []) {
    const done = tasks.reduce((sum, task) => sum + Number(task.status === 'done'), 0);
    return { done, total: tasks.length };
}

export function tasksByProject(tasks: WorkTask[] = []) {
    const grouped = new Map<string, WorkTask[]>();
    for (const task of tasks) {
        const list = grouped.get(task.project_id);
        if (list) list.push(task);
        else grouped.set(task.project_id, [task]);
    }
    return grouped;
}

export function statusChange(task: WorkTask, status: WorkTask['status'], at: number): WorkTask {
    const updated = Math.max(task.updated + 1, at);
    return { ...task, status, updated, completed_at: status === 'done' ? task.completed_at ?? updated : null };
}

/** A mutation targets just one task in its parent project. The desktop store
 * serializes local edits and the API compares the workspace revision across
 * windows. Never use an owner label as an account or an access decision. */
export function writeTask(desk: WorkDesk, before: WorkTask | undefined, after: WorkTask | undefined): WorkDesk {
    const target = before ?? after;
    if (!target || !desk.projects.some(p => p.id === target.project_id && !p.archived))
        throw new Error('Project unavailable');
    const list = desk.tasks ?? [];
    const ix = list.findIndex(item => item.id === target.id);
    if ((before ? ix < 0 || list[ix].updated !== before.updated || list[ix].project_id !== before.project_id : ix !== -1)
        || (after && (after.id !== target.id || after.project_id !== target.project_id)))
        throw new Error('Task changed');
    const tasks = list.slice();
    if (!after) tasks.splice(ix, 1);
    else if (ix < 0) tasks.push(after);
    else tasks[ix] = after;
    const projects = desk.projects.map(p => p.id === target.project_id
        ? { ...p, updated: Math.max(p.updated + 1, after?.updated ?? Date.now()) } : p);
    return { ...desk, projects, tasks };
}

/** Write down one new task. `home` names the project that collects tasks
 * whose own project is gone or was never chosen. It is made when first needed.
 * A task must never land in a home its writer can't see. */
export function captureTask(desk: WorkDesk, task: WorkTask, home?: string, visible: (p: WorkProject) => boolean = () => true): WorkDesk {
    const own = desk.projects.find(p => p.id === task.project_id);
    if (home === undefined || (own && !own.archived)) return writeTask(desk, undefined, task);
    const place = homeProject(desk.projects.filter(visible), home);
    if (place) return writeTask(desk, undefined, { ...task, project_id: place.id });
    const project: WorkProject = {
        id: own ? crypto.randomUUID() : task.project_id, name: home, notes: '', next_step: '', updated: task.created_at, archived: false, links: [],
    };
    return writeTask({ ...desk, projects: [project, ...desk.projects] }, undefined, { ...task, project_id: project.id });
}

export function homeProject(projects: WorkProject[], name: string) {
    return projects.find(p => !p.archived && p.name === name);
}

export function newTask(title: string, project: string, plan: string | null, at = Date.now()): WorkTask {
    return {
        id: crypto.randomUUID(), project_id: project, title, owner: '', notes: '', status: 'open',
        planned_date: plan, due_date: null, due_at: null, created_at: at, updated: at, completed_at: null,
    };
}
