// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/** A filled-in My work, for layout checks and reviews. Fixture data only. */

import type { Page } from '@playwright/test';

import type { WorkDesk, WorkProject, WorkTask } from '../src/types/api.gen';
import { NOW, SESSIONS } from './fixtures';

const DAY = 86_400_000;
const iso = (daysAgo: number) => new Date(NOW.getTime() - daysAgo * DAY).toISOString();
const uuid = (group: string, n: number) => group + '0000000-0000-4000-8000-' + String(n).padStart(12, '0');

/** A local calendar day, `offset` days from the fixture's today. */
export function calendarDay(offset: number): string {
    const d = new Date(NOW);
    d.setDate(d.getDate() + offset);
    return [d.getFullYear(), String(d.getMonth() + 1).padStart(2, '0'), String(d.getDate()).padStart(2, '0')].join('-');
}

const chat = (n: number, title: string, daysAgo: number, docs: string[] = [], extra = {}) => ({
    ...SESSIONS[0], id: uuid('a', n), title, updated_at: iso(daysAgo), created_at: iso(daysAgo + 1),
    document_ids: docs, unread: false, last_run_status: null, pinned: false, ...extra,
});
const file = (id: string, name: string, folder: string) => ({
    id, filename: name, filepath: 'C:/' + folder + '/' + name, file_size: 48_213, chunk_count: 4,
    indexed_at: iso(1), last_accessed_at: iso(1), indexing_status: 'complete', sessions_using: 1,
});
const task = (n: number, project: WorkProject, title: string, extra: Partial<WorkTask> = {}): WorkTask => ({
    id: uuid('b', n), project_id: project.id, title, owner: '', notes: '', status: 'open',
    planned_date: null, due_date: null, due_at: null, created_at: NOW.getTime() - 5 * DAY,
    updated: NOW.getTime() - n * 1000, completed_at: null, ...extra,
});
const project = (n: number, name: string, extra: Partial<WorkProject> = {}): WorkProject => ({
    id: uuid('c', n), name, next_step: '', notes: '', links: [], archived: false, updated: NOW.getTime() - n * DAY, ...extra,
});
const link = (kind: 'chat' | 'document', id: string) => ({ kind, id, message_id: null });

export const WORK_CHATS = [
    chat(1, 'Autumn launch plan', 0.1, ['plan']),
    chat(2, 'Launch email copy', 0.3, ['plan']),
    chat(3, 'Kitchen renovation quotes', 1, ['quote']),
    chat(4, 'Q3 budget review', 1.2, [], { unread: true, last_run_status: 'done' }),
    chat(5, 'Half marathon training', 2),
    chat(6, 'خطة رحلة الربيع', 3),
    chat(7, 'Interview prep: product designer', 4),
    chat(8, 'Compare health plans', 6),
];
export const WORK_FILES = [
    file('plan', 'Launch plan.docx', 'Work/Launch'),
    file('quote', 'Kitchen quote - Ridgeway.pdf', 'Home/Renovation'),
    file('budget', 'Q3 budget.xlsx', 'Work/Finance'),
];

const release = project(1, 'Autumn release', {
    next_step: 'Confirm the launch date with Ravi',
    notes: 'Price stays the same until launch.\nInvite twelve beta teams.',
    links: [link('chat', uuid('a', 1)), link('chat', uuid('a', 2)), link('document', 'plan')],
});
const kitchen = project(2, 'Kitchen renovation', { links: [link('chat', uuid('a', 3)), link('document', 'quote')] });

/** Overdue, due today, planned, upcoming, undated, waiting and finished tasks, long and short. */
export function fullDesk(): WorkDesk {
    return structuredClone({
        revision: 3, mode: 'personal' as const, choices: [], dismissed: [],
        projects: [release, kitchen, project(3, 'Move to Austin', { archived: true })],
        watches: [
            { kind: 'chat' as const, id: uuid('a', 8), seen: '', due: NOW.getTime() - 3_600_000, paused: false, shelved: false, note: 'Enrollment closes Friday' },
            { kind: 'document' as const, id: 'budget', seen: 'earlier', due: null, paused: false, shelved: false, note: '' },
        ],
        tasks: [
            task(1, release, 'Send beta invites', { due_date: calendarDay(-1) }),
            task(2, kitchen, 'Call Ridgeway about the countertop lead time and ask whether the sink can ship earlier', { due_date: calendarDay(0), owner: 'Sam' }),
            task(3, release, 'Draft the press release', { planned_date: calendarDay(0) }),
            task(4, release, 'Confirm speaker notes', { owner: 'Ravi', status: 'waiting', planned_date: calendarDay(0), due_at: NOW.getTime() + 2 * DAY }),
            task(5, kitchen, 'اختيار البلاط', { planned_date: calendarDay(3) }),
            task(6, kitchen, 'Measure the pantry'),
            task(7, release, 'Book the demo room', { status: 'done', completed_at: NOW.getTime() - DAY, due_date: calendarDay(0) }),
        ],
    });
}

export const emptyDesk = (): WorkDesk => ({ revision: 0, mode: 'personal', projects: [], watches: [], choices: [], dismissed: [], tasks: [] });

export interface WorkScene {
    desk?: WorkDesk;
    chats?: unknown[];
    files?: unknown[];
    /** Runs before a save. Wait here for a slow disk, or return a status to refuse it. */
    onSave?: (body: WorkDesk, desk: WorkDesk) => Promise<{ status: number } | void>;
}

/** Serve My work from memory, checking revisions the way the backend does. */
export async function withWork(page: Page, scene: WorkScene = {}): Promise<{ desk: WorkDesk; saves: number }> {
    const state = { desk: scene.desk ?? fullDesk(), saves: 0 };
    const chats = scene.chats ?? WORK_CHATS;
    const files = scene.files ?? WORK_FILES;
    await page.route((u) => u.pathname === '/api/sessions', (r) =>
        r.request().method() === 'GET' ? r.fulfill({ json: { sessions: chats, total: chats.length } }) : r.fallback());
    await page.route((u) => u.pathname === '/api/documents', (r) => r.request().method() === 'GET'
        ? r.fulfill({ json: { documents: files, total: files.length, total_size_bytes: 1, total_chunks: 1 } }) : r.fallback());
    await page.route((u) => u.pathname === '/api/my-work', async (r) => {
        if (r.request().method() === 'PUT') {
            const body: WorkDesk = r.request().postDataJSON();
            const refused = await scene.onSave?.(body, state.desk);
            if (refused) return r.fulfill({ status: refused.status, json: { detail: 'refused' } });
            if (body.revision !== state.desk.revision) return r.fulfill({ status: 409, json: { detail: 'stale' } });
            state.desk = { ...body, revision: body.revision + 1 };
            state.saves++;
        }
        await r.fulfill({ json: state.desk });
    });
    await page.route((u) => u.pathname === '/api/memory/settings', (r) => r.fulfill({ json: { memory_enabled: true } }));
    await page.route((u) => u.pathname === '/api/my-work/chats/search', (r) =>
        r.fulfill({ json: { results: [], truncated: false, query: r.request().postDataJSON().text } }));
    await page.route((u) => u.pathname === '/api/my-work/exchanges', (r) => r.fulfill({ json: { items: [], before: null } }));
    await page.route((u) => u.pathname.startsWith('/api/my-work/creations'), (r) =>
        r.fulfill({ json: { items: [], before: null, unreadable: 0 } }));
    return state;
}
