// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT


import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiFetch } from '../../services/api';
import { ApiError } from '../../services/apiErrors';
import { useWorkStore, creationPage, exchangePage } from '../../stores/workStore';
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

    it('pauses edits after a conflict until the user reloads, without writing over another window', async () => {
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
