// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT


import { describe, expect, it, vi } from 'vitest';
import type { Document, Schedule, Session } from '../../types';
import type { WorkCreation, WorkDesk, WorkLink, WorkProject, WorkWatch } from '../../types/api.gen';
import { findInMessage } from '../../hooks/useJumpToMessage';
import { translator } from '../../i18n/translator';
import { activityDetail } from '../Watching';
import { chatDraftKey } from '../../utils/savedDraft';
import { creationLabels, groupCreations, recordedDiff } from '../Creations';
import { creationLines } from '../CreationSeries';
import { matches, matchTerms } from '../WorkParts';
import { proposedGroups, shelvedProjects, sourceChoices } from '../groups';
import { suggestions } from '../suggestions';
import {
    DAY, changedLink, changedLinks, completedKey, distinguish, engineeringPrint, folderOf, fileGroup, observed, projectOption, readyFollowUps, searchableProject, searchableWatch, sourceKey, stamp, topic, watchState, withProject, withWatch, workSources,
    type Activity, type Source, type Sources,
} from '../workModel';

describe('search destinations', () => {
    it('skips tool notes, language labels and copy buttons inside the message', () => {
        const row = document.createElement('div');
        row.innerHTML = `<div class="msg-body">
            <section><div class="md-content">Copy</div></section>
            <div class="md-content">
                <div class="code-header"><span>python</span><button>Copy</button></div>
                <button>Copy</button><span aria-hidden="true">Copy</span>
                <p>Copy the result.</p>
            </div>
        </div>`;
        expect(findInMessage(row, 'Copy')?.startContainer.parentElement?.tagName).toBe('P');
        expect(findInMessage(row, 'python')).toBeUndefined();
    });

    it('marks the exact spelling in the message, excluding controls and other turns', () => {
        const row = document.createElement('div');
        row.innerHTML = '<button>Baker</button><div class="msg-body"><p>山</p><div class="md-content"><em>🏔 山の旅</em></div></div>';
        const before = row.innerHTML;
        const range = findInMessage(row, '山');
        expect(range?.toString()).toBe('山');
        expect(range?.startContainer.parentElement?.tagName).toBe('EM');
        expect(row.innerHTML).toBe(before);
        expect(findInMessage(row, 'Baker')).toBeUndefined();
        expect(findInMessage(row, '*山*')).toBeUndefined();
        expect(findInMessage(row, '')).toBeUndefined();
        expect(findInMessage(document.createElement('div'), '山')).toBeUndefined();
    });
});

const now = new Date(2026, 9, 16, 10).getTime();
const time = (days: number) => new Date(now - DAY * days).toISOString();
const home: WorkDesk = { revision: 0, mode: 'personal', watches: [], projects: [], choices: [], dismissed: [] };
const quiet: Activity = { drafts: new Set(), awaiting: {}, busy: new Set() };
const chat = (id: string, fields: Partial<Session> = {}) => ({
    id, title: id, kind: 'chat', private: false, document_ids: [], updated_at: time(1), message_count: 3, ...fields,
} as Session);
const file = (id: string, fields: Partial<Document> = {}) => ({
    id, filename: 'May.pdf', filepath: 'C:/Invoices/' + id + '/May.pdf', indexed_at: time(0),
    indexing_status: 'complete', file_size: 100, ...fields,
} as Document);
const project: WorkProject = {
    id: 'launch', name: 'Orion launch', next_step: 'Review the beta date', updated: now - DAY, notes: '', archived: false,
    links: [{ kind: 'chat', id: 'alpha', message_id: null }, { kind: 'document', id: 'beta', message_id: null }],
};
function follow(index: Sources, target: Source, fields: Partial<WorkWatch> = {}): WorkWatch {
    return { ...target, note: '', seen: observed(target, index) ?? '', due: null, paused: false, shelved: false, ...fields };
}

