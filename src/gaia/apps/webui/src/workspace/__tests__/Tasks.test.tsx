// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiFetch } from '../../services/api';
import { ApiError } from '../../services/apiErrors';
import { useChatStore } from '../../stores/chatStore';
import { useWorkStore } from '../../stores/workStore';
import type { Session } from '../../types';
import type { WorkDesk, WorkProject, WorkTask } from '../../types/api.gen';
import { MyWork } from '../MyWork';
import { localDay } from '../taskModel';

vi.mock('../../hooks/useMemoryStatus', () => ({ useMemoryStatus: () => ({ memory: 'on', checking: false }) }));
vi.mock('../../services/api', () => ({ apiFetch: vi.fn() }));
const api = vi.mocked(apiFetch);
const project: WorkProject = { id: 'release', name: 'Launch', notes: 'Confidential', next_step: '', updated: 1, archived: false, links: [] };
const task = (id = 'a'): WorkTask => ({
    id, project_id: project.id, title: 'Review the brief', owner: 'Ari', status: 'waiting',
    due_date: localDay(Date.now()), due_at: null, planned_date: null, notes: 'Local only',
    created_at: 1, updated: 2, completed_at: null,
});
const fixture = (tasks: WorkTask[] = [task()]): WorkDesk => ({
    revision: 1, mode: 'personal', projects: [project], tasks, watches: [], dismissed: [], choices: [],
});
const { setState, getState } = useWorkStore;
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const change = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const show = (onPrepare = vi.fn(() => true)) => render(<MyWork onOpen={vi.fn()} onPrepare={onPrepare} />);
const read = () => getState().desk?.tasks?.[0];

beforeEach(() => {
    api.mockReset();
    api.mockImplementation(async (method, url, body) => {
        if (method !== 'PUT' || url !== '/my-work') throw new Error('Unexpected request');
        const data = body as WorkDesk;
        return { ...data, revision: data.revision + 1 };
    });
    setState({ ...useWorkStore.getInitialState(), desk: fixture(), sessionsReady: true, request: { tab: 'tasks' } });
    useChatStore.setState({ ...useChatStore.getInitialState(), sessions: [] });
});

