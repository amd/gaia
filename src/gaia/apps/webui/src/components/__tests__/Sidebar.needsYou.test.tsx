// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The chat list as a queue (#5221). */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Sidebar } from '../Sidebar';
import { useChatStore } from '../../stores/chatStore';
import { useModelStore } from '../../stores/modelStore';
import { useNotificationStore } from '../../stores/notificationStore';
import { stripIsolates } from '../../i18n/registry';
import * as api from '../../services/api';
import { refreshActiveRuns } from '../../services/activeRuns';
import * as messageQueue from '../../utils/messageQueue';
import type { GaiaNotification } from '../../types/agent';
import type { Session } from '../../types';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);

function chat(id: string, title: string, extra: Partial<Session> = {}): Session {
    const at = new Date(2026, 8, 29, 9).toISOString();
    return {
        id, title, created_at: at, updated_at: at, model: '', system_prompt: null,
        message_count: 2, document_ids: [], inference_remote: false, kind: 'chat', ...extra,
    };
}

function prompt(sessionId: string): GaiaNotification {
    return {
        id: `p-${sessionId}`, type: 'permission_request', agentId: 'gaia', agentName: 'GAIA',
        title: 'Run a command?', message: '', timestamp: Date.now(), read: false, dismissed: false,
        priority: 'high', sessionId, tool: 'run_shell_command',
    };
}

const list = () => screen.getByRole('navigation', { name: 'Recent chats' });
const groupOf = (title: string) => within(list()).getByText(title).closest('section')!;
const headings = () => within(list()).getAllByRole('heading').map((h) => h.textContent);

beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 8, 29, 12));
    localStorage.clear();
    mockedApi.markSessionRead.mockImplementation(async (id) => ({ ...chat(id, id), unread: false }));
    mockedApi.pinSession.mockImplementation(async (id, pinned) => ({ ...chat(id, id), pinned }));
    useModelStore.setState({ active: null });
    useNotificationStore.setState({ notifications: [] });
    useChatStore.setState({
        sessions: [chat('a', 'Fix the build'), chat('b', 'Plan the trip')],
        currentSessionId: null, runningSessionIds: [], queuedSessionIds: [], awaitingBySession: {}, activityBySession: {}, agentSteps: [],
        pendingDeleteIds: [], sidebarOpen: true, sidebarCollapsed: false, settingsSection: null,
    });
});

afterEach(() => vi.useRealTimers());

describe('Needs you', () => {
    it('moves a chat paused on a permission prompt to the top as soon as the prompt arrives', () => {
        useChatStore.setState({ runningSessionIds: ['b'] });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(headings()).toEqual(['Today']);

        act(() => useNotificationStore.getState().addNotification(prompt('b')));

        expect(headings()).toEqual(['Needs you', 'Today']);
        const needsYou = groupOf('Needs you');
        expect(within(needsYou).getByRole('button', { name: 'Plan the trip, Needs your OK' })).toBeInTheDocument();
        expect(within(groupOf('Today')).queryByText('Plan the trip')).not.toBeInTheDocument();
    });

    it('lets a background chat go once GAIA no longer waits, and shows how its turn ended', async () => {
        useChatStore.setState({ runningSessionIds: ['b'], awaitingBySession: { b: 'permission' } });
        useNotificationStore.setState({ notifications: [{ ...prompt('b'), timestamp: Date.now() - 1 }] });
        mockedApi.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {} });
        mockedApi.getSession.mockResolvedValue(chat('b', 'Plan the trip', { last_run_status: 'failed' }));
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(headings()).toEqual(['Needs you', 'Today']);

        await act(() => refreshActiveRuns());

        expect(headings()).toEqual(['Today']);
        expect(within(list()).getByRole('button', { name: 'Plan the trip, Failed' })).toBeInTheDocument();
    });

    it('also lists background chats the backend reports as waiting on a question', () => {
        useChatStore.setState({ runningSessionIds: ['a'], awaitingBySession: { a: 'question' } });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(within(groupOf('Needs you')).getByRole('button', { name: 'Fix the build, Has a question' })).toBeInTheDocument();
    });

    it('leaves Needs you once the prompt is answered', () => {
        useChatStore.setState({ runningSessionIds: ['b'] });
        useNotificationStore.setState({ notifications: [prompt('b')] });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(headings()[0]).toBe('Needs you');
        act(() => useNotificationStore.setState({
            notifications: [{ ...prompt('b'), response: 'allow' }],
        }));
        expect(headings()).toEqual(['Today']);
        expect(screen.getByRole('button', { name: 'Plan the trip, Working' })).toBeInTheDocument();
    });
});