describe('the hand GAIA deals on return', () => {
    it('gives a real decision priority even when the chat was put away or already has an update', () => {
        const sources = workSources([chat('alpha'), chat('draft'), chat('run'), chat('slides', {
            unread: true, last_run_status: 'done',
        })], [], [], []);
        const watch = follow(sources, { kind: 'chat', id: 'alpha' }, { due: now });
        const ideas = suggestions(sources, { ...home, dismissed: ['chat:alpha'], watches: [watch] }, {
            awaiting: { alpha: {} }, drafts: new Set([chatDraftKey('draft')]), busy: new Set(['run']),
        }, now);
        expect(ideas.map((s) => s.reason)).toEqual(['input', 'draft', 'finished', 'running']);
        expect(ideas[0].id).toBe('alpha');
    });

    it('retires a completed version without suppressing a draft, real decision or new activity', () => {
        const first = workSources([chat('school')], [file('list', { indexed_at: time(1) })], [], [{ ...project, links: [] }]);
        const desk = { ...home, projects: [project], dismissed: [
            completedKey({ kind: 'chat', id: 'school' }, first)!,
            completedKey({ kind: 'document', id: 'list' }, first)!,
            completedKey({ kind: 'project', id: project.id }, first)!,
        ] };
        expect(suggestions(first, desk, quiet, now)).toEqual([]);
        expect(suggestions(first, desk, { ...quiet, drafts: new Set([chatDraftKey('school')]) }, now))
            .toMatchObject([{ reason: 'draft' }]);
        expect(suggestions(first, desk, { ...quiet, awaiting: { school: {} } }, now)).toMatchObject([{ reason: 'input' }]);
        const next = workSources([chat('school', { message_count: 5 })], [file('list', { indexed_at: time(0) })],
            [], [{ ...project, links: [], updated: project.updated + 1 }]);
        expect(suggestions(next, desk, quiet, now).map(s => s.kind).sort()).toEqual(['chat', 'document', 'project']);
    });

    it('uses an unsent marker without reading any draft text', () => {
        const index = workSources([chat('family'), chat('test', { message_count: 0 })], [], [], []);
        const spy = vi.spyOn(Storage.prototype, 'getItem');
        try {
            const ideas = suggestions(index, home, { ...quiet, drafts: new Set([chatDraftKey('family')]) }, now);
            expect(ideas.map((s) => s.reason)).toEqual(['draft']);
            expect(spy).not.toHaveBeenCalled();
        } finally {
            spy.mockRestore();
        }
    });

    it.each([false, true])('withdraws a private file and its project even during startup (files loaded %s)', (loaded) => {
        const index = workSources([
            chat('alpha'), chat('former', { private: true, document_ids: ['beta'] }),
        ], loaded ? [file('beta')] : [], [], [project]);
        const watches = [
            follow(index, { kind: 'document', id: 'beta' }, { due: now }),
            follow(index, { kind: 'project', id: project.id }, { due: now }),
        ];
        for (const set of [watches, []]) {
            const ideas = suggestions(index, { ...home, projects: [project], watches: set }, quiet, now);
            expect(ideas.some(s => s.id.includes('beta') || s.id.includes(project.id))).toBe(false);
        }
    });

    it('preserves the identifying part of every same-name follow-up on the day it returns', () => {
        const index = workSources(['a', 'b'].map(id => chat(id, { title: 'Pricing' })), [file('east'), file('west')], [], []);
        const watches = [
            ...['a', 'b'].map(id => follow(index, { kind: 'chat', id }, { due: now })),
            ...['east', 'west'].map(id => follow(index, { kind: 'document', id }, { due: now, note: 'Pay invoice' })),
        ];
        const ideas = suggestions(index, { ...home, watches }, quiet, now);
        expect(ideas.map(s => s.detail)).toEqual(['#a', '#b', 'east · Pay invoice', 'west · Pay invoice']);
    });

    it('keeps private and unattended work and their files out of every automatic suggestion', () => {
        const index = workSources([
            chat('private', { private: true, title: 'School plan', document_ids: ['family'] }),
            chat('evaluation', { kind: 'eval' as Session['kind'], document_ids: ['secret', 'shared'] }),
            chat('normal', { document_ids: ['shared'] }),
        ], [file('family'), file('secret'), file('shared')], [], []);
        expect([...index.publicFiles]).toEqual(['shared']);
        const ideas = suggestions(index, home, { ...quiet, awaiting: { private: true } }, now);
        expect(ideas.map((s) => s.id).sort()).toEqual(['normal', 'shared']);
        expect(proposedGroups(home, index, now)).toEqual([]);
        for (const mode of ['hidden', 'examples'] as const) {
            expect(suggestions(index, { ...home, mode }, quiet, now)).toEqual([]);
        }
    });

    it('keeps a fresh edit in an old chat ahead of current work without filling the deck with last season', () => {
        const backlog = Array.from({ length: 90 }, (_, i) => chat('old' + i, {
            updated_at: time(116 + i), unread: i >= 45, last_run_status: 'done',
        }));
        const index = workSources([...backlog, chat('flowers'), chat('seeds'), chat('plan')], [], [], []);
        const activity = {
            ...quiet,
            drafts: new Set(backlog.slice(0, 45).map(s => chatDraftKey(s.id))),
            edits: new Map([[chatDraftKey('old35'), now], [chatDraftKey('old12'), now + DAY]]),
        };
        const ideas = suggestions(index, home, activity, now);
        expect(ideas.map(s => s.id)).toEqual(['old35', 'flowers', 'seeds', 'plan']);
        expect(ideas[0]).toMatchObject({ reason: 'draft', at: now });
        expect(suggestions(index, home, { ...activity, awaiting: { old70: 'question' } }, now)[0].id).toBe('old70');
        expect([...index.chats.values()].filter(c => c.unread)).toHaveLength(45);
    });

    it('lets a quiet routine fade and keeps unrelated engineering work separate', () => {
        const routines = (a: Session, b: Session) =>
            suggestions(workSources([a, b], [], [], []), home, quiet, now).filter(s => s.kind === 'repeat');
        expect(routines(chat('September invoices', { updated_at: time(49) }),
            chat('August invoices', { updated_at: time(42) }))).toEqual([]);
        expect(routines(chat('Choir', { updated_at: time(7), icon: 'work' }),
            chat('Printing posters', { updated_at: time(14), icon: 'work' }))).toEqual([]);
        expect(routines(chat('Debug printer', { updated_at: time(7) }),
            chat('Use GitHub for hosting', { updated_at: time(14) }))).toEqual([]);
        expect(routines(chat('PR #33', { updated_at: time(7) }),
            chat('Git basics', { updated_at: time(14) }))).toEqual([]);
    });

    it('offers both dates for a distinctive recurring title without making up a prompt', () => {
        const choir = (id: string, days: number, fields: Partial<Session> = {}) =>
            chat(id, { title: 'Choir rehearsal notes', updated_at: time(days), ...fields });
        const first = choir('first', 14);
        const second = choir('second', 7);
        const current = Array.from({ length: 100 }, (_, i) => chat('other' + i));
        for (const sessions of [[first, ...current, second], [second, first, ...current]]) {
            const index = workSources(sessions, [], [], []);
            const ideas = suggestions(index, home, quiet, now);
            expect(ideas[0]).toMatchObject({ kind: 'chat', id: 'second', title: first.title, reason: 'resume',
                weekly: true, previous: ['second', 'first'], at: stamp(second.updated_at) });
            expect(ideas.filter(s => ['first', 'second'].includes(s.id))).toHaveLength(1);
            expect(suggestions(index, home, quiet, now, 'project').some(s => s.weekly)).toBe(false);
            expect(suggestions(index, { ...home, dismissed: ['chat:first'] }, quiet, now).some(s => s.weekly)).toBe(false);
            expect(suggestions(index, home, { ...quiet, drafts: new Set(['chat:second']) }, now).some(s => s.weekly)).toBe(false);
        }
        for (const rows of [
            [first, second, choir('today', 0)], [first, second, choir('ambiguous', 7.2)],
            [first, choir('late', 6)], [first, choir('attached', 7, { document_ids: ['private'] })],
            [first, { ...second, private: true }], [second, { ...first, unread: true, last_run_status: 'done' as const }],
            [first, { ...second, kind: 'eval' as Session['kind'] }],
            [first, second].map(s => ({ ...s, title: 'New chat' })),
            [first, second].map(s => ({ ...s, title: 'Untitled session' })),
        ]) {
            expect(suggestions(workSources(rows, [], [], []), home, quiet, now).some(s => s.weekly)).toBe(false);
        }
    });

    it.each(['Invoice check', 'Choir rehearsal notes'])('knows %s has already happened today in a project', title => {
        const sessions = [chat('prior', { title, updated_at: time(14) }), chat('last', { title, updated_at: time(7) }),
            chat('today', { title, updated_at: time(0) })];
        const current = { ...project, links: [{ kind: 'chat' as const, id: 'today', message_id: null }] };
        const index = workSources(sessions, [], [], [current]);
        const ideas = suggestions(index, { ...home, projects: [current] }, quiet, now);
        expect(ideas.some(s => s.kind === 'repeat' || s.weekly)).toBe(false);
        expect(ideas[0].id).toBe(current.id);
        expect(ideas.some(s => s.id === 'today')).toBe(false);
    });

    it('uses whole local Fridays across a clock change and ignores the preceding Thursday', () => {
        const friday = new Date(2026, 10, 6, 23, 45);
        const sessions = [23, 30, 22].map(day => chat(String(day), {
            title: 'Choir rehearsal notes', updated_at: new Date(2026, 9, day, 0, 15).toISOString(),
        }));
        const index = workSources(sessions, [], [], []);
        for (const hours of [0, 23]) {
            friday.setHours(hours);
            expect(suggestions(index, home, quiet, +friday)[0].previous).toEqual(['30', '23']);
        }
    });

    it('uses a distinct recent weekday twice before proposing a routine and retires it for today', () => {
        const older = chat('a', { title: 'Invoice', updated_at: time(7) });
        const twice = chat('b', { title: 'Expenses', updated_at: time(7) });
        const week = chat('c', { title: 'Ledger', updated_at: time(14) });
        const repeat = (...sessions: Session[]) => suggestions(workSources(sessions, [], [], []), home, quiet, now)
            .find((s) => s.kind === 'repeat');
        expect(repeat(older, twice)).toBeUndefined();
        expect(repeat(older, twice, week)).toMatchObject({ count: 2, weekly: true, print: 'invoice' });
        expect(repeat(older, { ...week, updated_at: time(15) })).toMatchObject({ weekly: false });
        expect(repeat(older, week, chat('today', { title: 'Invoice', updated_at: time(0) }))).toBeUndefined();
        expect(repeat(older, { ...week, private: true })).toBeUndefined();
    });

    it('gives two Fridays one card with actual sources, regardless of input order', () => {
        const past = (id: string, days: number) => chat(id, { title: id + ' invoice', updated_at: time(days) });
        const sessions = [past('older', 14), past('unrelated day', 9), past('recent', 7),
            past('earlier same day', 7.01), chat('signage'), chat('site')];
        const ideas = suggestions(workSources(sessions, [], [], []), home, quiet, now);
        expect(ideas[0]).toMatchObject({ kind: 'repeat', weekly: true, count: 2, previous: ['recent', 'older'] });
        expect(ideas.slice(1, 3).map(s => s.id)).toEqual(['signage', 'site']);
        expect(ideas.filter(s => s.id === 'recent' || s.id === 'older')).toEqual([]);
        const dismissed = suggestions(workSources(sessions, [], [], []),
            { ...home, dismissed: ['repeat:invoice'] }, quiet, now);
        expect(dismissed.map(s => s.id)).toEqual(expect.arrayContaining(['recent', 'older']));
        expect(dismissed.some(s => s.kind === 'repeat')).toBe(false);
    });

    it('keeps private and shelved visits out of a routine and leaves a live decision and a draft separate', () => {
        const sessions = [
            chat('public', { title: 'invoice', updated_at: time(7) }),
            chat('private', { title: 'invoice', updated_at: time(14), private: true }),
            chat('job', { title: 'invoice', updated_at: time(21), kind: 'eval' as Session['kind'] }),
            chat('snoozed', { title: 'invoice', updated_at: time(28) }),
            chat('waiting', { title: 'invoice', updated_at: time(35) }),
            chat('draft', { title: 'invoice', updated_at: time(42) }),
        ];
        const index = workSources(sessions, [], [], []);
        const watch = follow(index, { kind: 'chat', id: 'snoozed' }, { due: now + DAY, shelved: true });
        const ideas = suggestions(index, { ...home, watches: [watch] }, {
            awaiting: { waiting: 'permission' }, drafts: new Set([chatDraftKey('draft')]), busy: new Set(),
        }, now);
        expect(ideas.map(s => s.id)).toEqual(['waiting', 'draft', 'public']);
    });

    it('rotates ordinary repeats behind different work while keeping every session in More ideas', () => {
        const index = workSources([
            chat('Invoice today', { updated_at: time(0) }),
            chat('Invoice last Friday', { updated_at: time(7) }),
            chat('Invoice two weeks ago', { updated_at: time(14) }),
            chat('Shop sign', { updated_at: time(15) }),
            chat('Website', { updated_at: time(16) }),
        ], [], [], []);
        const ideas = suggestions(index, home, quiet, now);
        expect(ideas.map(s => s.id)).toEqual([
            'Invoice today', 'Shop sign', 'Website', 'Invoice last Friday', 'Invoice two weeks ago',
        ]);
    });

    it.each([
        ['Website', 'website'], ['Release notes', 'release'], ['Compatibility tests', 'bench'], ['PR #21', 'code'],
    ])('builds %s routines from the same task without mixing unrelated coding work', (title, kind) => {
        const matching = chat('recent', { title, updated_at: time(7) });
        const different = chat('other', { title: kind === 'website' ? 'PR #41' : 'Website', updated_at: time(14) });
        const earlier = chat('older', { title, updated_at: time(21) });
        const get = (sessions: Session[], dismissed: string[] = []) =>
            suggestions(workSources(sessions, [], [], []), { ...home, dismissed }, quiet, now).find(s => s.kind === 'repeat');
        expect(get([different, matching])).toBeUndefined();
        expect(get([different, matching, earlier])).toMatchObject({
            print: 'code', id: kind, previous: ['recent', 'older'], weekly: true,
        });
        expect(get([matching, earlier], ['repeat:code'])).toBeUndefined();
        expect(get([matching, earlier], ['repeat:' + kind])).toBeUndefined();
    });

    it('lets a person dismiss code review without silencing an independent website routine', () => {
        const index = workSources([
            chat('PR #18', { updated_at: time(7) }), chat('PR #14', { updated_at: time(14) }),
            chat('Bistro website', { updated_at: time(7) }), chat('Shop website', { updated_at: time(14) }),
        ], [], [], []);
        const repeats = (dismissed: string[]) => suggestions(index, { ...home, dismissed }, quiet, now)
            .filter(s => s.kind === 'repeat').map(s => s.key).sort();
        expect(repeats([])).toEqual(['repeat:review', 'repeat:website']);
        expect(repeats(['repeat:review'])).toEqual(['repeat:website']);
        expect(repeats(['repeat:website'])).toEqual(['repeat:review']);
        expect(repeats(['repeat:code'])).toEqual([]);
    });

    it('lets choices influence comparable suggestions without overriding dismissals', () => {
        const index = workSources([chat('Deck'), chat('Family')], [], [], []);
        expect(suggestions(index, home, quiet, now)[0].id).toBe('Deck');
        const desk = { ...home, choices: ['family'] };
        expect(suggestions(index, desk, quiet, now)[0].id).toBe('Family');
        expect(suggestions(index, { ...desk, dismissed: ['chat:Family'] }, quiet, now).map((s) => s.id)).toEqual(['Deck']);
    });

    it('ranks the complete collection while keeping a small fixed number of candidates', () => {
        const sessions = Array.from({ length: 5000 }, (_, i) => chat(String(i)));
        const docs = Array.from({ length: 3000 }, (_, i) => file(String(i)));
        const index = workSources(sessions, docs, [], []);
        const ideas = suggestions(index, home, { ...quiet, awaiting: { 4999: true } }, now);
        expect(ideas).toHaveLength(30);
        expect(ideas[0]).toMatchObject({ id: '4999', reason: 'input' });
        expect(new Set(ideas.map((s) => s.key)).size).toBe(30);
    });
});

