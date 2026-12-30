// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT


import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiFetch } from '../../services/api';
import { ApiError } from '../../services/apiErrors';
import { rereadFollows, useWorkStore, creationPage, exchangePage, nextCreationResults } from '../../stores/workStore';
import type { WorkDesk, WorkProject } from '../../types/api.gen';
import { collectNewChat, takeDraftProject } from '../projectLink';

vi.mock('../../services/api', () => ({ apiFetch: vi.fn() }));
const api = vi.mocked(apiFetch);

const blank = (): WorkDesk => ({
    revision: 0, mode: 'personal', projects: [], watches: [], choices: [], dismissed: [],
});
const original: WorkProject = { id: 'p', name: 'School trip', links: [], next_step: '', notes: '', archived: false, updated: 1 };
const { getState, setState } = useWorkStore;
const reject = (status: number) => new ApiError('Request failed', status, 'Not saved', null);
const add = (topic: string) => (desk: WorkDesk): WorkDesk => ({ ...desk, choices: [topic, ...desk.choices] });
const accept = (body: unknown) => {
    const desk = body as WorkDesk;
    return Promise.resolve({ ...desk, revision: desk.revision + 1 });
};

beforeEach(() => {
    api.mockReset();
    setState({ ...useWorkStore.getInitialState(), desk: blank() });
});

describe('limits and unreadable data', () => {
    it.each([
        ['tasks', 5001], ['projects', 501], ['watches', 501],
    ] as const)('names the limit on %s before asking the server', async (field, n) => {
        const full = (desk: WorkDesk) => ({ ...desk, [field]: Array.from({ length: n }, (_, i) => ({ id: String(i), links: [] })) }) as unknown as WorkDesk;
        expect(await getState().save(full, 'task')).toBe(false);
        expect(getState().problem).toBe(field);
        expect(api).not.toHaveBeenCalled();
    });

    it('offers a fresh start only for a record this version cannot read', async () => {
        api.mockRejectedValueOnce(new ApiError('x', 500, 'x', null));
        await getState().load();
        expect(getState().problem).toBe('load');
        api.mockRejectedValueOnce(new ApiError('x', 500, 'x', 'unreadable'));
        await getState().load();
        expect(getState().problem).toBe('unreadable');
        api.mockResolvedValueOnce(blank());
        await getState().startFresh();
        expect(api).toHaveBeenLastCalledWith('POST', '/my-work/set-aside');
        expect(getState()).toMatchObject({ problem: null, desk: { projects: [] }, loading: false });
    });
});

