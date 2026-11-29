// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Chats another chat started sit under their parent and can be stopped from the list. */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Sidebar } from '../Sidebar';
import { useChatStore } from '../../stores/chatStore';
import { useModelStore } from '../../stores/modelStore';
import { useNotificationStore } from '../../stores/notificationStore';
import * as api from '../../services/api';
import type { Session } from '../../types';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);

function chat(id: string, title: string, extra: Partial<Session> = {}): Session {
    const at = new Date(2026, 10, 28, 9).toISOString();
    return {
        id, title, created_at: at, updated_at: at, model: '', system_prompt: null,
        message_count: 2, document_ids: [], inference_remote: false, kind: 'chat', ...extra,
    };
}

const kid = (id: string, title: string, minute: number, extra: Partial<Session> = {}) =>
    chat(id, title, { parent_session_id: 'p', created_at: new Date(2026, 10, 28, 9, minute).toISOString(), ...extra });

function setPhone(phone: boolean) {
    Object.defineProperty(window, 'matchMedia', {
        configurable: true,
        value: (query: string) => ({
            matches: phone && query === '(max-width: 768px)',
            media: query,
            addEventListener: vi.fn(),
            removeEventListener: vi.fn(),
        }),
    });
}

const list = () => screen.getByRole('navigation', { name: 'Recent chats' });
const rowOf = (title: string) => within(list()).getByText(title).closest('li')!;
const rowTitles = () => within(list()).getAllByRole('listitem').map((li) => li.querySelector('.sb-row-title')?.textContent);

beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 10, 28, 12));
    localStorage.clear();
    mockedApi.cancelStream.mockResolvedValue({ cancelled: true });
    useModelStore.setState({ active: null });
    useNotificationStore.setState({ notifications: [] });
    useChatStore.setState({
        sessions: [
            kid('k2', 'Check quoted-field tests', 2, { last_run_status: 'failed' }),
            chat('p', 'Parsers'),
            kid('k1', 'Compare CSV parsers', 1),
            chat('o', 'Other chat'),
        ],
        currentSessionId: null, runningSessionIds: ['k1'], queuedSessionIds: [], awaitingBySession: {},
        pendingDeleteIds: [], sidebarOpen: true, sidebarCollapsed: false, settingsSection: null, messageQueues: {},
    });
});

afterEach(() => {
    vi.useRealTimers();
    delete (window as { matchMedia?: unknown }).matchMedia;
});

