// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import type { Session } from '../../types';
import type { WorkDesk, WorkProject, WorkTask } from '../../types/api.gen';
import { tEn } from '../../i18n/translator';
import { suggestions } from '../suggestions';
import { workSources, type Activity } from '../workModel';
import { useWorkTime } from '../useWork';
import {
    byAgenda, dayLabel, deadline, localDay, localTime, progress, statusChange, taskTiming, timedDeadline,
    tasksByProject, writeTask,
} from '../taskModel';

const now = new Date(2026, 9, 16, 10).getTime();
const quiet: Activity = { drafts: new Set(), awaiting: {}, busy: new Set() };
const project: WorkProject = { id: 'launch', name: 'Launch', links: [], updated: now, archived: false, notes: '', next_step: '' };
const desk: WorkDesk = { revision: 0, projects: [project], choices: [], mode: 'personal', dismissed: [], watches: [] };
const task = (id: string, fields: Partial<WorkTask> = {}): WorkTask => ({
    id, project_id: project.id, title: 'Confirm budget', owner: 'Mina', notes: 'Never include this note',
    status: 'open', created_at: now - 2000, updated: now - 1000, completed_at: null,
    due_at: null, due_date: null, planned_date: null, ...fields,
});

describe('project agenda', () => {
    it('keeps whole days local, right through midnight, even across daylight saving changes', () => {
        for (const day of ['2026-03-08', '2026-10-25', '2026-11-01', '2028-02-29', '2026-12-31']) {
            const t = task('a', { due_date: day });
            const end = new Date(day + 'T23:59:59.999').getTime();
            expect(deadline(t)).toBe(end + 1);
            expect(taskTiming(t, end).late).toBe(false);
            expect(taskTiming(t, end + 1).late).toBe(true);
            expect(dayLabel(day, end, tEn)).toBe('Today');
            expect(localDay(end, 1)).toBe(localDay(end + 1));
        }
    });

    it('rejects a nonexistent wall-clock time and keeps the time the person chose', () => {
        expect(timedDeadline('2026-02-29', '12:30')).toBeNull();
        expect(timedDeadline('2028-02-29', '24:01')).toBeNull();
        expect(timedDeadline('2026-10-16', '10:00')).toBe(now);
        expect(localTime(now)).toBe('10:00');
        // America/Los_Angeles and other zones advancing through 02:30.
        const day = '2026-03-08';
        const date = new Date(day + 'T02:30');
        expect(timedDeadline(day, '02:30')).toBe(date.getHours() === 2 ? date.valueOf() : null);
    });

    it('orders overdue, today, planned, future and unscheduled work, retaining waiting deadlines', () => {
        const list = [
            task('anytime'), task('next', { due_date: localDay(now, 1) }),
            task('waiting', { status: 'waiting', due_at: now - 1 }),
            task('planned', { due_date: localDay(now, 2), planned_date: localDay(now) }),
            task('today', { due_date: localDay(now) }), task('timed', { due_at: now + 10 }),
        ];
        const rows = list.map(t => taskTiming(t, now)).sort(byAgenda);
        expect(rows.map(r => r.task.id)).toEqual(['waiting', 'timed', 'today', 'planned', 'next', 'anytime']);
        expect(rows[3].late).toBe(false);
    });

    it('keeps completion time on edits, one task identity on reopen, and no new access', () => {
        const original = task('cover', { status: 'waiting', due_at: now - 200 });
        const first = writeTask(desk, undefined, original);
        const done = statusChange(original, 'done', now);
        const second = writeTask(first, original, done);
        expect(second.tasks).toEqual([{ ...original, status: 'done', updated: now, completed_at: now }]);
        expect(statusChange({ ...done, owner: 'Kai' }, 'done', now + 1000).completed_at).toBe(now);
        expect(first.tasks?.[0]).toBe(original);
        expect(taskTiming(done, now).late).toBe(false);
        const reopened = statusChange(done, 'open', now + 1);
        const third = writeTask(second, done, reopened);
        expect(third.tasks?.[0]).toMatchObject({ id: original.id, due_at: now - 200, completed_at: null, status: 'open' });
        expect(third.projects[0].links).toEqual([]);
        expect(writeTask(third, reopened, undefined).tasks).toEqual([]);
    });

    it('refuses stale edits, duplicates, missing projects, archived projects and cross-project rewrites', () => {
        const a = task('a');
        const before = writeTask(desk, undefined, a);
        expect(() => writeTask(before, undefined, a)).toThrow();
        expect(() => writeTask(before, { ...a, updated: a.updated - 1 }, undefined)).toThrow();
        expect(() => writeTask(before, a, { ...a, project_id: 'other' })).toThrow();
        expect(() => writeTask({ ...before, projects: [] }, a, undefined)).toThrow();
        expect(() => writeTask({ ...before, projects: [{ ...project, archived: true }] }, a, undefined)).toThrow();
    });

    it('uses the existing one-shot timer for the next actual deadline', () => {
        vi.useFakeTimers();
        vi.setSystemTime(now);
        const data = { ...desk, tasks: [task('a', { due_at: now + 200 }), task('b', { due_at: now + 300 })] };
        const { result, unmount } = renderHook(() => useWorkTime(data));
        try {
            act(() => vi.advanceTimersByTime(199));
            expect(result.current).toBe(now);
            act(() => vi.advanceTimersByTime(1));
            expect(result.current).toBe(now + 200);
            act(() => vi.advanceTimersByTime(100));
            expect(result.current).toBe(now + 300);
        } finally {
            unmount();
            vi.useRealTimers();
        }
    });
});