describe('edits shared by windows', () => {
    it('saves each rapid click from the last acknowledged version', async () => {
        api.mockImplementation((_method, _path, body) => accept(body));
        const writes = [getState().save(add('launch')), getState().save(add('ski')), getState().save(add('family'))];
        expect(getState().saving).toBe(true);
        expect(await Promise.all(writes)).toEqual([true, true, true]);
        expect(getState()).toMatchObject({
            saving: false, desk: { choices: ['family', 'ski', 'launch'], revision: 3 },
        });
        expect(api.mock.calls.map((c) => (c[2] as WorkDesk).revision)).toEqual([0, 1, 2]);
    });

    it('keeps the UI interactive during feedback but orders the next intentional edit after it', async () => {
        let done!: () => void;
        api.mockImplementationOnce((_method, _path, body) => new Promise(resolve => {
            done = () => resolve(accept(body));
        }));
        api.mockImplementation((_method, _path, body) => accept(body));
        const feedback = getState().save(add('ski'), 'feedback');
        await Promise.resolve();
        expect(getState().saving).toBe(false);
        const edit = getState().save(add('invoice'));
        expect(getState().saving).toBe(true);
        done();
        expect(await feedback).toBe(true);
        expect(await edit).toBe(true);
        expect(getState()).toMatchObject({ saving: false, desk: { revision: 2, choices: ['invoice', 'ski'] } });
    });

    it('releases a stalled save without losing the last acknowledged state', async () => {
        vi.useFakeTimers();
        try {
            api.mockImplementationOnce((_m, _url, _body, _headers, signal) => new Promise((_resolve, reject) => {
                signal?.addEventListener('abort', () => reject(new Error('timeout')));
            }));
            const edit = getState().save(add('code'));
            await vi.advanceTimersByTimeAsync(16_000);
            expect(getState().saving).toBe(false);
            expect(await edit).toBe(false);
            expect(getState()).toMatchObject({ desk: blank(), saving: false, problem: 'save' });
            api.mockImplementationOnce((_method, _path, body) => accept(body));
            expect(await getState().save(add('code'))).toBe(true);
        } finally {
            vi.useRealTimers();
        }
    });

    it('lets two focus events await the same fresh profile before checking linked files', async () => {
        let answer!: () => void;
        api.mockImplementationOnce(() => new Promise(resolve => { answer = () => resolve({ ...blank(), revision: 4 }); }));
        const first = getState().load();
        const other = getState().load();
        expect(api).toHaveBeenCalledTimes(1);
        expect(other).toBe(first);
        answer();
        await other;
        expect(getState().desk?.revision).toBe(4);
    });

    it('does not let a delayed refresh roll back a save', async () => {
        let release!: () => void;
        api.mockImplementationOnce(() => new Promise((resolve) => { release = () => resolve(blank()); }));
        const pending = getState().load();
        api.mockImplementationOnce((_method, _path, body) => accept(body));
        await getState().save(add('code'));
        release();
        await pending;
        expect(getState()).toMatchObject({ loading: false, desk: { choices: ['code'], revision: 1 } });
    });

    it('sends a card choice again on the newer copy instead of calling it a conflict', async () => {
        api.mockRejectedValueOnce(reject(409)).mockResolvedValueOnce({ ...blank(), revision: 4, choices: ['theirs'] })
            .mockImplementationOnce((_method, _url, body) => accept(body));
        expect(await getState().save(add('mine'), 'feedback')).toBe(true);
        expect(getState()).toMatchObject({ problem: null, desk: { revision: 5, choices: ['mine', 'theirs'] } });
    });

    it('keeps the project of an unsent message for the next start', async () => {
        localStorage.setItem('gaia:draft:new-chat', 'Plan the trip');
        setState({ draftProject: 'p' });
        vi.resetModules();
        expect((await import('../../stores/workStore')).useWorkStore.getState().draftProject).toBe('p');
        setState({ draftProject: null });
        vi.resetModules();
        expect((await import('../../stores/workStore')).useWorkStore.getState().draftProject).toBeNull();
        localStorage.clear();
    });

    it('forgets the project of an emptied message instead of giving it to a later one', async () => {
        localStorage.setItem('gaia:draft:new-chat', 'Plan the trip');
        setState({ draftProject: 'p' });
        for (const words of ['', 'Something unrelated']) {
            if (words) localStorage.setItem('gaia:draft:new-chat', words);
            else localStorage.removeItem('gaia:draft:new-chat');
            vi.resetModules();
            expect((await import('../../stores/workStore')).useWorkStore.getState().draftProject).toBeNull();
        }
        localStorage.clear();
    });

    it('pauses edits after a conflict until the user reloads, without writing over another window', async () => {
        setState({ request: { tab: 'projects' } });
        api.mockRejectedValueOnce(reject(409));
        expect(await Promise.all([getState().save(add('code')), getState().save(add('travel'))])).toEqual([false, false]);
        expect(getState().problem).toBe('conflict');
        expect(await getState().save(add('food'))).toBe(false);
        expect(api).toHaveBeenCalledOnce();
        const latest = { ...blank(), projects: [original], revision: 2 };
        api.mockResolvedValueOnce(latest);
        await getState().load();
        api.mockImplementationOnce((_method, _path, body) => accept(body));
        expect(await getState().save(add('invoice'))).toBe(true);
        expect(getState().desk).toEqual({ ...latest, revision: 3, choices: ['invoice'] });
    });

    it('reads the newer copy once My work is closed, so reminders and saves work again', async () => {
        setState({ request: { tab: 'projects' } });
        api.mockRejectedValueOnce(reject(409));
        expect(await getState().save(add('code'))).toBe(false);
        api.mockResolvedValueOnce({ ...blank(), projects: [original], revision: 2 });
        getState().close();
        await vi.waitFor(() => expect(getState()).toMatchObject({ problem: null, request: null, desk: { revision: 2 } }));
    });

    it('reads the newer copy when a save fails after My work was closed', async () => {
        setState({ request: { tab: 'projects' } });
        api.mockRejectedValueOnce(reject(409)).mockResolvedValueOnce({ ...blank(), revision: 2 });
        const saving = getState().save(add('code'));
        getState().close();
        expect(await saving).toBe(false);
        await vi.waitFor(() => expect(getState()).toMatchObject({ problem: null, desk: { revision: 2 } }));
    });

    const watch = { kind: 'chat' as const, id: 'c', note: '', seen: '', due: null, paused: false, shelved: false };
    it('waits for a save before reading the follows again', async () => {
        const desk = { ...blank(), watches: [watch] };
        setState({ desk });
        let land!: (d: unknown) => void;
        api.mockReturnValueOnce(new Promise(done => { land = done; })).mockResolvedValueOnce({ ...desk, watches: [], revision: 2 });
        const saving = getState().save(add('code'));
        const reading = rereadFollows();
        await vi.waitFor(() => expect(api).toHaveBeenCalledOnce());
        land({ ...desk, revision: 1 });
        await Promise.all([saving, reading]);
        expect(getState().desk).toMatchObject({ revision: 2, watches: [] });
    });

    it('keeps saying a change was not saved when a chat is deleted', async () => {
        setState({ desk: { ...blank(), watches: [watch] }, problem: 'save' });
        api.mockResolvedValueOnce({ ...blank(), revision: 1 });
        await rereadFollows();
        expect(getState()).toMatchObject({ problem: 'save', desk: { revision: 1, watches: [] } });
    });

    it('reads the follows after a chat goes even when the last read failed or is the first', async () => {
        setState({ desk: { ...blank(), watches: [watch] }, problem: 'load' });
        api.mockResolvedValueOnce({ ...blank(), revision: 1 });
        await rereadFollows();
        expect(getState()).toMatchObject({ problem: null, desk: { watches: [] } });

        setState({ desk: null });
        api.mockResolvedValueOnce({ ...blank(), watches: [watch] }).mockResolvedValueOnce({ ...blank(), revision: 1 });
        const first = getState().load();
        await Promise.all([first, rereadFollows()]);
        expect(getState().desk?.watches).toEqual([]);
    });

    it('does not bring the message back when a retry was saved meanwhile', async () => {
        const desk = { ...blank(), watches: [watch] };
        setState({ desk, problem: 'save' });
        let answer!: (d: unknown) => void;
        api.mockReturnValueOnce(new Promise(done => { answer = done; }));
        const reading = rereadFollows();
        await vi.waitFor(() => expect(api).toHaveBeenCalledOnce());
        api.mockResolvedValueOnce({ ...desk, projects: [original], revision: 1 });
        expect(await getState().save(add('code'))).toBe(true);
        api.mockResolvedValueOnce({ ...desk, projects: [original], revision: 1 });
        answer(desk);
        await reading;
        expect(getState()).toMatchObject({ problem: null, desk: { revision: 1 } });
    });

    it('reads the follows again when a failed save interrupted the first read', async () => {
        setState({ desk: { ...blank(), watches: [watch] } });
        let answer!: (d: unknown) => void;
        api.mockReturnValueOnce(new Promise(done => { answer = done; }));
        const reading = rereadFollows();
        await vi.waitFor(() => expect(api).toHaveBeenCalledOnce());
        api.mockRejectedValueOnce(new Error('offline'));
        expect(await getState().save(add('code'))).toBe(false);
        api.mockResolvedValueOnce({ ...blank(), revision: 1 });
        answer({ ...blank(), revision: 1 });
        await reading;
        expect(getState()).toMatchObject({ problem: 'save', desk: { revision: 1, watches: [] } });
    });

    it('leaves a conflict on an open page for the person to settle', async () => {
        setState({ desk: { ...blank(), watches: [watch] }, problem: 'conflict', request: { tab: 'projects' } });
        await rereadFollows();
        expect(api).not.toHaveBeenCalled();
        expect(getState().problem).toBe('conflict');
    });

    it('reads the newer copy when a card is used before a late conflict', async () => {
        setState({ request: { tab: 'projects' } });
        api.mockRejectedValueOnce(reject(409)).mockResolvedValue({ ...blank(), revision: 2 });
        const saving = getState().save(add('code'));
        getState().close();
        const card = getState().save(d => ({ ...d, dismissed: ['a'] }), 'feedback');
        await Promise.all([saving, card]);
        await vi.waitFor(() => expect(getState()).toMatchObject({ problem: null, desk: { revision: 2 } }));
    });

    it('puts one task change on top of what another window saved', async () => {
        const latest = { ...blank(), projects: [original], revision: 2 };
        api.mockRejectedValueOnce(reject(409)).mockResolvedValueOnce(latest)
            .mockImplementationOnce((_method, _path, body) => accept(body));
        expect(await getState().save(add('invoice'), 'task')).toBe(true);
        expect(getState()).toMatchObject({ problem: null, desk: { ...latest, revision: 3, choices: ['invoice'] } });
        expect(api).toHaveBeenCalledTimes(3);
    });

    it('stops after one more try and asks for a reload when the other window keeps saving', async () => {
        setState({ request: { tab: 'tasks' } });
        api.mockRejectedValueOnce(reject(409)).mockResolvedValueOnce({ ...blank(), revision: 2 }).mockRejectedValueOnce(reject(409));
        expect(await getState().save(add('invoice'), 'task')).toBe(false);
        expect(getState().problem).toBe('conflict');
        expect(api).toHaveBeenCalledTimes(3);
    });

    it('leaves the task itself to say it was not saved, unless the reason needs more words', async () => {
        api.mockRejectedValueOnce(reject(500));
        expect(await getState().save(add('invoice'), 'task')).toBe(false);
        expect(getState().problem).toBeNull();
        api.mockRejectedValueOnce(reject(413));
        expect(await getState().save(add('invoice'), 'task')).toBe(false);
        expect(getState().problem).toBe('full');
    });

    it('never replaces a task another window has changed', async () => {
        const edited = () => { throw new Error('Task changed'); };
        api.mockRejectedValueOnce(reject(409)).mockResolvedValueOnce({ ...blank(), revision: 2 });
        let calls = 0;
        expect(await getState().save((d) => calls++ ? edited() : add('invoice')(d), 'task')).toBe(false);
        expect(api).toHaveBeenCalledTimes(2);
        expect(getState().desk?.revision).toBe(2);
    });

    it.each([[413, 'full'], [422, 'invalid'], [500, 'save']] as const)('surfaces a %i response', async (status, problem) => {
        api.mockRejectedValueOnce(reject(status));
        expect(await getState().save(add('invoice'))).toBe(false);
        expect(getState()).toMatchObject({ desk: blank(), saving: false, problem });
    });

    it('rejects malformed responses and hides the workspace when PC access is refused', async () => {
        getState().open({ tab: 'projects' });
        api.mockResolvedValueOnce({ revision: 9 });
        await getState().load();
        expect(getState()).toMatchObject({ problem: 'load', desk: blank() });
        api.mockRejectedValueOnce(reject(403));
        await getState().load();
        expect(getState()).toMatchObject({ unavailable: true, request: null, desk: null });
        expect(await getState().save(add('code'))).toBe(false);
    });

    it.each(['read', 'write'])('drops pending workspace targets on a refused %s', async (operation) => {
        setState({ request: { project: 'p' }, draftProject: 'p', jump: { kind: 'chat', id: 'c', message_id: 43 } });
        api.mockRejectedValueOnce(reject(403));
        if (operation === 'read') await getState().load();
        else expect(await getState().save(add('deck'))).toBe(false);
        expect(getState()).toMatchObject({ unavailable: true, desk: null, jump: null, draftProject: null, request: null });
    });

    it('does not claim a save succeeded without the next revision', async () => {
        api.mockResolvedValueOnce(blank());
        expect(await getState().save(add('code'))).toBe(false);
        expect(getState().problem).toBe('save');
    });
});