describe('Child sessions in the sidebar', () => {
    it('lists children right under their parent, indented, oldest first', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(rowTitles()).toEqual(['Parsers', 'Compare CSV parsers', 'Check quoted-field tests', 'Other chat']);
        expect(rowOf('Compare CSV parsers')).toHaveClass('is-child');
        expect(rowOf('Check quoted-field tests')).toHaveClass('is-child');
        expect(rowOf('Parsers')).not.toHaveClass('is-child');
        expect(rowOf('Compare CSV parsers')).toHaveAttribute('data-status', 'running');
        expect(rowOf('Check quoted-field tests')).toHaveAttribute('data-status', 'failed');
    });

    it('marks only a working chat as running, and one that just ended as finished', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(rowOf('Compare CSV parsers')).toHaveClass('is-running');
        expect(rowOf('Parsers')).not.toHaveClass('is-running');
        // Failed before the list was opened: nothing just happened.
        expect(rowOf('Check quoted-field tests')).not.toHaveClass('is-finished');

        act(() => useChatStore.setState((st) => ({
            runningSessionIds: [],
            sessions: st.sessions.map((x) => (x.id === 'k1' ? { ...x, last_run_status: 'done', unread: true } : x)),
        })));
        expect(rowOf('Compare CSV parsers')).not.toHaveClass('is-running');
        expect(rowOf('Compare CSV parsers')).toHaveClass('is-finished');

        act(() => useChatStore.setState({ runningSessionIds: ['k1'] }));
        expect(rowOf('Compare CSV parsers')).not.toHaveClass('is-finished');
    });

    it('marks a first turn as finished though it has no status for a moment', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        act(() => useChatStore.setState({ runningSessionIds: [] }));
        expect(rowOf('Compare CSV parsers')).not.toHaveAttribute('data-status');
        expect(rowOf('Compare CSV parsers')).not.toHaveClass('is-finished');

        act(() => useChatStore.setState((st) => ({
            sessions: st.sessions.map((x) => (x.id === 'k1' ? { ...x, last_run_status: 'done', unread: true } : x)),
        })));
        expect(rowOf('Compare CSV parsers')).toHaveClass('is-finished');
    });

    it('marks a turn that ended at a permission prompt as finished', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        act(() => useChatStore.setState({ runningSessionIds: ['k1'], awaitingBySession: { k1: 'permission' } }));
        expect(rowOf('Compare CSV parsers')).toHaveAttribute('data-status', 'waiting');

        act(() => useChatStore.setState((st) => ({
            runningSessionIds: [], awaitingBySession: {},
            sessions: st.sessions.map((x) => (x.id === 'k1' ? { ...x, last_run_status: 'done', unread: true } : x)),
        })));
        expect(rowOf('Compare CSV parsers')).toHaveClass('is-finished');
    });

    it('does not mark the chat being read as finished', () => {
        useChatStore.setState({ currentSessionId: 'k1' });
        render(<Sidebar onNewChat={vi.fn()} />);
        act(() => useChatStore.setState((st) => ({
            runningSessionIds: [],
            sessions: st.sessions.map((x) => (x.id === 'k1' ? { ...x, last_run_status: 'done' } : x)),
        })));
        expect(rowOf('Compare CSV parsers')).not.toHaveClass('is-finished');

        // Leaving that chat afterwards doesn't light the row it was read in.
        act(() => useChatStore.setState({ currentSessionId: 'o' }));
        expect(rowOf('Compare CSV parsers')).not.toHaveClass('is-finished');
    });

    it('drops the finished mark once the chat is opened', () => {
        mockedApi.markSessionRead.mockResolvedValue({} as never);
        render(<Sidebar onNewChat={vi.fn()} />);
        act(() => useChatStore.setState((st) => ({
            runningSessionIds: [],
            sessions: st.sessions.map((x) => (x.id === 'k1' ? { ...x, last_run_status: 'done', unread: true } : x)),
        })));
        expect(rowOf('Compare CSV parsers')).toHaveClass('is-finished');
        act(() => useChatStore.setState({ currentSessionId: 'k1' }));
        act(() => useChatStore.setState({ currentSessionId: 'o' }));
        expect(rowOf('Compare CSV parsers')).not.toHaveClass('is-finished');
    });

    it('draws each state as its own shape, the same ones the started-chats row uses', () => {
        useChatStore.setState((st) => ({
            awaitingBySession: { o: 'permission' },
            sessions: st.sessions.map((x) => (x.id === 'p' ? { ...x, last_run_status: 'done', unread: true } : x)),
        }));
        render(<Sidebar onNewChat={vi.fn()} />);
        const mark = (title: string) => rowOf(title).querySelector('.sb-state')!;
        expect(mark('Compare CSV parsers').querySelector('.sb-dot')).toHaveClass('is-running');
        expect(mark('Check quoted-field tests').querySelector('.lucide-x')).toHaveClass('is-failed');
        expect(mark('Parsers').querySelector('.lucide-check')).toHaveClass('is-done');
        expect(mark('Other chat').querySelector('.lucide-circle-alert')).toHaveClass('is-waiting');
        expect(mark('Other chat')).toHaveClass('is-waiting');
    });

    it('offers Stop only while a child runs, and stops that child', async () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(screen.queryByRole('button', { name: 'Stop Check quoted-field tests' })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Stop Parsers' })).not.toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: 'Stop Compare CSV parsers' }));
        await waitFor(() => expect(mockedApi.cancelStream).toHaveBeenCalledTimes(1));
        expect(mockedApi.cancelStream).toHaveBeenCalledWith('k1');

        act(() => useChatStore.setState({ runningSessionIds: [], queuedSessionIds: ['k1'] }));
        expect(screen.getByRole('button', { name: 'Stop Compare CSV parsers' })).toBeInTheDocument();
        act(() => useChatStore.setState({ queuedSessionIds: [] }));
        expect(screen.queryByRole('button', { name: 'Stop Compare CSV parsers' })).not.toBeInTheDocument();
    });

    it('says so when Stop fails', async () => {
        mockedApi.cancelStream.mockRejectedValue(new Error('Server not reachable'));
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Stop Compare CSV parsers' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('Could not stop the chat: Server not reachable');
    });

    it('has no pin on a child row', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(screen.getByRole('button', { name: 'Pin Parsers' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Pin Compare CSV parsers' })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Rename Compare CSV parsers' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Delete Compare CSV parsers' })).toBeInTheDocument();
    });

    it('puts Stop in the phone menu, and leaves Pin out', async () => {
        setPhone(true);
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'More actions for Compare CSV parsers' }));
        const menu = screen.getByRole('dialog', { name: 'Chat actions' });
        expect(within(menu).queryByRole('button', { name: 'Pin' })).not.toBeInTheDocument();
        fireEvent.click(within(menu).getByRole('button', { name: 'Stop' }));
        await waitFor(() => expect(mockedApi.cancelStream).toHaveBeenCalledWith('k1'));
    });

    it('lists a child waiting on the user in Needs you, naming the chat that started it', () => {
        act(() => useChatStore.setState({ awaitingBySession: { k1: 'permission' } }));
        render(<Sidebar onNewChat={vi.fn()} />);
        const needsYou = within(list()).getByRole('heading', { name: 'Needs you' }).closest('section')!;
        const row = within(needsYou).getByText('Compare CSV parsers').closest('li')!;
        expect(row).not.toHaveClass('is-child');
        expect(row.querySelector('.sb-row-origin')?.textContent).toBe('Started byParsers');
        expect(within(row).getByRole('button', { name: 'Stop Compare CSV parsers' })).toBeInTheDocument();
        expect(rowTitles().filter((t) => t === 'Compare CSV parsers')).toHaveLength(1);
    });

    it('lists a child whose parent was deleted as an ordinary chat', () => {
        act(() => useChatStore.setState({ sessions: [kid('k1', 'Compare CSV parsers', 1), chat('o', 'Other chat')] }));
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(rowOf('Compare CSV parsers')).not.toHaveClass('is-child');
    });

    it('shows search results flat', () => {
        vi.useRealTimers();
        mockedApi.searchSessions.mockResolvedValue({ results: [], truncated: false } as never);
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'pars' } });
        expect(rowTitles()).toEqual(['Parsers', 'Compare CSV parsers']);
        expect(list().querySelector('.sb-row.is-child')).toBeNull();
    });
});