describe('shared-file groups', () => {
    const index = workSources([
        chat('a', { document_ids: ['east', 'east'] }), chat('b', { document_ids: ['east'] }),
        chat('c', { document_ids: ['west'] }), chat('d', { document_ids: ['east'], private: true }),
    ], [file('west'), file('east')], [], []);

    it('uses identity even when filenames match and attaches only the chosen sources', () => {
        const proposals = proposedGroups(home, index, now);
        expect(proposals.map((g) => [g.id, g.count])).toEqual([['east', 2]]);
        expect(proposals[0].links.map((l) => l.id)).toEqual(['a', 'b']);
        expect(sourceChoices(index, proposals[0].links).map(sourceKey).sort()).toEqual(['chat:c', 'document:east', 'document:west']);
        const ideas = suggestions(index, home, quiet, now);
        expect(ideas.find((s) => s.kind === 'group')).toMatchObject({ id: 'east', count: 2 });
        expect(ideas.find((s) => s.id === 'west')?.detail).toBe('west');
        expect(folderOf('C:\\Projects\\Acme\\review.docx')).toBe('Projects / Acme');
    });

    it('puts folders first only for identical visible names with unambiguous locations', () => {
        const bills = [file('east'), file('west')];
        const labels = workSources([], bills, [], []).folders;
        expect(fileGroup(bills, labels)).toEqual({ name: 'May.pdf', print: topic('May.pdf') });
        const invoices = bills.map(b => file(b.id, { filepath: 'C:/' + b.id + '/Invoices/May.pdf' }));
        expect(fileGroup(invoices, workSources([], invoices, [], []).folders)?.print).toBe('invoice');
        expect(fileGroup([invoices[0], bills[1]], labels)?.print).toBe(topic('May.pdf'));
        expect(fileGroup([], labels)).toBeNull();
        expect(fileGroup([bills[0]], labels)).toBeNull();
        expect(fileGroup([bills[0], file('west', { filename: 'MAY.pdf' })], labels)).toBeNull();
        expect(fileGroup(bills, new Map([['east', 'Invoices']]))).toBeNull();
        expect(fileGroup(bills, new Map([['east', 'Invoices'], ['west', 'Invoices']]))).toBeNull();
    });

    it('lets someone recognize duplicate chats by a file or customer folder, without reading transcripts', () => {
        const sessions = ['cedar', 'harbor', 'notes', 'school'].map(id =>
            chat(id, { title: 'Invoice review', document_ids: [id], private: id === 'school' }));
        const docs = [file('cedar', { filepath: 'C:/Cedar Books/Invoices/May.pdf' }),
            file('harbor', { filepath: 'C:\\Harbor Cafe\\Invoices\\May.pdf' }),
            file('notes', { filename: 'Returns.csv', filepath: 'C:/Harbor/Returns.csv' }),
            file('school', { filename: 'Returns.csv', filepath: 'C:/Private School/Returns.csv' })];
        const list = workSources(sessions, docs, [], []);
        const source = (id: string) => ({ kind: 'chat' as const, id });
        expect(distinguish(source('cedar'), list)).toBe('Cedar Books');
        expect(distinguish(source('harbor'), list)).toBe('Harbor Cafe');
        expect(distinguish(source('notes'), list)).toBe('Returns.csv');
        expect(distinguish(source('school'), list)).toBeUndefined();
        const cards = suggestions(list, home, quiet, now).filter(s => s.kind === 'chat');
        expect(cards.map(s => s.detail)).toEqual(['Cedar Books', 'Harbor Cafe', 'Returns.csv']);
        const blocked: Sources[] = [{ ...list, publicFiles: new Set() }, { ...list, library: 'failed' }];
        for (const index of blocked) {
            expect(distinguish(source('cedar'), index)).toBe('#cedar');
            expect(suggestions(index, home, quiet, now).some(s => s.detail?.includes('Cedar'))).toBe(false);
        }
    });

    it('keeps shelved files out of reminders, even when the chat reminder comes first', () => {
        const sessions = ['a', 'b'].map(id => chat(id, { title: 'Review', document_ids: [id] }));
        const list = workSources(sessions, [file('a'), file('b')], [], []);
        const source = { kind: 'chat' as const, id: 'a' };
        const due = follow(list, source, { due: now - DAY, note: 'Check first' });
        const later = follow(list, { kind: 'document', id: 'a' }, { due: now + DAY, shelved: true });
        expect(distinguish({ ...source, message_id: 7 } as WorkLink, list)).toBe('#a');
        for (const watches of [[due, later], [later, due]]) {
            expect(suggestions(list, { ...home, watches }, quiet, now)[0].detail).toBe('#a · Check first');
        }
    });

    it('does not guess a customer from shared, mixed, stale or indistinguishable files', () => {
        const sessions = [['a'], ['a'], ['b', 'c'], ['d'], ['e'], ['f']].map((document_ids, i) =>
            chat('item-' + i, { title: 'Review', document_ids }));
        const docs = [file('a'), file('b'), file('c'), file('d', { indexing_status: 'failed' }),
            file('e', { filepath: 'C:/Users/Ada/Work/Invoices/May.pdf' }),
            file('f', { filepath: 'C:/Users/Jon/Work/Invoices/May.pdf' })];
        const index = workSources(sessions, docs, [], []);
        for (const { id } of sessions) expect(distinguish({ kind: 'chat', id }, index)).toBe('#' + id);
    });

    it('disambiguates deeper equal folder suffixes and repeated titles without using private names', () => {
        const index = workSources([
            chat('first', { title: 'Launch review' }), chat('second', { title: 'Launch review' }),
            chat('alone'), chat('hidden', { private: true, title: 'alone' }),
        ], [file('east', { filepath: 'C:/East/2026/March/May.pdf' }),
            file('west', { filepath: 'C:\\West\\2026\\March\\May.pdf' })], [], []);
        expect(index.repeatedTitles).toEqual(new Set(['first', 'second']));
        expect(index.folders.get('east')).toBe('East / 2026 / March');
        expect(index.folders.get('west')).toBe('West / 2026 / March');
        expect(suggestions(index, home, quiet, now).filter(s => s.kind === 'document').map(s => s.detail))
            .toEqual(['East / 2026 / March', 'West / 2026 / March']);
    });

    it.each(['chat:a', 'group:east', 'document:east'])('does not suggest a group after dismissing %s', (dismissed) => {
        const desk = { ...home, dismissed: [dismissed] };
        expect(proposedGroups(desk, index, now)).toEqual([]);
        expect(suggestions(index, desk, quiet, now).some((s) => s.kind === 'group')).toBe(false);
    });

    it('leaves shelved sources out of group previews until the chosen date', () => {
        const watch = follow(index, { kind: 'chat', id: 'a' }, { due: now + DAY, shelved: true });
        const desk = withWatch(home, watch, watch);
        expect(proposedGroups(desk, index, now)).toEqual([]);
        expect(proposedGroups(desk, index, now + DAY)).toHaveLength(1);
    });
});

