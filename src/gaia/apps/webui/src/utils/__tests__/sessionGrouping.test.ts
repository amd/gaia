// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { groupSessionsByRecency, groupSessionsForList, listedParent, sessionRowStatus, type LiveRuns } from '../sessionGrouping';
import type { Session } from '../../types';

// Local time, so day boundaries match the function's calendar-day math in any TZ.
const NOW = new Date(2026, 8, 29, 12, 0, 0);

function at(id: string, date: Date | string): Session {
    return {
        id,
        title: id,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: typeof date === 'string' ? date : date.toISOString(),
        model: '',
        system_prompt: null,
        message_count: 1,
        document_ids: [],
    };
}

const daysAgo = (n: number, hour = 12) => new Date(2026, 8, 29 - n, hour, 0, 0);

describe('groupSessionsByRecency', () => {
    it('buckets by calendar day relative to now', () => {
        const groups = groupSessionsByRecency([
            at('today-early', new Date(2026, 8, 29, 0, 1)),
            at('yesterday-late', new Date(2026, 8, 28, 23, 59)),
            at('three-days', daysAgo(3)),
            at('twenty-days', daysAgo(20)),
            at('ninety-days', daysAgo(90)),
        ], NOW);

        expect(groups.map((g) => [g.label, g.sessions.map((s) => s.id)])).toEqual([
            ['Today', ['today-early']],
            ['Yesterday', ['yesterday-late']],
            ['Previous 7 days', ['three-days']],
            ['Previous 30 days', ['twenty-days']],
            ['Older', ['ninety-days']],
        ]);
    });

    it('puts the 7- and 30-day edges in the nearer bucket', () => {
        const groups = groupSessionsByRecency([
            at('seven', daysAgo(7, 0)),
            at('thirty', daysAgo(30, 0)),
        ], NOW);
        expect(groups.map((g) => g.label)).toEqual(['Previous 7 days', 'Previous 30 days']);
    });

    it('orders newest first within a bucket', () => {
        const [today] = groupSessionsByRecency([
            at('morning', new Date(2026, 8, 29, 8)),
            at('noon', new Date(2026, 8, 29, 11)),
            at('dawn', new Date(2026, 8, 29, 5)),
        ], NOW);
        expect(today.sessions.map((s) => s.id)).toEqual(['noon', 'morning', 'dawn']);
    });

    it('drops empty buckets and handles no chats', () => {
        expect(groupSessionsByRecency([], NOW)).toEqual([]);
        expect(groupSessionsByRecency([at('a', daysAgo(2))], NOW).map((g) => g.label)).toEqual(['Previous 7 days']);
    });

    it('files an unparseable timestamp under Older', () => {
        const groups = groupSessionsByRecency([at('bad', 'not a date')], NOW);
        expect(groups).toEqual([{ label: 'Older', sessions: [expect.objectContaining({ id: 'bad' })] }]);
    });

    it('does not mutate the input order', () => {
        const input = [at('old', daysAgo(40)), at('new', daysAgo(0))];
        groupSessionsByRecency(input, NOW);
        expect(input.map((s) => s.id)).toEqual(['old', 'new']);
    });
});

describe('groupSessionsForList (#5221)', () => {
    const idle: LiveRuns = { running: [], queued: [], awaiting: {}, prompting: [] };

    it('puts Needs you, then Pinned, ahead of recency; each chat appears once', () => {
        const sessions = [
            { ...at('waiting-pinned', NOW), pinned: true }, { ...at('pinned', NOW), pinned: true }, at('plain', NOW),
        ];
        const groups = groupSessionsForList(sessions, { ...idle, awaiting: { 'waiting-pinned': 'permission' } }, { now: NOW });
        expect(groups.map((g) => [g.label, g.sessions.map((s) => s.id)])).toEqual([
            ['Needs you', ['waiting-pinned']],
            ['Pinned', ['pinned']],
            ['Today', ['plain']],
        ]);
    });

    it('hides eval and scheduled runs unless asked', () => {
        const sessions = [at('mine', NOW), { ...at('ev', NOW), kind: 'eval' as const }, { ...at('sc', NOW), kind: 'scheduled' as const }];
        expect(groupSessionsForList(sessions, idle, { now: NOW }).flatMap((g) => g.sessions.map((s) => s.id))).toEqual(['mine']);
        expect(groupSessionsForList(sessions, idle, { now: NOW, showAutomated: true })[0].sessions).toHaveLength(3);
    });

    it('a pause on the user outranks queued and running', () => {
        const s = at('x', NOW);
        expect(sessionRowStatus(s, { ...idle, running: ['x'], queued: ['x'], prompting: ['x'] })).toBe('waiting');
        expect(sessionRowStatus(s, { ...idle, running: ['x'], queued: ['x'] })).toBe('queued');
        expect(sessionRowStatus({ ...s, last_run_status: 'stopped' }, idle)).toBe('done');
        expect(sessionRowStatus(s, idle)).toBeNull();
    });
});