describe('project tasks on Home', () => {
    const first = task('first', { due_at: now - 1, status: 'waiting' });
    const second = task('second', { title: 'Ask the editor', planned_date: localDay(now) });
    const data = { ...desk, tasks: [second, first] };
    function home(d: WorkDesk, sessions: Session[] = [], activity = quiet) {
        return suggestions(workSources(sessions, [], [], d.projects), d, activity, now);
    }

    it('shows one priority task below a real question without including names or notes', () => {
        const chat = { id: 'inbox', title: 'Decide', message_count: 2, updated_at: new Date(now).toISOString(), document_ids: [] } as unknown as Session;
        const cards = home(data, [chat], { ...quiet, awaiting: { inbox: 'question' } });
        expect(cards.map(c => c.reason)).toEqual(['input', 'task']);
        expect(cards[1]).toMatchObject({ id: 'launch', title: first.title, detail: project.name, agenda: 'late' });
        expect(JSON.stringify(cards)).not.toContain(first.notes);
        expect(JSON.stringify(cards)).not.toContain(first.owner);
        expect(home({ ...data, dismissed: [cards[1].key] })[0].title).toBe(second.title);
        expect(home({ ...data, tasks: [statusChange(first, 'done', now), second] })[0].agenda).toBe('plan');
    });

    it('respects archive, hide and set aside, but not a dismissed project card or a deleted chat', () => {
        const hidden: WorkDesk[] = [
            { ...data, mode: 'examples' }, { ...data, mode: 'hidden' },
            { ...data, projects: [{ ...project, archived: true }] },
            { ...data, watches: [{ kind: 'project', id: 'launch', note: '', seen: '', due: now + 300, shelved: true, paused: false }] },
        ];
        for (const d of hidden) expect(home(d).some(s => s.reason === 'task')).toBe(false);
        const stillDue: WorkDesk[] = [
            { ...data, dismissed: ['project:launch', 'done:project:launch:' + project.updated] },
            { ...data, projects: [{ ...project, links: [{ kind: 'chat', id: 'deleted', message_id: null }] }] },
        ];
        for (const d of stillDue) expect(home(d).some(s => s.reason === 'task')).toBe(true);
    });

    it('puts one next action on Home with five thousand tasks and five hundred projects', () => {
        const projects = Array.from({ length: 500 }, (_, i) => ({ ...project, id: 'p' + i }));
        const tasks = Array.from({ length: 5000 }, (_, i) => task(String(i), {
            project_id: 'p' + (i % 500), due_at: now + 4999 - i, title: 'Item ' + i,
        }));
        const groups = tasksByProject(tasks);
        expect(groups.size).toBe(500);
        expect(progress(groups.get('p499'))).toEqual({ done: 0, total: 10 });
        const cards = home({ ...desk, projects, tasks });
        expect(cards[0]).toMatchObject({ title: 'Item 4999', id: 'p499' });
        expect(cards.filter(c => c.reason === 'task')).toHaveLength(1);
        expect(cards.length).toBeLessThanOrEqual(30);
    });
});