describe('sparse file history', () => {
    const first = { items: [], unreadable: 2, before: 315 };
    const file = { key: 'a', path: '/a.txt', session_id: 'a', message_id: 22, created_at: '2026-11-12' };

    it('stops at the first page with matches, carrying forward warnings and the project', async () => {
        const { signal } = new AbortController();
        const earlier = vi.fn();
        api.mockResolvedValueOnce(first).mockResolvedValueOnce({ ...first, before: 211 })
            .mockResolvedValueOnce({ items: [file], unreadable: 1, before: 22 });
        expect(await nextCreationResults(null, signal, '', 'personal', earlier)).toEqual({
            items: [file], unreadable: 5, before: 22,
        });
        expect(earlier).toHaveBeenCalledOnce();
        expect(api.mock.calls.map(call => call[2])).toEqual([null, 315, 211].map(before =>
            ({ text: '', project: 'personal', before })));
    });

    it('leaves a manual continuation on a very long scan and can resume to exhaustion', async () => {
        const { signal } = new AbortController();
        for (let i = 0; i < 20; ++i) api.mockResolvedValueOnce({ ...first, before: 100 - i });
        const page = await nextCreationResults(null, signal, '', null, vi.fn());
        expect(page).toEqual({ items: [], before: 81, unreadable: 40 });
        expect(api).toHaveBeenCalledTimes(20);
        api.mockResolvedValueOnce({ items: [], before: null, unreadable: 0 });
        expect((await nextCreationResults(page.before, signal, '', null, vi.fn())).before).toBeNull();
        expect(api).toHaveBeenLastCalledWith('GET', '/my-work/creations?before=81', undefined, undefined, signal);
    });

    it('cancels between empty pages, even when a late response arrives', async () => {
        const controller = new AbortController();
        api.mockResolvedValueOnce(first).mockImplementationOnce(async () => {
            controller.abort();
            return { ...first, before: 101 };
        });
        await expect(nextCreationResults(null, controller.signal, 'ski', null, vi.fn()))
            .rejects.toMatchObject({ name: 'AbortError' });
        expect(api).toHaveBeenCalledTimes(2);
    });

    it.each([0, 3.5, 315, 317, Number.MAX_SAFE_INTEGER + 1])('rejects an invalid cursor %s', async before => {
        const { signal } = new AbortController();
        api.mockResolvedValueOnce(first).mockResolvedValueOnce({ ...first, before });
        await expect(nextCreationResults(null, signal, 'a.txt', null, vi.fn())).rejects.toThrow('cursor');
        expect(api).toHaveBeenCalledTimes(2);
    });
});

