// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { cleanup, act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiFetch } from '../../services/api';
import { ApiError } from '../../services/apiErrors';
import { useChatStore } from '../../stores/chatStore';
import { leaveWork, useWorkStore } from '../../stores/workStore';
import type { Document, Session } from '../../types';
import type { WorkDesk, WorkProject, WorkTask } from '../../types/api.gen';
import { MyWork } from '../MyWork';
import { addTask, useQuickLine } from '../quickLine';
import { localDay } from '../taskModel';
import { workSources } from '../workModel';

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
    useQuickLine.setState(useQuickLine.getInitialState(), true);
});

describe('task list inside My work', () => {
    it('adds a planned day and timed deadline, checks off, undoes, edits and deletes the same project task', async () => {
        setState({ desk: fixture([]), request: { project: project.id } });
        show();
        click('Add with details');
        expect(screen.getByLabelText('Task')).toHaveFocus();
        change('Task', '  Send final copy  ');
        change('Owner', 'Ari');
        change('Plan for', '2028-09-15');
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

    it.each(['Draft a message', 'Find time'])('only puts a reviewable, minimal prompt in a draft for %s', label => {
        const prepare = vi.fn(() => true);
        show(prepare);
        click(/Review the brief/);
        click(label);
        expect(prepare).toHaveBeenCalledWith(expect.stringContaining('Review the brief'), [], undefined);
        expect(JSON.stringify(prepare.mock.calls)).not.toMatch(/Confidential|Local only|Ari/);
        expect(api).not.toHaveBeenCalled();
    });

    it.each([['open', false], ['waiting', true]] as const)('for a task that is %s, a drafted message asks for the next step: %s', (status, asks) => {
        setState({ desk: fixture([{ ...task(), title: 'Thank the plumber', status }]) });
        const prepare = vi.fn(() => true);
        show(prepare);
        if (status === 'waiting') click(/^Waiting/);
        click(/Thank the plumber/);
        click('Draft a message');
        expect(/next step/.test(JSON.stringify(prepare.mock.calls))).toBe(asks);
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
        click('Add with details');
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
        click('Add with details');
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
        click(/^Back/);
        expect(screen.getByText('Discard your unsaved changes?')).toBeVisible();
        click('Save');
        await screen.findByRole('checkbox', { name: /Review the deck/ });
        expect(screen.queryByText('Discard your unsaved changes?')).toBeNull();
    });

    it('requires a fresh project choice if the destination disappears during capture', () => {
        const next = { ...project, id: 'trip', name: 'Trip' };
        setState({ desk: { ...fixture([]), projects: [project, next] } });
        show();
        click('Add with details');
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
        expect(screen.queryByText(/Private project/)).toBeNull();
        // A project linked to nothing can't be private, so its task needn't wait.
        expect(screen.getAllByRole('checkbox')).toHaveLength(1);
        expect(screen.getByText(/Checking which chats are private/)).toBeVisible();
        act(() => {
            useChatStore.setState({ sessions: [{ id: 'p', private: true, document_ids: [] } as unknown as Session] });
            setState({ sessionsReady: true });
        });
        expect(screen.getAllByRole('checkbox')).toHaveLength(1);
        click('Add with details');
        expect(screen.queryByText('Private project')).toBeNull();
        expect(within(screen.getByLabelText('Project')).getByText('Launch')).toBeTruthy();
    });

    it('says why a task is missing instead of claiming there are none', () => {
        const hidden = { ...project, links: [{ kind: 'chat' as const, id: 'p', message_id: null }] };
        useChatStore.setState({ sessions: [{ id: 'p', private: true, document_ids: [] } as unknown as Session] });
        setState({ desk: { ...fixture(), projects: [hidden] } });
        show();
        expect(screen.getByText(/Some tasks aren’t listed here/)).toBeVisible();
        expect(screen.queryByText('Write down the first thing on your mind')).toBeNull();
        expect(screen.queryByText('Review the brief')).toBeNull();
    });

    it('does not blame a private chat when the file check failed', () => {
        const linked = { ...project, links: [{ kind: 'document' as const, id: 'd', message_id: null }] };
        setState({ desk: { ...fixture(), projects: [linked] }, library: 'failed' });
        show();
        expect(screen.queryByText(/Some tasks aren’t listed here/)).toBeNull();
    });

    it('follows a private file without naming it', () => {
        const doc = { id: 'tax', filename: 'Tax.pdf', filepath: 'C:/Home/Tax.pdf', indexed_at: '', indexing_status: 'complete', file_size: 1, sessions_using: 1 } as unknown as Document;
        useChatStore.setState({ documents: [doc], sessions: [{ id: 'p', private: true, document_ids: ['tax'] } as unknown as Session] });
        setState({ desk: { ...fixture(), watches: [{ kind: 'document', id: 'tax', note: 'Refund', seen: 'x', due: null, paused: false, shelved: false }] }, request: { tab: 'watching' } });
        show();
        expect(screen.getByText('A file from a private chat')).toBeVisible();
        expect(document.body.textContent).not.toMatch(/Tax\.pdf|Refund/);
    });

    it.each([null, 1000])('opens a private file it follows without naming it (due %s)', async (due) => {
        const doc = { id: 'tax', filename: 'Tax.pdf', filepath: 'C:/Home/Tax.pdf', indexed_at: '', indexing_status: 'complete', file_size: 1, sessions_using: 1 } as unknown as Document;
        useChatStore.setState({ documents: [doc], sessions: [{ id: 'p', private: true, document_ids: ['tax'] } as unknown as Session] });
        setState({ desk: { ...fixture(), watches: [{ kind: 'document', id: 'tax', note: 'Refund', seen: 'x', due, paused: false, shelved: false }] }, request: { tab: 'watching' } });
        show();
        click(/A file from a private chat/);
        expect(screen.getByRole('heading', { name: 'A file from a private chat' })).toBeVisible();
        expect(document.body.textContent).not.toMatch(/Tax\.pdf|Refund|Home/);
        click(/^(Done|Stop following|Mark reviewed)$/);
        await waitFor(() => expect(api).toHaveBeenCalled());
        expect(document.body.textContent).not.toMatch(/Tax\.pdf|Refund|Home/);
    });

    it('keeps the note of a followed chat that turned private to itself', () => {
        useChatStore.setState({ sessions: [{ id: 'p', title: 'Divorce', private: true, document_ids: [] } as unknown as Session] });
        setState({ desk: { ...fixture(), watches: [{ kind: 'chat', id: 'p', note: 'Call lawyer', seen: '1', due: 1000, paused: false, shelved: false }] }, request: { tab: 'watching' } });
        show();
        expect(document.body.textContent).not.toMatch(/Call lawyer|Divorce/);
        click(/Unavailable|no longer/i);
        expect(document.body.textContent).not.toMatch(/Call lawyer|Divorce/);
    });

    it('keeps an open follow form while the chat list is read again', () => {
        const doc = { id: 'plan', filename: 'Plan.pdf', filepath: 'C:/Plan.pdf', indexed_at: '', indexing_status: 'complete', file_size: 1, sessions_using: 1 } as unknown as Document;
        useChatStore.setState({ documents: [doc], sessions: [{ id: 'c', title: 'Trip', private: false, document_ids: ['plan'] } as unknown as Session] });
        setState({ request: { watch: { kind: 'document', id: 'plan' } } });
        show();
        const note = screen.getByLabelText('Note to myself');
        note.focus();
        change('Note to myself', 'Half a tho');
        act(() => setState({ sessionsReady: false }));
        expect(screen.getByLabelText('Note to myself')).toBe(note);
        expect(note).toHaveFocus();
    });

    it.each([['chat', 'p'], ['document', 'tax']] as const)('keeps the note of a followed %s hidden until the lists say it is not private', (kind, id) => {
        setState({ sessionsReady: false, desk: { ...fixture(), watches: [{ kind, id, note: 'Call lawyer', seen: '1', due: 1000, paused: false, shelved: false }] }, request: { tab: 'watching' } });
        const { unmount } = show();
        expect(document.body.textContent).not.toContain('Call lawyer');
        unmount();
        setState({ request: { watch: { kind, id } } });
        show();
        expect(document.body.textContent).not.toContain('Call lawyer');
    });

    it('puts the cursor in the form when no field was used before Keep editing', () => {
        const linked = { ...project, links: [{ kind: 'chat' as const, id: 'c', message_id: null }] };
        useChatStore.setState({ sessions: [{ id: 'c', title: 'Trip', private: false, document_ids: [] } as unknown as Session] });
        setState({ desk: { ...fixture(), projects: [linked] }, request: { project: project.id } });
        show();
        click('Edit project');
        fireEvent.click(document.querySelector('.work-picked')!);
        (document.activeElement as HTMLElement).blur();
        fireEvent.click(screen.getByRole('button', { name: 'Close' }));
        const keep = screen.getByRole('button', { name: 'Keep editing' });
        keep.focus();
        fireEvent.click(keep);
        expect(document.activeElement).toBe(document.querySelector('.work-body form :is(input, textarea)'));
    });

    it('puts the cursor back in the note after a click on blank space', () => {
        setState({ request: { watch: { kind: 'project', id: project.id } } });
        const { container } = show();
        const note = screen.getByLabelText('Note to myself');
        note.focus();
        change('Note to myself', 'Ask Sam');
        (container.ownerDocument.querySelector('.work-body') as HTMLElement).focus();
        fireEvent.click(screen.getByRole('button', { name: 'Close' }));
        const keep = screen.getByRole('button', { name: 'Keep editing' });
        keep.focus();
        fireEvent.click(keep);
        expect(note).toHaveFocus();
    });

    it('puts the cursor back in the note after leaving by the close button', () => {
        setState({ request: { watch: { kind: 'project', id: project.id } } });
        show();
        const note = screen.getByLabelText('Note to myself');
        note.focus();
        change('Note to myself', 'Ask Sam');
        const close = screen.getByRole('button', { name: 'Close' });
        close.focus();
        fireEvent.click(close);
        const keep = screen.getByRole('button', { name: 'Keep editing' });
        keep.focus();
        fireEvent.click(keep);
        expect(note).toHaveFocus();
    });

    it('leaves a paused follow paused when only its note changes, and wakes it for a new date', async () => {
        const watch = { kind: 'project' as const, id: project.id, note: 'Old', seen: '', due: Date.now() + 9e8, paused: true, shelved: false };
        setState({ desk: { ...fixture(), watches: [watch] }, request: { watch: { kind: 'project', id: project.id } } });
        const { unmount } = show();
        change('Note to myself', 'New');
        click('Save');
        await waitFor(() => expect(getState().desk?.watches[0].note).toBe('New'));
        expect(getState().desk?.watches[0].paused).toBe(true);
        unmount();
        setState({ request: { watch: { kind: 'project', id: project.id } } });
        show();
        change('Bring back on', localDay(Date.now(), 3));
        click('Save');
        await waitFor(() => expect(getState().desk?.watches[0].paused).toBe(false));
    });

    it.each(['Keep editing', 'Escape'])('puts the cursor back in the form after %s', how => {
        show();
        click(/Review the brief/);
        const field = screen.getByLabelText('Task');
        field.focus();
        change('Task', 'Changed');
        fireEvent.keyDown(document.activeElement!, { key: 'Escape' });
        const keep = screen.getByRole('button', { name: 'Keep editing' });
        keep.focus();
        if (how === 'Escape') fireEvent.keyDown(keep, { key: 'Escape' });
        else fireEvent.click(keep);
        expect(screen.queryByRole('button', { name: 'Keep editing' })).toBeNull();
        expect(field).toHaveFocus();
    });

    it('keeps a project on the list when its reminder moves to tomorrow', async () => {
        const watch = { kind: 'project' as const, id: project.id, note: '', seen: '', due: 1000, paused: false, shelved: false };
        setState({ desk: { ...fixture(), watches: [watch] }, request: { watch: { kind: 'project', id: project.id } } });
        show();
        click('Tomorrow');
        await screen.findByText('Back tomorrow');
        expect(getState().desk?.watches[0]).toMatchObject({ shelved: false });
        expect(getState().desk!.watches[0].due).toBeGreaterThan(Date.now());
    });

    it('names the task limit when a new task does not fit', async () => {
        setState({ desk: fixture(Array.from({ length: 5000 }, (_, i) => task('t' + i))) });
        show();
        change('Add a task', 'Buy milk');
        click('Add');
        expect(await screen.findByText(/You have 5,000 tasks/)).toBeVisible();
        expect(api).not.toHaveBeenCalled();
    });

    it('offers a way on when the saved work cannot be read', async () => {
        setState({ desk: null });
        api.mockRejectedValueOnce(new ApiError('x', 500, 'x', 'unreadable'));
        show();
        expect(await screen.findByRole('alert')).toHaveTextContent('It is still on this PC');
        api.mockResolvedValueOnce({ ...fixture([]), revision: 0, projects: [] });
        click('Start fresh, keep the old copy');
        expect(await screen.findByLabelText('Add a task')).toBeVisible();
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('focuses the requested task past page one even when every title is identical', () => {
        const tasks = Array.from({ length: 20 }, (_, i) => task('task-' + i.toString().padStart(2, '0')));
        setState({ desk: fixture(tasks), request: { project: 'release', task: 'task-17' } });
        show();
        expect(screen.getAllByRole('checkbox')).toHaveLength(6);
        expect(document.activeElement?.closest('.work-row')?.querySelector('[data-task]')).toHaveAttribute('data-task', 'task-17');
    });

    /** Saves wait here until the test lets them finish, one at a time. */
    const slowSaves = () => {
        const waiting: ((outcome?: Error) => void)[] = [];
        api.mockImplementation((_method, _url, body) => new Promise((resolve, reject) => {
            const data = body as WorkDesk;
            waiting.push(problem => problem ? reject(problem) : resolve({ ...data, revision: data.revision + 1 }));
        }));
        return async (problem?: Error) => {
            await waitFor(() => expect(waiting.length).toBeGreaterThan(0));
            await act(async () => { waiting.shift()!(problem); });
        };
    };
    const named = (id: string, title: string, extra: Partial<WorkTask> = {}) => ({ ...task(id), title, status: 'open' as const, ...extra });
    const box = (name: RegExp) => screen.getByRole('checkbox', { name });
    const undoText = () => document.querySelector('.work-task-undo [role=status]')?.textContent;

    it('fills a box at once and keeps every tick made while the first is still saving', async () => {
        const release = slowSaves();
        setState({ desk: fixture([named('a', 'One'), named('b', 'Two'), named('c', 'Three')]) });
        show();
        for (const name of [/One/, /Two/, /Three/]) {
            fireEvent.click(box(name));
            expect(box(name)).toBeChecked();
        }
        expect(getState().desk?.tasks?.some(t => t.status === 'done')).toBe(false);
        await release(); await release(); await release();
        await screen.findByText('All caught up');
        expect(getState().desk?.tasks?.map(t => t.status)).toEqual(['done', 'done', 'done']);
    });

    it('takes back the last tick first, then the one before it', async () => {
        setState({ desk: fixture([named('a', 'One'), named('b', 'Two')]) });
        show();
        fireEvent.click(box(/One/));
        await waitFor(() => expect(undoText()).toContain('One'));
        fireEvent.click(box(/Two/));
        await waitFor(() => expect(undoText()).toContain('Two'));
        click('Undo');
        await waitFor(() => expect(undoText()).toContain('One'));
        expect(await screen.findByRole('checkbox', { name: /Two/ })).not.toBeChecked();
        click('Undo');
        await screen.findByRole('checkbox', { name: /One/ });
        expect(getState().desk?.tasks?.map(t => t.status)).toEqual(['open', 'open']);
    });

    it('puts a tick back and names the task when its save fails, even if a later one lands', async () => {
        const release = slowSaves();
        setState({ desk: fixture([named('a', 'One'), named('b', 'Two')]) });
        show();
        fireEvent.click(box(/One/));
        fireEvent.click(box(/Two/));
        await release(new Error('Disk busy'));
        await release();
        expect(await screen.findByText(/“One” wasn’t updated/)).toBeVisible();
        await waitFor(() => expect(box(/One/)).not.toBeChecked());
        await waitFor(() => expect(screen.queryByRole('checkbox', { name: /Two/ })).toBeNull());
        expect(getState().desk?.tasks?.map(t => t.status)).toEqual(['open', 'done']);
    });

    it('returns a waiting task to waiting when a tick is taken straight back', async () => {
        const release = slowSaves();
        show();
        fireEvent.click(screen.getByRole('checkbox'));
        fireEvent.click(screen.getByRole('checkbox'));
        expect(screen.getByRole('checkbox')).not.toBeChecked();
        await release(); await release();
        await waitFor(() => expect(getState().desk?.revision).toBe(3));
        expect(read()).toMatchObject({ status: 'waiting', completed_at: null });
    });

    it('moves a keyboard user on to the next task', async () => {
        setState({ desk: fixture([named('a', 'One', { created_at: 1 }), named('b', 'Two', { created_at: 2 })]) });
        show();
        box(/One/).focus();
        fireEvent.click(box(/One/));
        await waitFor(() => expect(screen.queryByRole('checkbox', { name: /One/ })).toBeNull());
        expect(box(/Two/)).toHaveFocus();
    });

    const line = () => screen.getByLabelText('Add a task');
    const write = (title: string) => { fireEvent.change(line(), { target: { value: title } }); fireEvent.submit(line()); };

    it('accepts a first task with no project and keeps the next one in the same place', async () => {
        setState({ desk: { ...fixture([]), projects: [] } });
        show();
        write('Buy stamps');
        write('  Call Dana  ');
        expect(line()).toHaveValue('');
        expect(line()).toHaveFocus();
        await screen.findByRole('checkbox', { name: /Call Dana/ });
        const { desk } = getState();
        expect(desk?.projects.map(p => p.name)).toEqual(['My tasks']);
        expect(desk?.tasks?.map(t => [t.title, t.project_id])).toEqual(
            ['Buy stamps', 'Call Dana'].map(title => [title, desk?.projects[0].id]));
    });

    it('plans a quick task for today and lets it be taken back', async () => {
        setState({ desk: fixture([]) });
        show();
        change('When', 'today');
        write('Water the plants');
        await screen.findByRole('checkbox', { name: /Water the plants/ });
        expect(screen.getByRole('heading', { name: 'Added' })).toBeVisible();
        expect(read()).toMatchObject({ planned_date: localDay(Date.now()), due_date: null });
        expect(getState().desk?.projects.find(p => p.id === read()?.project_id)?.name).toBe('My tasks');
        click('Undo');
        await waitFor(() => expect(getState().desk?.tasks).toEqual([]));
    });

    it('keeps the words of a quick task that was not saved and adds it once on retry', async () => {
        setState({ desk: fixture([]) });
        api.mockRejectedValueOnce(new Error('Disk busy'));
        show();
        write('Do not lose me');
        expect(await screen.findByText('“Do not lose me” wasn’t added.')).toBeVisible();
        click('Try again');
        await screen.findByRole('checkbox', { name: /Do not lose me/ });
        expect(getState().desk?.tasks).toHaveLength(1);
        expect(screen.queryByText(/wasn’t added/)).toBeNull();
    });

    it('carries the quick line into the full form and asks before dropping it', () => {
        setState({ desk: fixture([]) });
        show();
        fireEvent.change(line(), { target: { value: 'Plan the offsite' } });
        change('When', 'tomorrow');
        click('Add with details');
        expect(screen.getByLabelText('Task')).toHaveValue('Plan the offsite');
        expect(screen.getByLabelText('Plan for')).toHaveValue(localDay(Date.now(), 1));
        click(/^Back/);
        expect(screen.getByText('Discard your unsaved changes?')).toBeVisible();
    });

    it('sorts the list under day headings and never repeats them in the dates', () => {
        const day = (n: number) => localDay(Date.now(), n);
        setState({ desk: fixture([
            named('a', 'Late one', { due_date: day(-1) }), named('b', 'Due one', { due_date: day(0) }),
            named('c', 'Planned one', { due_date: null, planned_date: day(0) }),
            named('d', 'Next one', { due_date: day(1) }), named('e', 'Loose one', { due_date: null }),
        ]) });
        show();
        expect(screen.getAllByRole('heading', { level: 3 }).map(h => h.textContent)).toEqual(['Overdue', 'Today', 'Upcoming', 'No date']);
        const dates = Array.from(document.querySelectorAll('.work-task-dates')).map(d => d.textContent);
        expect(dates.slice(1)).toEqual(['Due today', '', 'Due tomorrow', '']);
        expect(dates[0]).not.toMatch(/overdue/i);
        expect(screen.queryByRole('button', { name: /Waiting|Completed/ })).toBeNull();
    });

    it('saves an edit only when there is one, also with Ctrl+Enter', async () => {
        show();
        click(/Review the brief/);
        expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
        change('Task', 'Review the deck');
        expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
        fireEvent.keyDown(screen.getByLabelText('Task notes'), { key: 'Enter', ctrlKey: true });
        await waitFor(() => expect(read()?.title).toBe('Review the deck'));
    });

    it('empties the search on the first Escape and closes on the second', () => {
        show();
        const search = screen.getByRole('searchbox');
        search.focus();
        fireEvent.change(search, { target: { value: 'brief' } });
        fireEvent.keyDown(search, { key: 'Escape' });
        expect(search).toHaveValue('');
        expect(getState().request).not.toBeNull();
        fireEvent.keyDown(search, { key: 'Escape' });
        expect(getState().request).toBeNull();
    });

    it('explains a tab only when asked, and Escape closes just the explanation', () => {
        setState({ request: { tab: 'watching' } });
        show();
        expect(document.body).not.toHaveTextContent('GAIA checks its own activity');
        const help = screen.getAllByRole('button', { name: 'How this works' })[0];
        fireEvent.focus(help);
        expect(screen.getByRole('tooltip')).toHaveTextContent('GAIA checks its own activity');
        fireEvent.keyDown(help, { key: 'Escape' });
        expect(screen.queryByRole('tooltip')).toBeNull();
        expect(getState().request).not.toBeNull();
    });

    it('turns a next step into a task in one save', async () => {
        setState({ desk: { ...fixture([]), projects: [{ ...project, next_step: 'Confirm the date' }] }, request: { project: project.id } });
        show();
        click('Make it a task');
        await screen.findByRole('checkbox', { name: /Confirm the date/ });
        expect(getState().desk).toMatchObject({ revision: 2, projects: [{ next_step: '' }], tasks: [{ title: 'Confirm the date' }] });
        expect(screen.queryByRole('button', { name: 'Make it a task' })).toBeNull();
    });

    const garden: WorkProject = { ...project, id: 'garden', name: 'Garden' };
    const tax: WorkProject = { ...project, id: 'tax', name: 'Tax', links: [{ kind: 'document', id: 'w2', message_id: null }] };
    const doc = { id: 'w2', filename: 'W2.pdf', filepath: 'C:/Tax/W2.pdf' } as Document;
    const enter = (title: string) => {
        fireEvent.change(line(), { target: { value: title } });
        fireEvent.submit(line().closest('form')!);
    };
    const titles = () => getState().desk?.tasks?.map(item => item.title);

    it('files a quick task where its writer chose, even while library files are being checked', async () => {
        useChatStore.setState({ documents: [doc] });
        setState({ desk: { ...fixture([{ ...named('t', 'File the return'), project_id: 'tax' }]), projects: [garden, tax] } });
        show();
        expect(screen.getByLabelText('Project')).toHaveDisplayValue('My tasks');
        change('Project', 'tax');
        act(() => setState({ library: 'checking' }));
        expect(screen.getByLabelText('Project')).toHaveValue('tax');
        enter('Ask about the refund');
        await waitFor(() => expect(titles()).toContain('Ask about the refund'));
        expect(getState().desk?.tasks?.find(item => item.title === 'Ask about the refund')?.project_id).toBe('tax');
        expect(getState().desk?.projects).toHaveLength(2);
    });

    it('adds to My tasks at once while the files of other projects are being checked', async () => {
        useChatStore.setState({ documents: [doc] });
        setState({ library: 'checking', desk: { ...fixture([{ ...named('t', 'File the return'), project_id: 'tax' }]), projects: [tax] } });
        show();
        enter('Buy milk');
        await waitFor(() => expect(titles()).toContain('Buy milk'));
        const { desk } = getState();
        expect(desk?.projects.find(p => p.id === desk.tasks?.find(item => item.title === 'Buy milk')?.project_id)?.name).toBe('My tasks');
        expect(screen.queryByText('Tax')).toBeNull();
    });

    it('makes My tasks from the full form when the quick box offered it', async () => {
        setState({ desk: { ...fixture([]), projects: [garden, tax] } });
        show();
        change('Add a task', 'Buy milk');
        click('Add with details');
        expect(screen.getByLabelText('Project')).toHaveDisplayValue('My tasks');
        click('Save');
        await waitFor(() => expect(titles()).toEqual(['Buy milk']));
        const { desk } = getState();
        expect(desk?.projects.filter(p => p.name === 'My tasks').map(p => p.id)).toEqual([desk?.tasks?.[0].project_id]);
    });

    it('waits while My tasks itself is being checked instead of making a second one', () => {
        useChatStore.setState({ documents: [doc] });
        setState({ library: 'checking', desk: { ...fixture([]), projects: [{ ...tax, name: 'My tasks' }] } });
        show();
        enter('Ask about the refund');
        expect(api).not.toHaveBeenCalled();
        expect(line()).toHaveValue('Ask about the refund');
        act(() => setState({ library: 'ready' }));
        expect(screen.getByRole('button', { name: 'Add' })).toBeEnabled();
    });

    it('says so when a save fails after its list has closed, and can still add the task', async () => {
        const next = slowSaves();
        show();
        enter('Pay the deposit');
        click('Projects');
        await next(new ApiError('Down', 500, 'Down', null));
        expect(await screen.findByRole('alert')).toHaveTextContent('“Pay the deposit” wasn’t added.');
        click('Try again');
        await next();
        await waitFor(() => expect(titles()).toContain('Pay the deposit'));
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('keeps half-typed words through a chat refresh, a search and another tab', () => {
        show();
        fireEvent.change(line(), { target: { value: 'Call the pl' } });
        line().focus();
        act(() => setState({ sessionsReady: false }));
        expect(line()).toHaveValue('Call the pl');
        expect(line()).toHaveFocus();
        expect(screen.getByText('Review the brief')).toBeVisible();
        act(() => setState({ sessionsReady: true }));
        fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'brief' } });
        expect(screen.queryByRole('textbox', { name: 'Add a task' })).toBeNull();
        fireEvent.change(screen.getByRole('searchbox'), { target: { value: '' } });
        expect(line()).toHaveValue('Call the pl');
        click('Projects');
        click('Tasks');
        expect(line()).toHaveValue('Call the pl');
    });

    it('archives a project without undoing what another window wrote in it', async () => {
        const theirs = { ...fixture(), revision: 5, projects: [{ ...project, notes: 'Written elsewhere', updated: 9 }] };
        api.mockRejectedValueOnce(new ApiError('Conflict', 409, 'Stale', null)).mockResolvedValueOnce(theirs);
        setState({ request: { project: project.id } });
        show();
        fireEvent.click(screen.getByRole('checkbox', { name: /Review the brief/ }));
        click('More project actions');
        click('Archive');
        await waitFor(() => expect(getState().desk?.projects[0].archived).toBe(true));
        expect(getState().desk?.projects[0].notes).toBe('Written elsewhere');
        expect(read()?.status).toBe('done');
    });

    it('undoes one change on a double-click', async () => {
        setState({ desk: fixture([named('a', 'One'), named('b', 'Two')]) });
        show();
        fireEvent.click(screen.getByRole('checkbox', { name: 'Complete “One”' }));
        fireEvent.click(screen.getByRole('checkbox', { name: 'Complete “Two”' }));
        await waitFor(() => expect(getState().desk?.tasks?.every(item => item.status === 'done')).toBe(true));
        // Both ticks have settled once their rows are gone.
        await waitFor(() => expect(screen.queryAllByRole('checkbox')).toEqual([]));
        fireEvent.click(screen.getByRole('button', { name: 'Undo' }), { detail: 1 });
        fireEvent.click(screen.getByRole('button', { name: 'Undo' }), { detail: 2 });
        await screen.findByRole('checkbox', { name: /^Complete/ });
        expect(getState().desk?.tasks?.filter(item => item.status === 'done')).toHaveLength(1);
    });

    it('shows a new task at the top of a long list', async () => {
        setState({ request: { project: project.id }, desk: fixture(Array.from({ length: 9 }, (_, i) => named('n' + i, 'Task ' + i, { due_date: null }))) });
        show();
        enter('Right here');
        const box = await screen.findByRole('checkbox', { name: 'Complete “Right here”' });
        expect(box).toBe(screen.getAllByRole('checkbox')[0]);
        expect(screen.getByRole('heading', { name: 'Added' })).toBeVisible();
    });

    it('does not mistake a tick for someone else editing the project', async () => {
        const next = slowSaves();
        setState({ request: { project: project.id } });
        show();
        fireEvent.click(screen.getByRole('checkbox', { name: /Review the brief/ }));
        click('More project actions');
        fireEvent.click(screen.getAllByRole('button', { name: 'Edit project' })[0]);
        await next();
        change('Next step', 'Ship it');
        expect(screen.queryByRole('alert')).toBeNull();
        click('Save project');
        await next();
        await waitFor(() => expect(getState().desk?.projects[0].next_step).toBe('Ship it'));
        expect(read()?.status).toBe('done');
    });

    it('keeps the first completion date when a finished task is ticked straight back', async () => {
        setState({ desk: fixture([named('a', 'Old win', { status: 'done', completed_at: 1234 })]) });
        show();
        click(/^Completed/);
        fireEvent.click(screen.getByRole('checkbox', { name: 'Reopen “Old win”' }));
        fireEvent.click(screen.getByRole('checkbox', { name: 'Complete “Old win”' }));
        await waitFor(() => expect(getState().desk?.revision).toBe(3));
        expect(read()).toMatchObject({ status: 'done', completed_at: 1234 });
    });

    it('leaves a view chosen while the task was still saving', async () => {
        const next = slowSaves();
        setState({ desk: fixture([named('a', 'Done one', { status: 'done', completed_at: 5 }), named('b', 'Due one', { due_date: localDay(Date.now()) })]) });
        show();
        click(/^Completed/);
        enter('Someday soon');
        click(/^Today/);
        await next();
        expect(screen.getByRole('button', { name: /^Today/ })).toHaveAttribute('aria-pressed', 'true');
    });

    it('gives a task a new home when its project went away before the retry', async () => {
        api.mockRejectedValueOnce(new ApiError('Down', 500, 'Down', null));
        show();
        enter('Keep me');
        await screen.findByRole('alert');
        act(() => setState({ desk: { ...fixture([]), projects: [{ ...project, archived: true }] } }));
        click('Try again');
        await waitFor(() => expect(titles()).toEqual(['Keep me']));
        const [archived, made] = [project.id, getState().desk!.projects.find(p => p.name === 'My tasks')!.id];
        expect(made).not.toBe(archived);
        expect(read()?.project_id).toBe(made);
    });

    it('takes back the list a first task made, unless it holds something else', async () => {
        setState({ desk: { ...fixture([]), projects: [] } });
        show();
        enter('Oops');
        fireEvent.click(await screen.findByRole('button', { name: 'Undo' }));
        await waitFor(() => expect(getState().desk).toMatchObject({ projects: [], tasks: [] }));
    });

    it('says when a plan has slipped', () => {
        setState({ desk: fixture([named('a', 'Slipped', { due_date: null, planned_date: localDay(Date.now(), -1) })]) });
        show();
        expect(document.querySelector('.work-task-dates')).toHaveTextContent('Planned · Yesterday');
    });

    it('says a plan has slipped beside a later deadline, but not once the task is overdue', () => {
        const day = (n: number) => localDay(Date.now(), n);
        setState({ desk: fixture([
            named('a', 'Slipped', { due_date: day(3), planned_date: day(-1) }),
            named('b', 'Overdue', { due_date: day(-1), planned_date: day(-2) }),
        ]) });
        show();
        const dates = [...document.querySelectorAll('.work-task-dates')].map(el => el.textContent);
        expect(dates.filter(text => text?.includes('Planned'))).toHaveLength(1);
        expect(dates.find(text => text?.includes('Planned'))).toContain('Due');
    });

    const secret: WorkProject = { ...project, id: 'secret', name: 'Divorce', links: [{ kind: 'chat', id: 'p', message_id: null }] };
    const privateChat = { id: 'p', private: true, document_ids: [] } as unknown as Session;
    const down = () => new ApiError('Down', 500, 'Down', null);

    it('names no project until the chat list says what is private', async () => {
        setState({ sessionsReady: false, desk: { ...fixture([{ ...named('s', 'Call lawyer'), project_id: 'secret' }]), projects: [garden, secret] } });
        show();
        expect(document.body).not.toHaveTextContent('Divorce');
        enter('Buy seeds');
        await waitFor(() => expect(titles()).toContain('Buy seeds'));
        expect(getState().desk?.tasks?.find(item => item.title === 'Buy seeds')?.project_id).not.toBe('secret');
        expect(document.body).not.toHaveTextContent('Divorce');
        act(() => {
            useChatStore.setState({ sessions: [privateChat] });
            setState({ sessionsReady: true });
        });
        expect(document.body).not.toHaveTextContent('Divorce');
    });

    it('starts a new list when the old My tasks holds a private chat', async () => {
        useChatStore.setState({ sessions: [privateChat] });
        setState({ desk: { ...fixture([]), projects: [{ ...secret, name: 'My tasks' }] } });
        show();
        enter('Buy seeds');
        await screen.findByRole('checkbox', { name: 'Complete “Buy seeds”' });
        expect(read()?.project_id).not.toBe('secret');
    });

    it('waits for the check of a picked project even when another is in sight', () => {
        useQuickLine.setState({ lines: { '': { title: '', day: 'someday', picked: 'tax' } } });
        useChatStore.setState({ documents: [doc] });
        setState({ library: 'checking', desk: { ...fixture([{ ...named('t', 'File the return'), project_id: 'tax' }]), projects: [{ ...garden, name: 'My tasks' }, tax] } });
        show();
        enter('Ask refund');
        expect(api).not.toHaveBeenCalled();
        act(() => setState({ library: 'ready' }));
        expect(screen.getByLabelText('Project')).toHaveValue('tax');
    });

    it('does not bring back a failed add after its task turned up and was deleted', async () => {
        api.mockRejectedValueOnce(down());
        show();
        enter('Pay rent');
        await screen.findByRole('alert');
        const lost = useQuickLine.getState().unsaved[0].task!;
        act(() => setState({ desk: { ...fixture([lost]), revision: 2 } }));
        expect(screen.queryByRole('alert')).toBeNull();
        act(() => setState({ desk: { ...fixture([]), revision: 3 } }));
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('names a failed task from a private project only on its own page', async () => {
        useChatStore.setState({ sessions: [privateChat] });
        api.mockRejectedValueOnce(down());
        setState({ desk: { ...fixture([]), projects: [garden, secret] }, request: { tab: 'projects' } });
        show();
        click(/Divorce/);
        enter('Call lawyer');
        expect(await screen.findByRole('alert')).toHaveTextContent('Call lawyer');
        click(/^Back/);
        expect(await screen.findByRole('alert')).toHaveTextContent('A task in a private project wasn’t saved.');
        expect(document.body).not.toHaveTextContent('Call lawyer');
    });

    it('makes one task and no complaint when Make it a task is double-clicked', async () => {
        setState({ desk: { ...fixture([]), projects: [{ ...project, next_step: 'Confirm the date' }] }, request: { project: project.id } });
        show();
        const make = screen.getByRole('button', { name: 'Make it a task' });
        fireEvent.click(make);
        fireEvent.click(make);
        await screen.findByRole('checkbox', { name: /Confirm the date/ });
        expect(titles()).toEqual(['Confirm the date']);
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('says nothing when a failed tick was already taken back', async () => {
        const next = slowSaves();
        setState({ desk: fixture([named('a', 'One')]) });
        show();
        fireEvent.click(screen.getByRole('checkbox', { name: 'Complete “One”' }));
        fireEvent.click(screen.getByRole('checkbox', { name: 'Reopen “One”' }));
        await next(down());
        await act(async () => { await new Promise(done => setTimeout(done, 400)); });
        expect(read()?.status).toBe('open');
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('goes back to the first page to show a new task', async () => {
        setState({ request: { project: project.id }, desk: fixture(Array.from({ length: 9 }, (_, i) => named('n' + i, 'Task ' + i, { due_date: null }))) });
        show();
        fireEvent.click(screen.getAllByRole('button', { name: 'Next' })[0]);
        expect(screen.queryByRole('checkbox', { name: 'Complete “Task 0”' })).toBeNull();
        enter('Right here');
        await waitFor(() => expect(screen.getAllByRole('checkbox')[0]).toHaveAccessibleName('Complete “Right here”'));
    });

    it('never saves a follow-up over a newer one from another window', async () => {
        const watch = { kind: 'project' as const, id: project.id, seen: '', due: Date.now() + 9e8, paused: false, shelved: false, note: 'Mine' };
        const theirs = { ...fixture(), revision: 5, watches: [{ ...watch, note: 'Theirs' }] };
        api.mockRejectedValueOnce(new ApiError('Conflict', 409, 'Stale', null)).mockResolvedValueOnce(theirs);
        const base = { ...fixture(), watches: [watch] };
        setState({ desk: base });
        const { save } = getState();
        const tick = save(d => ({ ...d, tasks: d.tasks!.map(item => ({ ...item, updated: 9 })) }), 'task');
        setState({ request: { tab: 'watching' } });
        show();
        fireEvent.click(document.querySelector<HTMLElement>('.work-row .work-main')!);
        fireEvent.change(document.querySelector('.work-fields textarea, .work-fields input:not([type])')!, { target: { value: 'My version' } });
        fireEvent.submit(document.querySelector('.work-fields')!.closest('form')!);
        await act(async () => { await tick; });
        await waitFor(() => expect(getState().desk?.watches[0].note).toBe('Theirs'));
    });

    it('leaves a deleted project without taking My work down', async () => {
        setState({ request: { tab: 'archive' }, desk: { ...fixture(), projects: [{ ...project, archived: true }] } });
        show();
        click(/^Launch/);
        click('Delete project');
        click('Delete project');
        await waitFor(() => expect(getState().desk?.projects).toEqual([]));
        expect(screen.getByRole('dialog')).toBeVisible();
    });

    it('stays open when another window deletes the project on screen', () => {
        setState({ request: { project: project.id } });
        show();
        act(() => setState({ desk: { ...fixture([]), revision: 9, projects: [] } }));
        expect(screen.getByRole('dialog')).toBeVisible();
    });

    it('waits for a picked project made since the last check instead of using another', () => {
        useChatStore.setState({ documents: [doc] });
        useQuickLine.setState({ known: ['garden'], lines: { '': { title: '', day: 'someday', picked: 'tax' } } });
        setState({ library: 'checking', desk: { ...fixture([{ ...named('t', 'File the return'), project_id: 'tax' }]), projects: [garden, tax] } });
        show();
        enter('Ask refund');
        expect(api).not.toHaveBeenCalled();
        expect(line()).toHaveValue('Ask refund');
        act(() => setState({ library: 'ready' }));
        expect(screen.getByLabelText('Project')).toHaveValue('tax');
    });

    it('keeps the keyboard on its row when a slow add lands', async () => {
        const next = slowSaves();
        setState({ request: { project: project.id }, desk: fixture(Array.from({ length: 9 }, (_, i) => named('n' + i, 'Task ' + i, { due_date: null }))) });
        show();
        enter('Right here');
        fireEvent.click(screen.getAllByRole('button', { name: 'Next' })[0]);
        expect(document.activeElement).toHaveAttribute('data-task');
        await next();
        await waitFor(() => expect(titles()).toContain('Right here'));
        await screen.findByRole('button', { name: 'Undo' });
        expect(document.activeElement).toHaveAttribute('data-task');
    });

    it('asks before putting away a follow-up that another window just changed', async () => {
        const watch = { kind: 'project' as const, id: project.id, seen: '', due: Date.now() + 9e8, paused: false, shelved: false, note: 'Mine' };
        setState({ request: { project: project.id }, desk: { ...fixture(), watches: [watch] } });
        show();
        click('More project actions');
        click('Put away until…');
        act(() => setState({ desk: { ...fixture(), revision: 5, watches: [{ ...watch, note: 'Theirs' }] } }));
        fireEvent.submit(document.querySelector('.work-fields')!.closest('form')!);
        await act(async () => {});
        expect(getState().desk?.watches[0].note).toBe('Theirs');
        expect(screen.getByRole('alert')).toBeVisible();
    });

    it('puts away a project whose reminder has already come until a day still ahead', async () => {
        const watch = { kind: 'project' as const, id: project.id, seen: '', due: Date.now() - 3 * 864e5, paused: false, shelved: false, note: '' };
        setState({ request: { project: project.id }, desk: { ...fixture(), watches: [watch] } });
        show();
        click('More project actions');
        click('Put away until…');
        click('Save');
        await waitFor(() => expect(getState().desk?.watches[0].shelved).toBe(true));
        expect(getState().desk!.watches[0].due).toBeGreaterThan(Date.now());
    });

    it('gives the keyboard a place when a new task pushes its row to the next page', async () => {
        const next = slowSaves();
        setState({ request: { project: project.id }, desk: fixture(Array.from({ length: 9 }, (_, i) => named('n' + i, 'Task ' + i, { due_date: null }))) });
        show();
        enter('Right here');
        screen.getAllByRole('checkbox')[5].focus();
        await next();
        await screen.findByRole('button', { name: 'Undo' });
        expect(line()).toHaveFocus();
    });

    it('keeps a private task unnamed after another window deletes its project', async () => {
        useChatStore.setState({ sessions: [privateChat] });
        setState({ desk: { ...fixture([]), projects: [garden, secret] } });
        useQuickLine.setState({ unsaved: [] });
        show();
        api.mockRejectedValueOnce(down());
        await act(async () => { await addTask(named('x', 'Call lawyer', { project_id: 'secret' }), 'My tasks', workSources([privateChat], [], [], [garden, secret])); });
        expect(screen.getByRole('alert')).toHaveTextContent('A task in a private project wasn’t saved.');
        act(() => setState({ desk: { ...fixture([]), revision: 9, projects: [garden] } }));
        expect(screen.getByRole('alert')).toBeVisible();
        expect(document.body).not.toHaveTextContent('Call lawyer');
    });

    const alerts = () => screen.queryAllByRole('alert').map(el => el.textContent).join(' ');
    const conflict = () => new ApiError('Changed', 409, 'Changed', null);
    const quick = (title: string) => {
        fireEvent.change(screen.getByRole('textbox', { name: 'Add a task' }), { target: { value: title } });
        fireEvent.submit(screen.getByRole('textbox', { name: 'Add a task' }).closest('form')!);
    };
    /** Window B deletes the private project. This window finds out from its next save. */
    const deletedElsewhere = () => api.mockImplementationOnce(async () => { throw conflict(); })
        .mockImplementationOnce(async () => ({ ...fixture([]), revision: 9, projects: [garden] }));

    it('files the next task in the project the picker shows after My tasks is made', async () => {
        setState({ desk: { ...fixture([]), projects: [garden, project] } });
        show();
        fireEvent.change(screen.getByRole('combobox', { name: 'Project' }), { target: { value: 'my-tasks' } });
        quick('First');
        await waitFor(() => expect(getState().desk?.tasks).toHaveLength(1));
        act(() => setState(({ desk }) => ({ desk: { ...desk!, projects: [{ ...garden, id: 'taxes', name: 'Taxes' }, ...desk!.projects] } })));
        const home = getState().desk!.projects.find(p => p.name === 'My tasks')!.id;
        expect(screen.getByRole('combobox', { name: 'Project' })).toHaveValue(home);
        quick('Second');
        await waitFor(() => expect(getState().desk?.tasks).toHaveLength(2));
        expect(getState().desk!.tasks!.map(item => item.project_id)).toEqual([home, home]);
    });

    it('never moves a private task to a public list on retry', async () => {
        useChatStore.setState({ sessions: [privateChat] });
        setState({ desk: { ...fixture([]), projects: [garden, secret] }, request: { project: 'secret' } });
        show();
        api.mockRejectedValueOnce(down());
        quick('Call lawyer');
        await screen.findByRole('button', { name: 'Try again' });
        act(() => setState(({ desk }) => ({ desk: { ...desk!, projects: [garden, { ...secret, archived: true }] } })));
        await act(async () => { await addTask(useQuickLine.getState().unsaved[0].task!, 'My tasks',
            workSources([privateChat], [], [], getState().desk!.projects), useQuickLine.getState().unsaved[0]); });
        expect(getState().desk?.tasks).toEqual([]);
        expect(getState().desk?.projects.map(p => p.name)).toEqual(['Garden', 'Divorce']);
    });

    it('never moves a private task to a public list when another window deletes its project', async () => {
        useChatStore.setState({ sessions: [privateChat] });
        setState({ desk: { ...fixture([]), projects: [garden, secret] }, request: { project: 'secret' } });
        show();
        deletedElsewhere();
        quick('Call lawyer');
        await waitFor(() => expect(alerts()).toContain('A task wasn’t saved because its project was deleted.'));
        expect(getState().desk?.projects).toEqual([garden]);
        expect(getState().desk?.tasks).toEqual([]);
        expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument();
        expect(document.body).not.toHaveTextContent('Call lawyer');
    });

    it('does not name a private task when its tick fails because the project was deleted', async () => {
        useChatStore.setState({ sessions: [privateChat] });
        setState({ desk: { ...fixture([named('x', 'Call lawyer', { project_id: 'secret' })]), projects: [garden, secret] }, request: { project: 'secret' } });
        show();
        deletedElsewhere();
        fireEvent.click(screen.getByRole('checkbox', { name: /Call lawyer/ }));
        await waitFor(() => expect(alerts()).toContain('A task wasn’t saved because its project was deleted.'));
        expect(document.body).not.toHaveTextContent('Call lawyer');
    });

    it('does not name a private task when its project is deleted after a failed tick', async () => {
        useChatStore.setState({ sessions: [privateChat] });
        setState({ desk: { ...fixture([named('x', 'Call lawyer', { project_id: 'secret' })]), projects: [garden, secret] }, request: { project: 'secret' } });
        show();
        api.mockRejectedValueOnce(down());
        fireEvent.click(screen.getByRole('checkbox', { name: /Call lawyer/ }));
        await screen.findByText('“Call lawyer” wasn’t updated. Try it again.');
        act(() => setState({ desk: { ...fixture([]), revision: 9, projects: [garden] } }));
        expect(document.body).not.toHaveTextContent('Call lawyer');
    });

    it('says a task was deleted instead of asking to try again', async () => {
        setState({ desk: fixture([named('x', 'Book hall')]) });
        show();
        api.mockImplementationOnce(async () => { throw conflict(); }).mockImplementationOnce(async () => ({ ...fixture([]), revision: 9 }));
        fireEvent.click(screen.getByRole('checkbox', { name: /Book hall/ }));
        await screen.findByText('“Book hall” wasn’t updated. It was deleted in another window.');
    });

    const homes = () => getState().desk!.projects.filter(p => p.id.startsWith('my-tasks')).map(p => p.id);
    const mine = (more: Partial<WorkProject> = {}): WorkProject => ({ ...project, id: 'my-tasks', name: 'My tasks', links: [], ...more });
    const filed = (title: string) => getState().desk!.tasks!.find(item => item.title === title)?.project_id;

    it('makes one My tasks when tasks come faster than the chat list', async () => {
        setState({ sessionsReady: false, desk: { ...fixture([]), projects: [garden] } });
        show();
        quick('One');
        quick('Two');
        await waitFor(() => expect(getState().desk?.tasks).toHaveLength(2));
        expect(homes()).toEqual(['my-tasks']);
        expect(screen.getByRole('checkbox', { name: 'Complete “Two”' })).toBeVisible();
    });

    it('uses the My tasks another window has just made', async () => {
        setState({ sessionsReady: false, desk: { ...fixture([]), projects: [garden] } });
        show();
        api.mockImplementationOnce(async () => { throw conflict(); })
            .mockImplementationOnce(async () => ({ ...fixture([named('x', 'Theirs', { project_id: 'my-tasks' })]), revision: 9, projects: [mine(), garden] }));
        quick('Ours');
        await waitFor(() => expect(filed('Ours')).toBe('my-tasks'));
        expect(homes()).toEqual(['my-tasks']);
    });

    it.each(['checking', 'failed'] as const)('makes no second My tasks when the file check is %s', library => {
        useChatStore.setState({ documents: [receipt] });
        setState({ library, desk: { ...fixture([]), projects: [garden, mine({ links: taxFile.links })] } });
        show();
        quick('Buy milk');
        expect(api).not.toHaveBeenCalled();
        expect(screen.getByRole('textbox', { name: 'Add a task' })).toHaveValue('Buy milk');
    });

    it('keeps using My tasks under a new name, and brings it back from the archive', async () => {
        setState({ desk: { ...fixture([]), projects: [garden, mine({ name: 'Personal', archived: true })] } });
        show();
        expect(screen.getByRole('combobox', { name: 'Project' })).toHaveDisplayValue('Personal');
        quick('Buy milk');
        await waitFor(() => expect(filed('Buy milk')).toBe('my-tasks'));
        expect(getState().desk?.projects.map(p => [p.name, p.archived])).toEqual([['Garden', false], ['Personal', false]]);
    });

    it('leaves a My tasks that turned private alone', async () => {
        useChatStore.setState({ sessions: [privateChat] });
        setState({ desk: { ...fixture([]), projects: [garden, mine({ links: secret.links })] } });
        show();
        quick('Buy milk');
        await waitFor(() => expect(filed('Buy milk')).toBe('my-tasks-2'));
        quick('Buy eggs');
        await waitFor(() => expect(filed('Buy eggs')).toBe('my-tasks-2'));
    });

    it('never offers a private task to a new My tasks with the old id', async () => {
        useChatStore.setState({ sessions: [privateChat] });
        setState({ desk: { ...fixture([]), projects: [garden, mine({ links: secret.links })] }, request: { project: 'my-tasks' } });
        show();
        api.mockImplementationOnce(async () => { throw conflict(); })
            .mockImplementationOnce(async () => ({ ...fixture([]), revision: 9, projects: [garden] }));
        quick('Call lawyer');
        await waitFor(() => expect(alerts()).toContain('A task wasn’t saved because its project was deleted.'));
        cleanup();
        setState({ request: { tab: 'tasks' } });
        show();
        quick('Buy milk');
        await waitFor(() => expect(filed('Buy milk')).toBe('my-tasks-2'));
        expect(document.body).not.toHaveTextContent('Call lawyer');
        expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    });

    it('keeps My tasks chosen in the full form when the list is made meanwhile', async () => {
        const next = slowSaves();
        setState({ desk: { ...fixture([]), projects: [garden] } });
        show();
        quick('One');
        fireEvent.change(screen.getByRole('textbox', { name: 'Add a task' }), { target: { value: 'Two' } });
        click('Add with details');
        await next();
        await waitFor(() => expect(homes()).toEqual(['my-tasks']));
        expect(screen.getByRole('combobox', { name: 'Project' })).toHaveDisplayValue('My tasks');
        click('Save');
        await next();
        await waitFor(() => expect(filed('Two')).toBe('my-tasks'));
    });

    it('asks for a new choice when the picked project turns private or is deleted', () => {
        setState({ desk: { ...fixture([]), projects: [garden, secret] } });
        show();
        fireEvent.change(screen.getByRole('combobox', { name: 'Project' }), { target: { value: 'secret' } });
        fireEvent.change(screen.getByRole('textbox', { name: 'Add a task' }), { target: { value: 'Call lawyer' } });
        act(() => useChatStore.setState({ sessions: [privateChat] }));
        expect(screen.getByRole('combobox', { name: 'Project' })).toHaveDisplayValue('Choose a project');
        quick('Call lawyer');
        expect(api).not.toHaveBeenCalled();
        expect(screen.getByRole('textbox', { name: 'Add a task' })).toHaveValue('Call lawyer');
        expect(document.body).not.toHaveTextContent('Divorce');
    });

    it.each(['archived', 'private', 'deleted'])('still lets you add a task after the project you last picked is %s', async how => {
        setState({ desk: { ...fixture([]), projects: how === 'private' ? [secret] : [garden] } });
        show();
        fireEvent.change(screen.getByRole('combobox', { name: 'Project' }), { target: { value: how === 'private' ? 'secret' : 'garden' } });
        fireEvent.change(screen.getByRole('textbox', { name: 'Add a task' }), { target: { value: 'Buy milk' } });
        act(() => {
            if (how === 'private') useChatStore.setState({ sessions: [privateChat] });
            else setState({ desk: { ...fixture([]), projects: how === 'archived' ? [{ ...garden, archived: true }] : [] } });
        });
        const picker = screen.getByRole('combobox', { name: 'Project' });
        expect(picker).toHaveDisplayValue('Choose a project');
        fireEvent.change(picker, { target: { value: 'my-tasks' } });
        quick('Buy milk');
        await waitFor(() => expect(filed('Buy milk')).toBe('my-tasks'));
    });

    it('keeps a task out of a private My tasks that another window made during the save', async () => {
        useChatStore.setState({ sessions: [privateChat] });
        setState({ desk: { ...fixture([]), projects: [garden] } });
        show();
        api.mockImplementationOnce(async () => { throw conflict(); })
            .mockImplementationOnce(async () => ({ ...fixture([]), revision: 9, projects: [mine({ links: secret.links }), garden] }));
        quick('Buy milk');
        await waitFor(() => expect(filed('Buy milk')).toBe('my-tasks-2'));
        expect(screen.getByRole('checkbox', { name: 'Complete “Buy milk”' })).toBeVisible();
    });

    it('stays with a numbered or same-named list instead of making or restoring another', async () => {
        setState({ desk: { ...fixture([]), projects: [garden, mine({ id: 'my-tasks-2', name: 'Personal' })] } });
        show();
        quick('One');
        await waitFor(() => expect(filed('One')).toBe('my-tasks-2'));
        act(() => setState({ desk: { ...fixture([]), projects: [garden, mine({ archived: true }), mine({ id: 'own' })] } }));
        quick('Two');
        await waitFor(() => expect(filed('Two')).toBe('own'));
        expect(getState().desk!.projects.find(p => p.id === 'my-tasks')?.archived).toBe(true);
    });

    it('puts a restored My tasks back in the archive on Undo', async () => {
        setState({ desk: { ...fixture([named('old', 'Old one', { project_id: 'my-tasks' })]), projects: [garden, mine({ archived: true })] } });
        show();
        quick('Buy milk');
        await waitFor(() => expect(filed('Buy milk')).toBe('my-tasks'));
        fireEvent.click(await screen.findByRole('button', { name: 'Undo' }));
        await waitFor(() => expect(getState().desk!.projects.find(p => p.id === 'my-tasks')?.archived).toBe(true));
        expect(getState().desk!.tasks!.map(item => item.title)).toEqual(['Old one']);
    });

    it.each(['in a private list', 'nowhere'])('files a retried task safely when its first list is now %s', async how => {
        useChatStore.setState({ sessions: [privateChat] });
        setState({ desk: { ...fixture([]), projects: [garden] } });
        show();
        api.mockRejectedValueOnce(new Error('offline'));
        quick('Buy milk');
        expect(await screen.findByRole('alert')).toHaveTextContent('“Buy milk” wasn’t added.');
        act(() => setState({ desk: { ...fixture([]), revision: 9, projects: [mine({ links: secret.links }), garden] } }));
        if (how === 'nowhere') act(() => setState({ desk: { ...fixture([]), revision: 10, projects: [garden] } }));
        expect(screen.getByRole('alert')).toHaveTextContent('“Buy milk” wasn’t added.');
        click('Try again');
        await waitFor(() => expect(filed('Buy milk')).toBe(how === 'nowhere' ? 'my-tasks' : 'my-tasks-2'));
        expect(screen.getByRole('checkbox', { name: 'Complete “Buy milk”' })).toBeVisible();
    });

    it.each([true, false])('keeps a list another window has changed since on Undo (restored: %s)', async restored => {
        setState({ desk: { ...fixture([]), projects: restored ? [garden, mine({ archived: true })] : [garden] } });
        show();
        quick('Buy milk');
        const undo = await screen.findByRole('button', { name: 'Undo' });
        act(() => setState(s => ({ desk: { ...s.desk!, projects: s.desk!.projects.map(p => p.id === 'my-tasks' ? { ...p, name: 'House' } : p) } })));
        fireEvent.click(undo);
        await waitFor(() => expect(getState().desk!.tasks).toEqual([]));
        expect(getState().desk!.projects.find(p => p.id === 'my-tasks')).toMatchObject({ name: 'House', archived: false });
    });

    it('leaves an empty list from another window in place on Undo', async () => {
        setState({ desk: { ...fixture([]), projects: [garden] } });
        show();
        api.mockImplementationOnce(async () => { throw conflict(); })
            .mockImplementationOnce(async () => ({ ...fixture([]), revision: 9, projects: [mine({ name: 'Personal' }), garden] }));
        quick('Buy milk');
        await waitFor(() => expect(filed('Buy milk')).toBe('my-tasks'));
        fireEvent.click(await screen.findByRole('button', { name: 'Undo' }));
        await waitFor(() => expect(getState().desk!.tasks).toEqual([]));
        expect(getState().desk!.projects.map(p => p.name)).toContain('Personal');
    });

    it('keeps an explanation open after a click or tap, and Escape under the mouse closes only it', () => {
        setState({ request: { tab: 'watching' } });
        show();
        const help = screen.getAllByRole('button', { name: 'How this works' })[0];
        fireEvent.focus(help);
        fireEvent.click(help);
        expect(screen.getByRole('tooltip')).toBeVisible();
        fireEvent.click(help);
        expect(screen.queryByRole('tooltip')).toBeNull();
        fireEvent.mouseEnter(help);
        fireEvent.keyDown(screen.getByRole('searchbox'), { key: 'Escape' });
        expect(screen.queryByRole('tooltip')).toBeNull();
        expect(getState().request).not.toBeNull();
    });

    const taxFile = { ...project, id: 'tax', name: 'Tax', links: [{ kind: 'document' as const, id: 'receipt', message_id: null }] };
    const receipt = { id: 'receipt', filename: 'receipt.pdf', filepath: 'C:/receipt.pdf' } as unknown as Document;

    it('leaves the project open in the full form while it cannot tell which one is right', () => {
        useChatStore.setState({ documents: [receipt] });
        setState({ library: 'checking', desk: { ...fixture([named('n', 'New', { project_id: 'tax', created_at: 9 }), named('o', 'Old', { project_id: 'garden' })]),
            projects: [taxFile, garden, project] } });
        useQuickLine.setState({ lines: { '': { title: '', day: 'someday', picked: 'tax' } } });
        show();
        fireEvent.change(screen.getByRole('textbox', { name: 'Add a task' }), { target: { value: 'Ask refund' } });
        click('Add with details');
        expect(screen.getByLabelText('Task')).toHaveValue('Ask refund');
        expect(screen.getByRole('combobox', { name: 'Project' })).toHaveValue('');
        expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    });

    it('keeps rows and the keyboard in place while library files are checked again', () => {
        useChatStore.setState({ documents: [receipt] });
        setState({ desk: { ...fixture([named('n', 'Scan receipts', { project_id: 'tax' })]), projects: [taxFile] } });
        show();
        const box = screen.getByRole('checkbox', { name: /Scan receipts/ });
        box.focus();
        act(() => setState({ library: 'checking' }));
        expect(box).toHaveFocus();
        act(() => setState({ library: 'ready' }));
        expect(box).toHaveFocus();
    });

    it('says it is checking, not that there are no tasks, during the first library check', () => {
        useChatStore.setState({ documents: [receipt] });
        setState({ library: 'checking', desk: { ...fixture([named('n', 'Scan receipts', { project_id: 'tax' })]), projects: [taxFile] } });
        show();
        expect(document.body).not.toHaveTextContent('Scan receipts');
        expect(document.body).not.toHaveTextContent('Write down the first thing');
        expect(screen.getByText(/Your tasks will be here in a moment/)).toBeVisible();
    });

    it('shows a slow add on every page until it is saved, but never names a private one', async () => {
        useChatStore.setState({ sessions: [privateChat] });
        setState({ desk: { ...fixture([]), projects: [garden, secret] } });
        show();
        let finish!: () => void;
        const held = new Promise<void>(resolve => { finish = resolve; });
        api.mockImplementationOnce(async (_m, _u, body) => { await held; return { ...(body as WorkDesk), revision: 2 }; });
        quick('Water the roses');
        quick('Prune the vine');
        void addTask(named('x', 'Call lawyer', { project_id: 'secret' }), 'My tasks', workSources([privateChat], [], [], [garden, secret]));
        expect(await screen.findByText('Saving: Water the roses · Prune the vine')).toBeVisible();
        click('Projects');
        expect(screen.getByText('Saving: Water the roses · Prune the vine')).toBeVisible();
        expect(document.body).not.toHaveTextContent('Call lawyer');
        await act(async () => { finish(); await held; });
        await waitFor(() => expect(screen.queryByText(/^Saving/)).not.toBeInTheDocument());
    });

    const failTick = async () => {
        setState({ desk: fixture([named('x', 'Book hall')]) });
        show();
        api.mockRejectedValueOnce(down());
        fireEvent.click(screen.getByRole('checkbox', { name: /Book hall/ }));
        await screen.findByText('“Book hall” wasn’t updated. Try it again.');
        fireEvent.click(document.querySelector('[data-work-action="edit-task"]')!);
    };

    it('drops a failed tick once the task is saved another way', async () => {
        await failTick();
        change('Status', 'done');
        click('Save');
        await screen.findByText('All caught up');
        expect(alerts()).toBe('');
    });

    it('finishes a task from its own page, but not over unsaved edits', async () => {
        await failTick();
        change('Task', 'Half a thought');
        expect(screen.queryByRole('button', { name: 'Mark complete' })).toBeNull();
        change('Task', 'Book hall');
        click('Mark complete');
        await screen.findByText('All caught up');
        expect(getState().desk?.tasks?.[0]).toMatchObject({ title: 'Book hall', status: 'done' });
        expect(getState().desk?.tasks?.[0].completed_at).toBeGreaterThan(0);
        expect(alerts()).toBe('');
    });

    it('marks a task complete from its page after another window saved, and offers Undo', async () => {
        setState({ desk: fixture([{ ...named('x', 'Book hall'), status: 'waiting' }, named('y', 'Other')]) });
        show();
        fireEvent.click(document.querySelector('[data-task="x"]')!.parentElement!.querySelector('[data-work-action="edit-task"]')!);
        const latest = getState().desk!;
        api.mockImplementationOnce(async () => { throw conflict(); }).mockImplementationOnce(async () => ({ ...latest, revision: 9 }));
        click('Mark complete');
        fireEvent.click(await screen.findByRole('button', { name: 'Undo' }), { detail: 1 });
        await waitFor(() => expect(getState().desk?.tasks?.find(item => item.id === 'x')?.status).toBe('waiting'));
        expect(alerts()).toBe('');
    });

    it('waits for Mark complete to be saved before leaving, so Undo is never lost', async () => {
        setState({ desk: fixture([named('x', 'Book hall')]) });
        show();
        fireEvent.click(document.querySelector('[data-work-action="edit-task"]')!);
        let answer = () => {};
        const real = api.getMockImplementation()!;
        api.mockImplementationOnce(async (...args: Parameters<typeof real>) => { await new Promise<void>(go => { answer = go; }); return real(...args); });
        click('Mark complete');
        await act(async () => {});
        fireEvent.click(screen.getByRole('button', { name: /^Back/ }));
        expect(screen.getByRole('button', { name: 'Mark complete' })).toBeInTheDocument();
        await act(async () => { answer(); });
        await screen.findByRole('button', { name: 'Undo' });
    });

    it('drops the message about a tick once a reload shows it was saved after all', async () => {
        await failTick();
        await screen.findByText('“Book hall” wasn’t updated. Try it again.');
        const { desk } = getState();
        await act(async () => setState({ desk: { ...desk!, tasks: desk!.tasks!.map(item => ({ ...item, status: 'done' as const, completed_at: 5 })) } }));
        expect(alerts()).not.toContain('wasn’t updated');
    });

    it('gives one message when the task was changed in another window', async () => {
        await failTick();
        useQuickLine.setState({ unsaved: [] });
        const latest = getState().desk!;
        const theirs = { ...latest, revision: 9, tasks: latest.tasks!.map(item => ({ ...item, title: 'Book big hall', updated: item.updated + 50 })) };
        api.mockImplementationOnce(async () => { throw conflict(); }).mockImplementationOnce(async () => theirs);
        click('Mark complete');
        await screen.findByText(/This task changed elsewhere/);
        expect(alerts()).not.toContain('wasn’t updated');
    });

    it('says when Mark complete was not saved, and stays on the page', async () => {
        await failTick();
        api.mockRejectedValueOnce(down());
        click('Mark complete');
        await screen.findByText('“Book hall” wasn’t updated. Try it again.');
        expect(screen.getByRole('button', { name: 'Mark complete' })).toBeEnabled();
    });

    it('ignores the second press of a double-click that has landed on Save', async () => {
        await failTick();
        const save = screen.getByRole('button', { name: 'Save' });
        // fireEvent answers false when the browser's own action, here sending the form, was stopped.
        expect(fireEvent.click(save, { detail: 2 })).toBe(false);
        expect(fireEvent.click(save, { detail: 1 })).toBe(true);
    });

    it('ignores the second press of a double-click that has landed on the list', async () => {
        await failTick();
        click('Mark complete');
        await screen.findByText('All caught up');
        const undo = await screen.findByRole('button', { name: 'Undo' });
        fireEvent.click(undo, { detail: 2 });
        const add = screen.getAllByRole('button', { name: /^Completed/ })[0];
        fireEvent.click(add, { detail: 2 });
        expect(add.getAttribute('aria-pressed')).toBe('false');
    });

    it('drops a failed tick once its task is deleted here', async () => {
        await failTick();
        click('Delete task');
        click('Delete task');
        await waitFor(() => expect(getState().desk?.tasks).toEqual([]));
        expect(alerts()).toBe('');
    });

    it('says nothing when a task to take back is already gone', async () => {
        setState({ desk: fixture([]) });
        show();
        quick('Oops');
        const undo = await screen.findByRole('button', { name: 'Undo' });
        api.mockImplementationOnce(async () => { throw conflict(); }).mockImplementationOnce(async () => ({ ...fixture([]), revision: 9 }));
        fireEvent.click(undo);
        await waitFor(() => expect(getState().desk?.revision).toBe(9));
        await act(async () => {});
        expect(alerts()).toBe('');
    });

    it('shows a new task even when the last library check failed', async () => {
        useChatStore.setState({ documents: [receipt] });
        setState({ desk: { ...fixture([named('n', 'Scan receipts', { project_id: 'tax' })]), projects: [taxFile] } });
        show();
        act(() => setState({ library: 'failed' }));
        expect(screen.getByRole('checkbox', { name: /Scan receipts/ })).toBeVisible();
        quick('Ask refund');
        expect(await screen.findByRole('checkbox', { name: /Ask refund/ })).toBeVisible();
    });
});

describe('following something', () => {
    const chat = (count: number) => ({ id: 'c', title: 'Venue quotes', kind: 'chat', private: false, document_ids: [],
        updated_at: new Date().toISOString(), message_count: count, unread: true } as unknown as Session);
    const follow = (fields = {}) => ({ kind: 'chat' as const, id: 'c', note: '', seen: '2/', due: null, paused: false, shelved: false, ...fields });
    const showFollow = (fields = {}, sessions = [chat(2)]) => {
        useChatStore.setState({ sessions, sessionsRead: true } as never);
        setState({ desk: { ...fixture([]), watches: [follow(fields)] }, request: { watch: { kind: 'chat', id: 'c' } } });
        show();
    };

    it('keeps waiting for an answer that lands while the note is being written', async () => {
        showFollow();
        change('Note to myself', 'Ask about parking');
        act(() => useChatStore.setState({ sessions: [chat(4)] }));
        click('Save');
        await waitFor(() => expect(getState().desk?.watches[0]).toMatchObject({ note: 'Ask about parking', seen: '2/' }));
    });

    it('saves a new note on a reminder whose day has come', async () => {
        const due = new Date(new Date().setHours(0, 0, 0, 0)).valueOf();
        showFollow({ due, note: 'Old' });
        click('Edit');
        change('Note to myself', 'New');
        click('Save');
        await waitFor(() => expect(getState().desk?.watches[0]).toMatchObject({ note: 'New', due }));
    });

    it('says why a past day cannot be saved', () => {
        showFollow({ due: Date.now() + 3 * 86400000 });
        change('Bring back on', '2020-01-01');
        expect(screen.getByRole('alert')).toHaveTextContent('Choose a date after today.');
        expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    });

    it('shows the note of a reminder whose chat was deleted', () => {
        showFollow({ due: Date.now() - 1000, note: 'Return the form' }, []);
        expect(screen.getByText('Return the form')).toBeVisible();
        expect(screen.getByRole('button', { name: 'Done' })).toBeEnabled();
        expect(screen.queryByRole('button', { name: 'Edit' })).toBeNull();
    });
});

describe('leaving and deleting', () => {
    it('opens a chat from outside, and asks first when something is being edited', () => {
        setState({ request: null });
        const go = vi.fn();
        leaveWork(go);
        expect(go).toHaveBeenCalledTimes(1);
        setState({ desk: fixture([]), request: { project: project.id } });
        show();
        click('Add with details');
        change('Task', 'Half written');
        act(() => leaveWork(go));
        expect(go).toHaveBeenCalledTimes(1);
        expect(getState().request).not.toBeNull();
        click('Discard');
        expect(go).toHaveBeenCalledTimes(2);
        expect(getState().request).toBeNull();
    });

    it('keeps the keyboard on the delete question and puts it back after Cancel', async () => {
        useQuickLine.setState({ known: [project.id] });
        show();
        click(/^Review the brief/);
        const remove = await screen.findByRole('button', { name: 'Delete task' });
        fireEvent.click(remove);
        const cancels = screen.getAllByRole('button', { name: 'Cancel' });
        const cancel = cancels[cancels.length - 1];
        expect(cancel).toHaveFocus();
        fireEvent.click(cancel);
        expect(screen.getByRole('button', { name: 'Delete task' })).toHaveFocus();
    });

    it('offers a deadline for the very first task', () => {
        setState({ desk: { ...fixture([]), projects: [] } });
        show();
        click('Add with details');
        expect(screen.getByLabelText('Due date')).toBeVisible();
    });
});