describe('follow-up state and project lifecycle', () => {
    const initial = workSources([chat('alpha')], [file('beta')], [], [project]);
    const target = { kind: 'project' as const, id: project.id };
    const wake = follow(initial, target, { shelved: true });
    const workspace = { ...home, projects: [project], watches: [wake] };

    it('puts the whole project aside then names the actual source of a change once', () => {
        expect(shelvedProjects(workspace, initial, now)).toEqual(new Set([project.id]));
        expect(suggestions(initial, workspace, quiet, now)).toEqual([]);
        const newer = workSources([chat('alpha', { message_count: 5, unread: true, last_run_status: 'done' })],
            [file('beta')], [], [project]);
        expect(watchState(wake, newer, now)).toBe('changed');
        expect(changedLink(wake, newer)).toEqual(project.links[0]);
        expect(suggestions(newer, workspace, quiet, now)).toMatchObject([{ kind: 'watch', detail: 'alpha', reason: 'changed' }]);
        expect(shelvedProjects(workspace, newer, now).size).toBe(0);
        expect(watchState(follow(newer, target), newer, now)).toBe('watching');
    });

    it('ignores a rename, identifies a re-index, and never treats an unreadable source as a new answer', () => {
        const same = workSources([chat('alpha', { title: 'Different', unread: true })], [file('beta')], [], [project]);
        const edited = workSources([chat('alpha')], [file('beta', { file_size: 101 })], [], [project]);
        const gone = workSources([chat('alpha', { private: true })], [file('beta')], [], [project]);
        expect(watchState(wake, same, now)).toBe('watching');
        expect(changedLink(wake, edited)).toEqual(project.links[1]);
        expect(watchState(wake, gone, now)).toBe('watching');
        expect(changedLink(wake, gone)).toBeUndefined();
        expect(watchState({ ...wake, seen: '{' }, initial, now)).toBe('missing');
    });

    it('brings a family project back with the actual next step on or after the date', () => {
        const timed = { ...wake, due: now };
        const desk = withWatch(workspace, timed, timed);
        expect(watchState(timed, initial, now - 1)).toBe('later');
        expect(suggestions(initial, desk, quiet, now + DAY)).toMatchObject([{ reason: 'due', detail: project.next_step }]);
        expect(watchState({ ...timed, paused: true }, initial, now)).toBe('paused');
        expect(withWatch(desk, timed).watches).toHaveLength(0);
    });

    it('brings a dated reminder back after its chat or file is deleted, but not while it may be private', () => {
        const gone = workSources([chat('other')], [], [], []);
        for (const source of [{ kind: 'chat', id: 'school' }, { kind: 'document', id: 'form' }] as const) {
            const watch: WorkWatch = { ...source, note: 'Return the signed form', seen: '', due: now, paused: false, shelved: true };
            const desk = { ...home, watches: [watch] };
            expect(watchState(watch, gone, now - 1)).toBe('missing');
            expect(watchState(watch, gone, now)).toBe('due');
            expect(readyFollowUps(desk, gone, now)).toBe(1);
            expect(suggestions(gone, desk, quiet, now)[0]).toMatchObject({ reason: 'due', title: 'Return the signed form', detail: '' });
            const secret = workSources([chat('school', { private: true, document_ids: ['form'] })], [file('form')], [], []);
            const pending = { ...gone, unchecked: true, filesUnread: true };
            for (const index of [secret, pending]) {
                expect(suggestions(index, desk, quiet, now).filter(s => s.kind === 'watch')).toEqual([]);
                expect(readyFollowUps(desk, index, now)).toBe(0);
            }
        }
    });

    it('shows a dismissed plan again on its deadline and once it is late', () => {
        const at = (days: number) => new Date(2026, 9, 16 + days, 10).getTime();
        const day = (n: number) => `2026-10-${String(16 + n).padStart(2, '0')}`;
        const task = { id: 'a', project_id: 'launch', title: 'Send the deck', notes: '', owner: '', status: 'open' as const,
            planned_date: day(0), due_date: day(3), due_at: null, created_at: 1, updated: 2, completed_at: null };
        const plain = { ...project, links: [] };
        const index = workSources([], [], [], [plain]);
        let desk: WorkDesk = { ...home, projects: [plain], tasks: [task] };
        for (const [days, agenda] of [[0, 'plan'], [3, 'today'], [4, 'late']] as const) {
            const card = suggestions(index, desk, quiet, at(days)).find(s => s.reason === 'task');
            expect(card, `day ${days}`).toMatchObject({ agenda, taskId: 'a' });
            desk = { ...desk, dismissed: [card!.key, ...desk.dismissed] };
            expect(suggestions(index, desk, quiet, at(days)).find(s => s.reason === 'task')).toBeUndefined();
        }
    });

    it('tells projects with the same name apart in a list', () => {
        const other = { ...project, id: 'b', next_step: 'Book the venue' };
        const all = [project, other, { ...project, id: 'c', name: 'Kitchen' }];
        expect(all.map(p => projectOption(p, all, String))).toEqual(
            ['Orion launch · Review the beta date', 'Orion launch · Book the venue', 'Kitchen']);
        const twin = { ...project, id: 'd', updated: 5 };
        expect(projectOption(twin, [project, twin], String)).toBe('Orion launch · 5');
    });

    it('does not offer a used file before its owners are known', () => {
        const docs = [file('tax', { sessions_using: 1 })];
        const publicChat = chat('paperwork', { document_ids: ['tax'] });
        expect(workSources([], docs, [], []).publicFiles.size).toBe(0);
        expect(workSources([{ ...publicChat, private: true }], docs, [], []).publicFiles.size).toBe(0);
        expect(workSources([publicChat], docs, [], []).publicFiles.has('tax')).toBe(true);
    });

    it('only shows actionable, public follow-ups outside the folder', () => {
        const due = { ...wake, due: now };
        const privateFiles = workSources([chat('alpha'), chat('s', { private: true, document_ids: ['beta'] })],
            [file('beta')], [], [project]);
        const watches = [due, follow(initial, project.links[1], { due: now }),
            follow(initial, project.links[0], { due: now, paused: true })];
        const desk = { ...home, watches };
        expect(readyFollowUps(desk, initial, now - 1)).toBe(0);
        expect(readyFollowUps(desk, initial, now)).toBe(2);
        expect(readyFollowUps(desk, privateFiles, now)).toBe(0);
        // The person chose the date, so it still comes when the file is gone.
        expect(readyFollowUps(desk, workSources([chat('alpha')], [], [], [project]), now)).toBe(2);
        // Until the chat list arrives, a missing chat may be a private one.
        expect(readyFollowUps(desk, { ...workSources([], [file('beta')], [], [project]), unchecked: true }, now)).toBe(1);
    });

    it('keeps following the other sources after one is deleted', () => {
        const left = workSources([], [file('beta')], [], [project]);
        expect(watchState(wake, left, now)).toBe('watching');
        const edited = workSources([], [file('beta', { file_size: 101 })], [], [project]);
        expect(watchState(wake, edited, now)).toBe('changed');
        expect(changedLinks(wake, edited)).toEqual([project.links[1]]);
        expect(suggestions(edited, workspace, quiet, now)).toMatchObject([{ reason: 'changed' }]);
        const reviewed = { ...wake, seen: observed(wake, edited)! };
        expect(watchState(reviewed, edited, now)).toBe('watching');
        expect(watchState(wake, workSources([], [], [], [project]), now)).toBe('missing');
    });

    it('does not report a chat the person has already read', () => {
        const item = follow(initial, { kind: 'chat', id: 'alpha' });
        const reply = (unread: boolean) => workSources([chat('alpha', { message_count: 9, unread })], [file('beta')], [], [project]);
        for (const watch of [item, wake]) {
            expect(watchState(watch, reply(true), now)).toBe('changed');
            expect(watchState(watch, reply(false), now)).toBe('watching');
        }
        expect(readyFollowUps({ ...workspace, watches: [item, wake] }, reply(false), now)).toBe(0);
    });

    it('shows the next result of a chat whose last one was dismissed', () => {
        const at = (fields: Partial<Session>) => workSources([chat('solo', { unread: true, last_run_status: 'done', ...fields })], [], [], []);
        const card = suggestions(at({}), home, quiet, now)[0];
        const dismissed = { ...home, dismissed: [card.key] };
        expect(card.reason).toBe('finished');
        expect(suggestions(at({}), dismissed, quiet, now)).toEqual([]);
        expect(suggestions(at({ unread: false }), dismissed, quiet, now)).toEqual([]);
        expect(suggestions(at({ message_count: 5 }), dismissed, quiet, now)[0].reason).toBe('finished');
    });

    it('does not mistake a file list that has not arrived for a deleted file', () => {
        const early = { ...workSources([chat('alpha')], [], [], [project]), filesUnread: true };
        expect(observed({ kind: 'project', id: project.id }, early)).toBeNull();
        expect(watchState(wake, early, now)).toBe('missing');
    });

    it('lists an archived project as archived even while files are checked', () => {
        const old = { ...project, archived: true };
        const pending = { ...workSources([chat('alpha')], [file('beta')], [], [old]), library: 'failed' as const };
        expect(shelvedProjects({ ...workspace, projects: [old] }, pending, now).size).toBe(0);
    });

    it('never names a changed file that has become private', () => {
        const secret = workSources([chat('alpha'), chat('p', { private: true, document_ids: ['beta'] })], [file('beta', { file_size: 101 })], [], [project]);
        expect(changedLinks(wake, secret)).toEqual([]);
        expect(watchState(wake, secret, now)).toBe('watching');
    });

    it('never offers a file that would hide the project it joins', () => {
        const index = workSources([chat('p', { private: true, document_ids: ['tax'] })], [file('tax', { sessions_using: 1 }), file('open')], [], []);
        expect(sourceChoices(index, []).map(link => link.id)).toEqual(['open']);
        // A routine check empties the public list for a moment. The choices stay.
        expect(sourceChoices({ ...index, publicFiles: new Set(), lastPublic: index.publicFiles }, [])).toHaveLength(1);
    });

    it('keeps an explicit snooze even when another project is active, unless an answer is needed', () => {
        const chats = [chat('alpha', { pinned: true })];
        const second = { ...project, id: 'second', archived: true };
        const index = workSources(chats, [file('beta')], [], [project, second]);
        const later = follow(index, { kind: 'chat', id: 'alpha' }, { due: now + DAY, shelved: true });
        const desk = { ...home, projects: [project, second], watches: [later] };
        expect(suggestions(index, desk, quiet, now).map(s => s.id)).toEqual([project.id]);
        expect(suggestions(index, desk, { ...quiet, awaiting: { alpha: {} } }, now)[0].reason).toBe('input');
        expect(suggestions(index, { ...desk, watches: [] }, quiet, now).map(s => s.id)).toContain('alpha');
    });

    it('bounds recorded comparisons and distinguishes unavailable, non-text and shortened changes', () => {
        const t = translator('en');
        const file = { path: 'src/api.ts', change: 'edited' as const, binary: false, too_large: false,
            truncated: false, unified: '-before\n+after', before_size: 124, after_size: 116 };
        expect(recordedDiff(undefined, t).note).toBe(t('work.noDiff'));
        expect(recordedDiff(file, t)).toMatchObject({ unified: file.unified, badge: t('changes.edited') });
        expect(recordedDiff({ ...file, binary: true }, t)).toMatchObject({ unified: '', note: expect.stringContaining('124') });
        expect(recordedDiff({ ...file, too_large: true }, t).unified).toBe('');
        expect(recordedDiff({ ...file, truncated: true }, t).note).toBe(t('changes.truncated'));
        const lines = recordedDiff({ ...file, unified: '+x\n'.repeat(2000) }, t);
        expect(lines.unified.split('\n')).toHaveLength(180);
        expect(lines.note).toBe(t('changes.truncated'));
        expect(recordedDiff({ ...file, unified: '+'.repeat(25000) }, t).unified).toHaveLength(16000);
    });

    it('keeps project metadata searchable for deleted sources but hides private and unverified ownership', () => {
        const hidden = chat('alpha', { private: true, document_ids: ['beta'] });
        const empty = workSources([], [], [], [project]);
        const restricted = workSources([hidden], [], [], [project]);
        const pending = workSources([], [file('beta', { sessions_using: 1 })], [], [project]);
        expect(searchableProject(project, empty)).toBe(true);
        expect(searchableProject(project, restricted)).toBe(false);
        expect(searchableProject({ ...project, links: [project.links[1]] }, restricted)).toBe(false);
        expect(searchableProject(project, { ...empty, library: 'checking' })).toBe(false);
        expect(searchableProject(project, pending)).toBe(false);
        const wake = follow(empty, target, { due: now });
        expect(searchableWatch(wake, empty)).toBe(true);
        expect(searchableWatch(wake, restricted)).toBe(false);
        expect(searchableWatch(wake, pending)).toBe(false);
    });

    it('describes the observed change without guessing a reply or a successful run', () => {
        const t = translator('en');
        const schedule = { id: 'mail', name: 'Gmail', status: 'active', run_count: 4, error_count: 1 } as Schedule;
        const index = workSources([chat('alpha', { last_run_status: 'failed' })], [file('beta')], [schedule], [project]);
        const [thread, doc] = project.links;
        const job = { kind: 'schedule' as const, id: 'mail' };
        expect(activityDetail(thread, '2/', index, t)).toBe('1 more message · Last task failed');
        expect(activityDetail(thread, '5/failed', index, t)).toBe('2 fewer messages');
        expect(activityDetail(thread, '3/done', index, t)).toBe('Last task failed');
        expect(activityDetail(thread, '3/failed', index, t)).toBe('');
        expect(activityDetail(thread, '/failed', index, t)).toBe('');
        expect(activityDetail(doc, time(0) + '/complete/50', index, t)).toBe('File size went from 50 B to 100 B');
        expect(activityDetail(doc, time(1) + '/complete/100', index, t)).toContain('Indexed ');
        expect(activityDetail(job, '2//0', index, t)).toBe('2 more runs · A run had an error');
        expect(activityDetail({ ...thread, id: 'gone' }, '3/', index, t)).toBe('');
    });

    it('shows every changed source once, opening the chat rather than an earlier saved answer', () => {
        const p = { ...project, links: [...project.links, { ...project.links[0], message_id: 43 }] };
        const before = workSources([chat('alpha')], [file('beta')], [], [p]);
        const after = workSources([chat('alpha', { message_count: 5 })], [file('beta', { file_size: 115 })], [], [p]);
        expect(changedLinks(follow(before, target), after)).toEqual(project.links);
    });

    it('keeps changes unread until a complete review, even if the project is reorganized', () => {
        const later = workSources([chat('alpha', { message_count: 9 })], [file('beta')], [], [project]);
        const ordered = { ...project, links: [...project.links].reverse() };
        const result = withProject(workspace, ordered, later);
        const after = workSources([...later.chats.values()], [file('beta')], [], [ordered]);
        expect(watchState(result.watches[0], after, now)).toBe('changed');
        expect(changedLinks(result.watches[0], after)).toEqual([project.links[0]]);
    });

    it('refuses to extend a change watch without a baseline for each new source', () => {
        const next = { ...project, links: [...project.links, { kind: 'document' as const, id: 'extra', message_id: null }] };
        const retry = workSources([chat('alpha')], [file('beta'), file('extra')], [], [project]);
        const date = { ...wake, due: now + DAY, seen: '' };
        for (const library of ['checking', 'failed'] as const) {
            const pending = { ...retry, library };
            expect(() => withProject(workspace, next, pending)).toThrow(/baseline/);
            expect(withProject({ ...workspace, watches: [date] }, next, pending).watches).toEqual([date]);
        }
        expect(() => withProject(workspace, next, initial)).toThrow(/baseline/);
        expect(JSON.parse(withProject(workspace, next, retry).watches[0].seen)).toHaveLength(3);
    });

    it('cannot infer a file or project update until the file check finishes', () => {
        const item = follow(initial, { kind: 'document', id: 'beta' });
        const later = workSources([chat('alpha', { message_count: 9 })], [file('beta', { file_size: 650 })], [], [project]);
        for (const library of ['checking', 'failed'] as const) {
            const pending = { ...later, library, publicFiles: new Set<string>() };
            for (const watch of [wake, item]) {
                expect(watchState(watch, pending, now)).toBe(library === 'checking' ? 'checking' : 'unchecked');
                expect(changedLinks(watch, pending)).toEqual([]);
                expect(observed(watch, pending)).toBeNull();
            }
            expect(shelvedProjects(workspace, pending, now)).toEqual(new Set([project.id]));
            expect(suggestions(pending, workspace, quiet, now)).toEqual([]);
        }
        expect(changedLinks(wake, later)).toEqual(project.links);
    });

    it('archives without removing original sources and avoids treating added links as activity', () => {
        const archived = withProject(workspace, { ...project, archived: true }, initial);
        expect(archived.watches).toEqual(workspace.watches);
        const away = workSources([chat('alpha')], [file('beta')], [], archived.projects);
        expect(readyFollowUps({ ...archived, watches: [{ ...wake, due: now }] }, away, now)).toBe(0);
        expect(initial.chats.size).toBe(1);
        expect(initial.docs.size).toBe(1);
        const shorter = { ...project, links: project.links.slice(0, 1) };
        const modified = withProject(workspace, shorter, initial);
        const current = workSources([chat('alpha')], [file('beta')], [], [shorter]);
        expect(watchState(modified.watches[0], current, now)).toBe('watching');
    });

    it('distinguishes an inactive schedule from a completed check', () => {
        const schedule = { id: 'mail', name: 'Gmail', status: 'active', run_count: 1, error_count: 0 } as Schedule;
        const start = workSources([], [], [schedule], []);
        const watch = follow(start, { kind: 'schedule', id: schedule.id });
        const paused = workSources([], [], [{ ...schedule, status: 'paused' }], []);
        expect(watchState(watch, paused, now)).toBe('inactive');
        const done = workSources([], [], [{ ...schedule, run_count: 2 }], []);
        expect(watchState(watch, done, now)).toBe('changed');
    });
});