describe('project handoff', () => {
    it('claims one pending association and links the new chat exactly once', async () => {
        setState({ desk: { ...blank(), projects: [original] }, draftProject: 'p' });
        expect(takeDraftProject()).toBe('p');
        expect(takeDraftProject()).toBeUndefined();
        api.mockImplementation((_method, _path, body) => accept(body));
        expect(await collectNewChat('p', 'alpha')).toBe(true);
        expect(await collectNewChat('p', 'alpha')).toBe(true);
        expect(getState().desk?.projects[0].links).toEqual([{ kind: 'chat', id: 'alpha', message_id: null }]);
        expect(api).toHaveBeenCalledOnce();
    });

    it('reports a project that was archived while the chat was opening', async () => {
        setState({ desk: { ...blank(), projects: [{ ...original, archived: true }] } });
        expect(await collectNewChat('p', 'alpha')).toBe(false);
        expect(api).not.toHaveBeenCalled();
    });

    it('keeps filenames, project and answer selections out of URLs and preserves cancellation', async () => {
        const { signal } = new AbortController();
        await creationPage(71, signal, '', null);
        expect(api).toHaveBeenLastCalledWith('GET', '/my-work/creations?before=71', undefined, undefined, signal);
        await creationPage(null, signal, 'May.pdf', 'personal');
        expect(api).toHaveBeenLastCalledWith('POST', '/my-work/creations/search',
            { text: 'May.pdf', project: 'personal', before: null }, undefined, signal);
        const request = { chat: null, before: null, selected: [1, 2] };
        await exchangePage(request, signal);
        expect(api).toHaveBeenLastCalledWith('POST', '/my-work/exchanges', request, undefined, signal);
    });
});