describe('groupSessionsForList: child sessions', () => {
    const idle: LiveRuns = { running: [], queued: [], awaiting: {}, prompting: [] };
    const child = (id: string, parent: string, created: string, updated: Date = NOW): Session => ({
        ...at(id, updated), parent_session_id: parent, created_at: created,
    });
    const shape = (groups: ReturnType<typeof groupSessionsForList>) =>
        groups.map((g) => [g.label, g.sessions.map((s) => (g.nested.has(s.id) ? `  ${s.id}` : s.id))]);

    it('lists children under their parent, oldest first, and not in their own recency group', () => {
        const sessions = [
            at('parent', daysAgo(1)),
            child('second', 'parent', '2026-09-29T10:00:00Z'),
            child('first', 'parent', '2026-09-29T09:00:00Z', daysAgo(5)),
            at('other', NOW),
        ];
        expect(shape(groupSessionsForList(sessions, idle, { now: NOW }))).toEqual([
            ['Today', ['other']],
            ['Yesterday', ['parent', '  first', '  second']],
        ]);
    });

    it('keeps a child waiting on the user in Needs you, not under its parent', () => {
        const sessions = [at('parent', NOW), child('asks', 'parent', '2026-09-29T09:00:00Z'), child('runs', 'parent', '2026-09-29T10:00:00Z')];
        const groups = groupSessionsForList(sessions, { ...idle, running: ['runs'], prompting: ['asks'] }, { now: NOW });
        expect(shape(groups)).toEqual([
            ['Needs you', ['asks']],
            ['Today', ['parent', '  runs']],
        ]);
    });

    it('lists a child whose parent is gone or hidden as an ordinary chat', () => {
        const sessions = [
            child('orphan', 'deleted', '2026-09-29T09:00:00Z'),
            { ...at('sched', NOW), kind: 'scheduled' as const },
            child('of-sched', 'sched', '2026-09-29T09:00:00Z'),
        ];
        expect(shape(groupSessionsForList(sessions, idle, { now: NOW }))).toEqual([['Today', ['orphan', 'of-sched']]]);
        expect(shape(groupSessionsForList(sessions, idle, { now: NOW, showAutomated: true }))).toEqual([
            ['Today', ['orphan', 'sched', '  of-sched']],
        ]);
    });

    it('follows a pinned parent into Pinned, and never pins a child itself', () => {
        const sessions = [
            { ...at('parent', daysAgo(3)), pinned: true },
            { ...child('kid', 'parent', '2026-09-29T09:00:00Z'), pinned: true },
            { ...child('orphan', 'gone', '2026-09-29T09:00:00Z'), pinned: true },
        ];
        expect(shape(groupSessionsForList(sessions, idle, { now: NOW }))).toEqual([
            ['Pinned', ['parent', '  kid']],
            ['Today', ['orphan']],
        ]);
    });

    it('stays flat when not nesting (search results)', () => {
        const sessions = [at('parent', daysAgo(1)), child('kid', 'parent', '2026-09-29T09:00:00Z')];
        expect(shape(groupSessionsForList(sessions, idle, { now: NOW, nest: false }))).toEqual([
            ['Today', ['kid']],
            ['Yesterday', ['parent']],
        ]);
    });

    it('nests one level only', () => {
        const byId = new Map([
            ['a', at('a', NOW)],
            ['b', child('b', 'a', '2026-09-29T09:00:00Z')],
            ['c', child('c', 'b', '2026-09-29T09:00:00Z')],
            ['self', child('self', 'self', '2026-09-29T09:00:00Z')],
        ]);
        expect(listedParent(byId.get('b')!, byId)?.id).toBe('a');
        expect(listedParent(byId.get('c')!, byId)).toBeUndefined();
        expect(listedParent(byId.get('self')!, byId)).toBeUndefined();
    });
});
