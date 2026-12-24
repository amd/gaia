// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { groupSessionsByRecency, groupSessionsForList, sessionRowStatus, type LiveRuns } from '../sessionGrouping';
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

    it("groups a repository's chats under its name, the repository last worked in first", () => {
        const sessions = [
            at('plain', daysAgo(0)), at('gaia-old', daysAgo(6)), at('gaia-stale', daysAgo(9)), at('widgets', daysAgo(1)), at('gaia-new', daysAgo(2)),
            { ...at('gaia-pinned', daysAgo(3)), pinned: true },
        ];
        const repoOf = (id: string) => (id.startsWith('gaia') ? { root: '/code/gaia', name: 'gaia' } : id === 'widgets' ? { root: '/code/widgets', name: 'widgets' } : undefined);
        const groups = groupSessionsForList(sessions, idle, { now: NOW, repoOf });
        expect(groups.map((g) => [g.repo ?? g.label, g.sessions.map((s) => s.id)])).toEqual([
            ['Pinned', ['gaia-pinned']],
            ['widgets', ['widgets']],
            ['gaia', ['gaia-new', 'gaia-old']],
            ['Today', ['plain']],
            // A chat left alone for over a week is found by its date, not under its repository.
            ['Previous 30 days', ['gaia-stale']],
        ]);
    });

    it('keeps two repositories of the same name apart, each with its folder', () => {
        const sessions = [at('a', daysAgo(0)), at('b', daysAgo(1)), at('c', daysAgo(2)), at('d', daysAgo(2))];
        const roots: Record<string, string> = { a: 'C:\\work\\api', b: 'C:\\home\\api', c: 'C:\\work\\api', d: 'C:\\work\\web' };
        const groups = groupSessionsForList(sessions, idle, { now: NOW, repoOf: (id) => ({ root: roots[id], name: roots[id].split('\\')[2] }) });
        expect(groups.map((g) => [g.repo, g.repoRoot, g.sessions.map((s) => s.id)])).toEqual([
            ['work/api', 'C:\\work\\api', ['a', 'c']],
            ['home/api', 'C:\\home\\api', ['b']],
            ['web', 'C:\\work\\web', ['d']],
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
        expect(sessionRowStatus({ ...s, last_run_status: 'stopped' }, idle)).toBe('stopped');
        expect(sessionRowStatus(s, idle)).toBeNull();
    });
});