describe('task list inside My work', () => {
    it('adds a planned day and timed deadline, checks off, undoes, edits and deletes the same project task', async () => {
        setState({ desk: fixture([]), request: { project: project.id } });
        show();
        click('Add task');
        expect(screen.getByLabelText('Task')).toHaveFocus();
        change('Task', '  Send final copy  ');
        change('Owner', 'Ari');
        change('Work on', '2028-09-15');
        change('Due date', '2028-09-16');
        change('Due time (local)', '13:15');
        change('Status', 'waiting');
        click('Save');
        const box = await screen.findByRole('checkbox', { name: /Send final copy/ });
        expect(read()).toMatchObject({ title: 'Send final copy', planned_date: '2028-09-15', owner: 'Ari', status: 'waiting',
            due_at: new Date(2028, 8, 16, 13, 15).valueOf(), due_date: null });
        const id = read()?.id;
        fireEvent.click(box);
        const undo = await screen.findByRole('button', { name: 'Undo' });
        expect(read()?.completed_at).toBeGreaterThan(0);
        expect(read()?.id).toBe(id);
        fireEvent.click(undo);
        await screen.findByRole('checkbox', { name: /Send final copy/ });
        expect(read()).toMatchObject({ id, completed_at: null, status: 'waiting' });
        click(/Send final copy/);
        change('Task', 'Send revised copy');
        click('Save');
        await screen.findByRole('checkbox', { name: /Send revised copy/ });
        click(/Send revised copy/);
        click('Delete task');
        expect(read()?.id).toBe(id);
        click('Delete task');
        await waitFor(() => expect(getState().desk?.tasks).toEqual([]));
        expect(getState().desk?.projects[0].notes).toBe('Confidential');
    });

    it('records the actual finish alongside the due day and reopens the same task', async () => {
        show();
        fireEvent.click(screen.getByRole('checkbox'));
        await screen.findByText('All caught up');
        click(/Completed 1/);
        expect(screen.getByText(/^Due /)).toBeVisible();
        expect(screen.getByText(/^Completed /)).toBeVisible();
        fireEvent.click(screen.getByRole('checkbox', { name: /Reopen/ }));
        await waitFor(() => expect(read()?.status).toBe('open'));
        expect(read()?.completed_at).toBeNull();
        expect(read()?.due_date).toBe(task().due_date);
    });

    it.each(['Draft follow-up', 'Find time'])('only puts a reviewable, minimal prompt in a draft for %s', label => {
        const prepare = vi.fn(() => true);
        show(prepare);
        click(/Review the brief/);
        click(label);
        expect(prepare).toHaveBeenCalledWith(expect.stringContaining('Review the brief'), [], undefined);
        expect(JSON.stringify(prepare.mock.calls)).not.toMatch(/Confidential|Local only|Ari/);
        expect(api).not.toHaveBeenCalled();
    });

    it('keeps edits after a conflict reload removes the original task, requiring a new explicit destination', async () => {
        api.mockRejectedValueOnce(new ApiError('Conflict', 409, 'Stale', null));
        api.mockResolvedValueOnce({ ...fixture([]), revision: 2 });
        show();
        click(/Review the brief/);
        change('Task notes', 'Save this thought');
        click('Save');
        fireEvent.click(await screen.findByRole('button', { name: 'Reload' }));
        const recover = await screen.findByRole('button', { name: 'Use as new task' });
        expect(screen.getByLabelText('Task notes')).toHaveValue('Save this thought');
        expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
        fireEvent.click(recover);
        expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
        change('Project', 'release');
        click('Save');
        await waitFor(() => expect(read()?.notes).toBe('Save this thought'));
        expect(read()?.id).not.toBe('a');
    });

    it('keeps a new task draft when its whole project disappears', () => {
        setState({ request: { project: project.id } });
        show();
        click('Add task');
        change('Task', 'Preserve my title');
        act(() => setState({ desk: { ...fixture([]), projects: [] } }));
        expect(screen.getByLabelText('Task')).toHaveValue('Preserve my title');
        expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
        expect(api).not.toHaveBeenCalled();
    });

    it.each([false, true])('recovers a committed create after a lost response, another editor changed it: %s', async changed => {
        setState({ desk: fixture([]) });
        let server: WorkDesk | undefined;
        api.mockImplementationOnce(async (_method, _url, body) => {
            const data = body as WorkDesk;
            const row = data.tasks![0];
            server = { ...data, revision: data.revision + 1,
                tasks: [changed ? { ...row, title: 'Saved elsewhere', updated: row.updated + 1 } : row] };
            throw new Error('Lost response');
        });
        show();
        click('Add task');
        change('Task', 'First version');
        click('Save');
        const reload = await screen.findByRole('button', { name: 'Reload' });
        expect(server?.tasks).toHaveLength(1);
        change('Task', 'My local edit');
        api.mockResolvedValueOnce(server);
        fireEvent.click(reload);
        await screen.findByText('Edit task');
        expect(screen.getByLabelText('Task')).toHaveValue('My local edit');
        if (changed) {
            expect(screen.getByText('Saved elsewhere')).toBeVisible();
            expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
            click('Keep my edits');
        }
        click('Save');
        await screen.findByRole('checkbox', { name: /My local edit/ });
        expect(getState().desk?.tasks).toHaveLength(1);
        expect(read()?.id).toBe(server?.tasks?.[0].id);
    });

    it('leaves focus in search when a slow completion comes back', async () => {
        let release!: () => void;
        const gate = new Promise<void>(resolve => { release = resolve; });
        api.mockImplementationOnce(async (_m, _url, body) => {
            await gate;
            return { ...body as WorkDesk, revision: 2 };
        });
        show();
        const box = screen.getByRole('checkbox');
        box.focus();
        fireEvent.click(box);
        const search = screen.getByRole('searchbox');
        search.focus();
        fireEvent.change(search, { target: { value: 'brief' } });
        await act(async () => { release(); });
        await screen.findByRole('button', { name: 'Undo' });
        expect(search).toHaveFocus();
        fireEvent.keyDown(search, { key: 'Enter' });
        expect(read()?.status).toBe('done');
    });

    it('closes the discard warning after a successful save', async () => {
        show();
        click(/Review the brief/);
        change('Task', 'Review the deck');
        click('Back');
        expect(screen.getByText('Discard your unsaved changes?')).toBeVisible();
        click('Save');
        await screen.findByRole('checkbox', { name: /Review the deck/ });
        expect(screen.queryByText('Discard your unsaved changes?')).toBeNull();
    });

    it('requires a fresh project choice if the destination disappears during capture', () => {
        const next = { ...project, id: 'trip', name: 'Trip' };
        setState({ desk: { ...fixture([]), projects: [project, next] } });
        show();
        click('Add task');
        change('Project', project.id);
        change('Task', 'Confirm dates');
        expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
        act(() => setState({ desk: { ...fixture([]), projects: [next] } }));
        expect(screen.getByLabelText('Project')).toHaveValue('');
        expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
        change('Project', next.id);
        expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
        expect(api).not.toHaveBeenCalled();
    });

    it('waits for chat ownership, then omits private-linked tasks, including from the project picker', () => {
        const hidden = { ...project, id: 'secret', name: 'Private project',
            links: [{ kind: 'chat' as const, id: 'p', message_id: null }] };
        setState({ sessionsReady: false, desk: { ...fixture([task(), { ...task('b'), project_id: hidden.id, owner: 'Hidden owner' }]),
            projects: [project, hidden] } });
        show();
        expect(screen.queryByText(/Hidden owner/)).toBeNull();
        expect(screen.queryByRole('checkbox')).toBeNull();
        act(() => {
            useChatStore.setState({ sessions: [{ id: 'p', private: true, document_ids: [] } as unknown as Session] });
            setState({ sessionsReady: true });
        });
        expect(screen.getAllByRole('checkbox')).toHaveLength(1);
        click('Add task');
        expect(screen.queryByText('Private project')).toBeNull();
        expect(within(screen.getByLabelText('Project')).getByText('Launch')).toBeTruthy();
    });

    it('focuses the requested task past page one even when every title is identical', () => {
        const tasks = Array.from({ length: 20 }, (_, i) => task('task-' + i.toString().padStart(2, '0')));
        setState({ desk: fixture(tasks), request: { project: 'release', task: 'task-17' } });
        show();
        expect(screen.getAllByRole('checkbox')).toHaveLength(6);
        expect(document.activeElement?.closest('.work-row')?.querySelector('[data-task]')).toHaveAttribute('data-task', 'task-17');
    });
});