describe('finding work from what I remember', () => {
    it('matches terms across fields using the same accents and case as the sidebar', () => {
        const has = matchTerms('  Munchen  strasse  ');
        expect(has('München', 'Neue Straße')).toBe(true);
        expect(has('München', undefined)).toBe(false);
        expect(matches('cafe', 'Café')).toBe(true);
        expect(matches('إيصال', 'هذا إيصال الدفع')).toBe(true);
        expect(matches('.*', 'anything')).toBe(false);
        expect(matches('', undefined)).toBe(true);
    });
});

describe('finding outputs by their actual origin', () => {
    const run = (numbers: string[], session_id = 'meeting', message_id = 5) => numbers.map(n => {
        const path = 'C:/Charts/Layer-' + n + '.svg';
        return [{ path, key: path, session_id, message_id, created_at: time(2) }];
    });

    it('keeps each file addressable when the newest chart arrives first', () => {
        const rows = run(['10', '09', '08', '07', '05']);
        const lines = creationLines(rows, true);
        expect(lines.map(line => line.start)).toEqual([0, 4]);
        expect(lines[0].series?.files.map(f => [f.digits, f.row])).toEqual([['07', 3], ['08', 2], ['09', 1], ['10', 0]]);
        expect(lines[0].series?.title).toBe('Layer-07.svg … Layer-10.svg');
        expect(creationLines(rows, false)).toEqual(rows.map((_, start) => ({ start })));
    });

    it('keeps different answers, projects and histories apart, even for adjacent numbers', () => {
        const rows = run(['1', '2', '3', '4']);
        const [last] = rows[3];
        for (const change of [{ session_id: 'elsewhere' }, { message_id: 2 },
            { path: 'D:/Charts/Layer-4.svg' }, { path: 'C:/Charts/Layer-4.png' },
            { path: 'C:/Charts/Layer-08.svg' }]) {
            expect(creationLines([...rows.slice(0, 3), [{ ...last, ...change }]], true)).toHaveLength(4);
        }
        expect(creationLines([...rows.slice(0, 3), [last, { ...last, message_id: 2 }]], true)).toHaveLength(4);
        expect(creationLines(rows, true)).toHaveLength(1);
    });

    it('does not imply that a missing file exists or make unrelated numbered files into a range', () => {
        const rows = run(['1', '2', '4', '5', '6', '7', '9', '10']);
        expect(creationLines(rows, true).map(line => line.start)).toEqual([0, 1, 2, 6, 7]);
        const other = rows.map(([file], i) => [{ ...file, path: 'C:/Family' + i + '/form.pdf' }]);
        expect(creationLines(other, true)).toHaveLength(rows.length);
    });

    it('prints the shared board folders once and groups recorded revisions before labeling departments', () => {
        const file = (name: string, message_id: number, session_id = 'meeting'): WorkCreation => {
            const path = 'C:\\Staff\\' + name + '\\Board\\Q3\\Briefing.pptx';
            return { session_id, message_id, created_at: time(1), path, key: path };
        };
        const index = workSources([chat('meeting'), chat('hidden', { private: true })], [], [], []);
        const rows = groupCreations([file('Sales', 6), file('Strategy', 6), file('Sales', 3),
            file('Personnel', 7, 'hidden')], index);
        const labels = creationLabels(rows, index, 'Briefing');
        expect(labels).toEqual({ group: { name: 'Briefing.pptx', print: 'deck', shared: 'Board / Q3' },
            folders: ['Sales', 'Strategy'], commonTime: time(1) });
        expect(creationLabels(rows.slice(1), index, 'Strategy Briefing').folders[0]).toContain('Strategy');
        rows[1][0].created_at = time(2);
        expect(creationLabels(rows, index, 'Briefing').commonTime).toBeUndefined();
    });

    it('keeps the source names when the same relative path is used in unrelated chats', () => {
        const index = workSources([chat('Climb'), chat('Ski')], [], [], []);
        const rows = groupCreations(['Climb', 'Ski'].map((session_id, i) => ({
            session_id, message_id: i + 1, created_at: time(1), path: 'plans/Trip.md', key: session_id + ':plans/Trip.md',
        })), index);
        const labels = creationLabels(rows, index, '');
        expect(labels.group).toBeNull();
        expect(labels.folders).toEqual(['Climb · plans', 'Ski · plans']);
        expect(creationLabels(rows.slice(0, 1), index, 'Climb').folders).toEqual(['Climb · plans']);
    });

    it('separates same-name files and keeps only collected turns when a chat was partially saved', () => {
        const made = (session_id: string, message_id: number, folder: string): WorkCreation => ({
            session_id, message_id, created_at: time(0), path: folder + '/Q3.pdf', key: folder + '/Q3.pdf',
        });
        const index = workSources([chat('one'), chat('two'), chat('gone', { private: true })], [], [], []);
        const rows = [made('one', 8, 'Board'), made('two', 7, 'Staff'), made('two', 6, 'Board'), made('gone', 5, 'Board')];
        expect(groupCreations(rows, index)).toEqual([[rows[0], rows[2]], [rows[1]]]);
        expect(groupCreations(rows, index, { id: 'one', wholeChats: ['one'], exchanges: [
            { kind: 'chat', id: 'two', message_id: 6 },
        ] })).toEqual([[rows[0], rows[2]]]);
        expect(stamp('2026-01-01 01:02:03')).toBe(Date.parse('2026-01-01T01:02:03Z'));
    });
    it.each([
        ['Checkout PR', 'patch'], ['Pull request 37', 'patch'], ['Code review', 'patch'],
        ['Run compatibility tests', 'bench'], ['Integration tests', 'bench'], ['Unit tests', 'bench'],
        ['Write release notes', 'release'], ['CHANGELOG.md', 'release'], ['New website', 'website'],
        ['Revisión de código', 'patch'], ['Kompatibilitätstests', 'bench'], ['Notas da versão', 'release'],
        ['موقع ويب', 'website'],
    ])('distinguishes %s without fragmenting the coding routine', (title, picture) => {
        expect(topic(title)).toBe('code');
        expect(engineeringPrint(title)).toBe(picture);
    });

    it.each(['PR campaign', 'Flu test', 'Final exam', 'Grocery checkout', 'Test flight', 'Take notes'])(
        'avoids a software illustration for %s', title => {
            expect(engineeringPrint(title)).toBeUndefined();
            expect(topic(title)).not.toBe('code');
        },
    );

    it.each([
        ['Climbing in Index', 'climb'], ['Ski weekend', 'ski'], ['Expenses', 'invoice'], ['Plan the school trip', 'family'],
        ['Website launch', 'code'], ['PR #123', 'code'], ['Design sprint', 'product'],
        ['Q3.pptx', 'deck'], ['table.csv', 'data-analysis'], ['Rezept', 'cards.try.recipe'],
        ['Orion pricing', 'ledger'], ['April revenue', 'ledger'], ['Trip budget', 'travel'], ['Board packet', 'deck'],
        ['Quarterly plan', 'planner'], ['Supplier quotes', 'shop'], ['Opening party', 'celebration'],
        ['Political party', 'conversation'], ['Unit tests for inventory', 'code'], ['Project meeting', 'planner'],
        ['Grocery checkout', 'conversation'], ['Flu test', 'conversation'], ['فاتورة', 'invoice'],
    ])('uses a relevant print for %s', (title, art) => expect(topic(title)).toBe(art));
});