describe('row status', () => {
    const row = (title: string) => within(list()).getByText(title).closest('.sb-row') as HTMLElement;
    const line = (title: string) => row(title).querySelector('.sb-row-status')?.textContent ?? null;
    const eyes = (title: string) => row(title).querySelector('.sb-row-lead .status-eyes')?.getAttribute('data-eyes') ?? null;
    const ring = (title: string) => row(title).querySelector('.sb-row-lead .status-ring')?.className ?? null;

    it('gives each state its own mark, and words only where there is news', () => {
        const at = new Date(2026, 8, 29, 11, 3).toISOString();
        useChatStore.setState({
            sessions: [
                chat('run', 'Running one'), chat('ask', 'Asking one', { updated_at: at }),
                chat('new', 'Fresh reply', { last_run_status: 'done', unread: true, updated_at: at }),
                chat('bad', 'Broken one', { last_run_status: 'failed', unread: true, updated_at: at }),
                chat('badread', 'Broken and read', { last_run_status: 'failed' }),
                chat('halt', 'Stopped one', { last_run_status: 'stopped', unread: true, updated_at: at }),
                chat('old', 'Old reply', { last_run_status: 'done' }),
            ],
            runningSessionIds: ['run', 'ask'], awaitingBySession: { ask: 'question' },
        });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect([ring('Running one'), eyes('Running one'), line('Running one')]).toEqual([null, 'tool', 'Working']);
        expect(ring('Asking one')).toBe('status-ring is-needs');
        expect(line('Asking one')).toMatch(/^Has a question·57 min/);
        // Finished before this window opened: no smile, only the check.
        expect([ring('Fresh reply'), eyes('Fresh reply')]).toEqual(['status-ring is-ready', null]);
        expect(line('Fresh reply')).toMatch(/^Ready·57 min/);
        expect(line('Broken one')).toMatch(/^Failed·57 min/);
        expect([ring('Broken and read'), line('Broken and read')]).toEqual(['status-ring is-failed', null]);
        // A turn the user stopped is not a finished answer.
        expect(ring('Stopped one')).toBe('status-ring is-stopped');
        expect(line('Stopped one')).toMatch(/^Stopped/);
        // Finished and read: one plain line, its slot back to the chat's icon.
        expect([ring('Old reply'), line('Old reply')]).toEqual([null, null]);
        expect(row('Old reply').querySelector('.sb-row-lead > .chat-icon')).toBeInTheDocument();
        expect(row('Old reply').querySelector('.sb-row-time')).toBeNull();
    });

    it('says which step the open chat is on, and only "Working" for a chat whose step is unknown', () => {
        useChatStore.setState({
            runningSessionIds: ['a', 'b'], currentSessionId: 'a',
            agentSteps: [{ id: 1, type: 'tool', label: 'Reading notes.md', narration: 'Reading notes.md', tool: 'read_file', active: true, timestamp: 1 }],
        });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(row('Fix the build').querySelector('.sb-row-status')).toHaveTextContent(/^Reading·notes.md$/);
        expect(eyes('Fix the build')).toBe('read');
        expect(line('Plan the trip')).toBe('Working');
        act(() => useChatStore.setState({ agentSteps: [] }));
        expect(line('Fix the build')).toBe('Working');
    });

    it('says what every working chat is on, and for how long', () => {
        const startedAt = Date.now() - 20_000;
        useChatStore.setState({
            sessions: ['one', 'two', 'three', 'four'].map((id) => chat(id, `Chat ${id}`)),
            runningSessionIds: ['one', 'two', 'three', 'four'], queuedSessionIds: ['four'],
            activityBySession: {
                one: { startedAt, step: { kind: 'tool', tool: 'read_file', narration: 'Reading file: Halden.pdf' } },
                two: { startedAt: startedAt - 60_000, step: { kind: 'tool', tool: 'write_file', narration: 'Writing file: chart.svg' } },
                three: { startedAt, step: { kind: 'thinking' } },
                four: { startedAt },
            },
        });
        render(<Sidebar onNewChat={vi.fn()} />);
        const says = (id: string) => [eyes(`Chat ${id}`), stripIsolates(line(`Chat ${id}`)!)];
        expect(says('one')).toEqual(['read', 'Reading·Halden.pdf·20 sec']);
        expect(says('two')).toEqual(['tool', 'Writing file·chart.svg·1 min']);
        expect(says('three')).toEqual(['think', 'Thinking·20 sec']);
        expect(says('four')).toEqual(['sleepy', 'Waiting·Next in line']);
        // A screen reader hears the status, not every step.
        expect(screen.getByRole('button', { name: 'Chat one, Working' })).toBeInTheDocument();
    });

    it('says what a paused chat asks', () => {
        useChatStore.setState({
            runningSessionIds: ['a'], awaitingBySession: { a: 'question' },
            activityBySession: { a: { startedAt: Date.now(), ask: { question: 'Delete 14 copies?' } } },
        });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(ring('Fix the build')).toBe('status-ring is-needs');
        expect(line('Fix the build')).toMatch(/^Has a question·Delete 14 copies\?/);
    });

    it('keeps the step and the question off a chat GAIA left without a title', () => {
        useChatStore.setState({
            sessions: [chat('a', 'New Chat'), chat('b', 'New Chat')],
            runningSessionIds: ['a', 'b'], awaitingBySession: { b: 'question' },
            activityBySession: {
                a: { startedAt: Date.now() - 5_000, step: { kind: 'tool', tool: 'read_file', narration: 'Reading file: diagnosis.pdf' } },
                b: { startedAt: Date.now(), ask: { question: 'Send the diagnosis?' } },
            },
        });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(list().querySelectorAll('.status-word')).toHaveLength(2);
        expect(list().innerHTML).not.toContain('diagnosis');
    });

    it('smiles once when a job it watched ends well, then leaves the check until it is read', () => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date(2026, 8, 29, 12));
        useChatStore.setState({ runningSessionIds: ['a'] });
        render(<Sidebar onNewChat={vi.fn()} />);
        act(() => useChatStore.setState({
            runningSessionIds: [], sessions: [chat('a', 'Fix the build', { last_run_status: 'done', unread: true })],
        }));
        expect([eyes('Fix the build'), line('Fix the build')]).toEqual(['happy', expect.stringMatching(/^Ready/)]);
        act(() => { vi.advanceTimersByTime(3_000); });
        expect([eyes('Fix the build'), ring('Fix the build')]).toEqual([null, 'status-ring is-ready']);
        act(() => useChatStore.setState({ sessions: [chat('a', 'Fix the build', { last_run_status: 'done' })] }));
        expect(row('Fix the build').querySelector('.sb-row-lead > .chat-icon')).toBeInTheDocument();
    });

    it('does not smile at a job that failed', () => {
        useChatStore.setState({ runningSessionIds: ['a'] });
        render(<Sidebar onNewChat={vi.fn()} />);
        act(() => useChatStore.setState({
            runningSessionIds: [], sessions: [chat('a', 'Fix the build', { last_run_status: 'failed', unread: true })],
        }));
        expect([eyes('Fix the build'), ring('Fix the build')]).toEqual([null, 'status-ring is-failed']);
    });

    it('collapsed, says how many chats are at work or need you, and opens the list', () => {
        useChatStore.setState({ sidebarCollapsed: true });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(document.querySelector('.sb-runs')).toBeNull();
        act(() => useChatStore.setState({ runningSessionIds: ['a', 'b'] }));
        expect(document.querySelector('.sb-runs .status-eyes')).toHaveAttribute('data-eyes', 'tool');
        expect(screen.getByRole('button', { name: '2 chats working' })).toHaveTextContent('2');
        act(() => useChatStore.setState({ awaitingBySession: { b: 'permission' } }));
        const button = screen.getByRole('button', { name: '1 chat needs you, 1 chat working' });
        expect(button.querySelector('.status-ring')).toHaveClass('is-needs');
        fireEvent.click(button);
        expect(list()).toBeInTheDocument();
    });

    it('tells chats with the same title apart by when they were used', () => {
        useChatStore.setState({ sessions: [
            chat('a', 'Weekly report', { updated_at: new Date(2026, 8, 29, 9, 5).toISOString() }),
            chat('b', 'Weekly report', { updated_at: new Date(2026, 8, 29, 11, 40).toISOString() }),
            chat('c', 'Budget'),
        ] });
        render(<Sidebar onNewChat={vi.fn()} />);
        const times = [...list().querySelectorAll('.sb-row-time')].map((n) => n.textContent);
        expect(times).toHaveLength(2);
        expect(new Set(times).size).toBe(2);
    });

    it('keeps the daily destinations and footer in view, with the rest one click away', () => {
        render(<Sidebar onNewChat={vi.fn()} onMobileAccess={vi.fn()} />);
        const toggle = screen.getByRole('button', { name: 'More tools', expanded: false });
        for (const name of ['New chat', 'Memory', 'Documents', 'Settings', /Notifications/, /Mobile access/])
            expect(screen.getAllByRole('button', { name })[0], String(name)).toBeVisible();
        for (const name of ['Usage', 'Scheduled', 'Connectors', 'Skills'])
            expect(screen.queryByRole('button', { name }), name).not.toBeInTheDocument();
        fireEvent.click(toggle);
        expect(toggle).toHaveAttribute('aria-expanded', 'true');
        for (const name of ['New chat', 'Memory', 'Usage', 'Scheduled', 'Connectors', 'Documents', 'Skills', 'Settings', /Notifications/, /Mobile access/])
            expect(screen.getAllByRole('button', { name })[0], String(name)).toBeVisible();
    });

    it('shows running, queued with its place in line, failed, and an unread finished chat', () => {
        useChatStore.setState({
            sessions: [
                chat('a', 'Running one'),
                chat('b', 'Queued one'),
                chat('c', 'Broken one', { last_run_status: 'failed' }),
                chat('d', 'Fresh reply', { last_run_status: 'done', unread: true }),
                chat('e', 'Old reply', { last_run_status: 'done', unread: false }),
            ],
            runningSessionIds: ['a', 'b'], queuedSessionIds: ['b'],
        });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(screen.getByRole('button', { name: 'Running one, Working' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Queued one, Waiting for the GPU, Next in line' })).toBeInTheDocument();
        expect(screen.getByText('Next in line')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Broken one, Failed' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Fresh reply, Ready, unread' })).toBeInTheDocument();
        // A read reply needs no dot.
        expect(screen.getByRole('button', { name: 'Old reply' })).toBeInTheDocument();
    });

    it('says a queued chat\'s place in line in Arabic, on a line of its own under the title', () => {
        act(() => useChatStore.getState().setLocale('ar'));
        try {
            useChatStore.setState({
                sessions: [chat('b', 'Weekly grocery plan for the family')],
                runningSessionIds: ['b'], queuedSessionIds: ['b'],
            });
            render(<Sidebar onNewChat={vi.fn()} />);
            const note = document.querySelector('.sb-row-status')!;
            expect(stripIsolates(note.textContent!)).toBe('بالانتظار·التالي في الدور');
            // The note sits under the title, not beside it in the title's row.
            expect(note.parentElement).toBe(screen.getByText('Weekly grocery plan for the family').closest('.sb-row-text'));
            expect(note.parentElement!.className).toBe('sb-row-text');
        } finally {
            act(() => useChatStore.getState().setLocale('en'));
            localStorage.removeItem('gaia-chat-locale');
        }
    });

    it("keeps a queued chat's place and its unsent count on two lines, so neither is cut (Arabic)", () => {
        act(() => useChatStore.getState().setLocale('ar'));
        try {
            useChatStore.setState({
                sessions: [chat('b', 'Weekly grocery plan for the family')],
                runningSessionIds: ['b'], queuedSessionIds: ['b'], messageQueues: {},
            });
            useChatStore.getState().updateQueue('b', (q) => messageQueue.enqueue(messageQueue.enqueue(q, 'one', 'queued'), 'two', 'queued'));
            render(<Sidebar onNewChat={vi.fn()} />);
            const unsent = document.querySelector('.sb-row-queue')!;
            expect(document.querySelector('.sb-row-status')).toHaveTextContent('التالي في الدور');
            expect(unsent).toHaveTextContent('2');
            expect(unsent.getAttribute('title')).toBe(unsent.textContent);
        } finally {
            act(() => useChatStore.getState().setLocale('en'));
            localStorage.removeItem('gaia-chat-locale');
            useChatStore.setState({ messageQueues: {} });
        }
    });

    it('leaves a reply unread while another page covers its chat', async () => {
        vi.spyOn(document, 'hasFocus').mockReturnValue(true);
        useChatStore.setState({ sessions: [chat('a', 'Fresh reply', { last_run_status: 'done', unread: true })], currentSessionId: 'a', showUsageDashboard: true });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(mockedApi.markSessionRead).not.toHaveBeenCalled();
        act(() => useChatStore.setState({ showUsageDashboard: false }));
        await waitFor(() => expect(mockedApi.markSessionRead).toHaveBeenCalledWith('a'));
    });

    it('reopening a chat clears its unread state', async () => {
        vi.spyOn(document, 'hasFocus').mockReturnValue(true);
        useChatStore.setState({
            sessions: [chat('a', 'Fresh reply', { last_run_status: 'done', unread: true })],
        });
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Fresh reply, Ready, unread' }));

        await waitFor(() => expect(mockedApi.markSessionRead).toHaveBeenCalledWith('a'));
        expect(useChatStore.getState().sessions[0].unread).toBe(false);
        expect(screen.getByRole('button', { name: 'Fresh reply' })).toBeInTheDocument();
    });
});

describe('mark read failure', () => {
    it('reports it once instead of retrying in a loop', async () => {
        vi.spyOn(document, 'hasFocus').mockReturnValue(true);
        mockedApi.markSessionRead.mockRejectedValue(new Error('Backend unreachable'));
        useChatStore.setState({
            sessions: [chat('a', 'Fresh reply', { last_run_status: 'done', unread: true })],
            currentSessionId: 'a',
        });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(await screen.findByRole('alert')).toHaveTextContent('Backend unreachable');
        await new Promise((r) => setTimeout(r, 50));
        expect(mockedApi.markSessionRead).toHaveBeenCalledTimes(1);
    });
});

describe('eval and scheduled runs', () => {
    beforeEach(() => {
        useChatStore.setState({
            sessions: [
                chat('a', 'My chat'),
                chat('e', 'Eval: rag_quality_01', { kind: 'eval' }),
                chat('s', 'Schedule: morning brief', { kind: 'scheduled' }),
            ],
        });
    });

    it('shows only your own chats by default', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(screen.getByText('My chat')).toBeInTheDocument();
        expect(screen.queryByText('Eval: rag_quality_01')).not.toBeInTheDocument();
        expect(screen.queryByText('Schedule: morning brief')).not.toBeInTheDocument();
    });

    it('shows them behind the filter, and remembers the choice', () => {
        const { unmount } = render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Show 2 background runs' }));
        expect(screen.getByText('Eval: rag_quality_01')).toBeInTheDocument();
        unmount();
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(screen.getByText('Schedule: morning brief')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Hide background runs' })).toHaveAttribute('aria-pressed', 'true');
    });
});

describe('pinning', () => {
    it('pins a chat into its own group at the top and saves it', async () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Pin Plan the trip' }));
        expect(headings()).toEqual(['Pinned', 'Today']);
        expect(within(groupOf('Pinned')).getByText('Plan the trip')).toBeInTheDocument();
        await waitFor(() => expect(mockedApi.pinSession).toHaveBeenCalledWith('b', true));
    });

    it('rolls back and says so when the pin is not saved', async () => {
        mockedApi.pinSession.mockRejectedValueOnce(new Error('Session not found'));
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Pin Plan the trip' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('Session not found');
        expect(headings()).toEqual(['Today']);
    });
});
