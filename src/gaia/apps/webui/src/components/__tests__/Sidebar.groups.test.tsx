// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The user's groups in the chat list, and a parent with many started chats. */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FOLDED_GROUPS_KEY, Sidebar, UNDO_OFFER_MS } from '../Sidebar';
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
        message_count: 2, document_ids: [], inference_remote: false, kind: 'chat', group: null, ...extra,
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
const sectionOf = (name: RegExp) => screen.getByRole('button', { name }).closest('section')!;
const titlesIn = (el: HTMLElement) => [...el.querySelectorAll('.sb-row-title')].map((n) => n.textContent);
const rowTitles = () => titlesIn(list());
const workToggle = () => screen.getByRole('button', { name: /^Work/ });

beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 10, 28, 12));
    localStorage.clear();
    useModelStore.setState({ active: null });
    useNotificationStore.setState({ notifications: [] });
    useChatStore.setState({
        sessions: [
            chat('p', 'Parsers', { group: 'Work' }),
            kid('k1', 'Compare CSV parsers', 1),
            chat('w2', 'Quarterly numbers', { group: 'Work' }),
            chat('t', 'Lisbon hotels', { group: 'Trips' }),
            chat('o', 'Other chat'),
        ],
        currentSessionId: null, runningSessionIds: [], queuedSessionIds: [], awaitingBySession: {},
        pendingDeleteIds: [], sidebarOpen: true, sidebarCollapsed: false, settingsSection: null, messageQueues: {},
    });
});

afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    delete (window as { matchMedia?: unknown }).matchMedia;
});

describe('Groups in the sidebar', () => {
    it('lists each group under its name, after the pinned chats and before recency', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        const headings = within(list()).getAllByRole('heading').map((h) => h.textContent);
        expect(headings[0]).toMatch(/^Trips/);
        expect(headings[1]).toMatch(/^Work/);
        expect(headings[2]).toBe('Today');
        expect(titlesIn(sectionOf(/^Work/))).toEqual(['Parsers', 'Compare CSV parsers', 'Quarterly numbers']);
        expect(workToggle()).toHaveAttribute('aria-expanded', 'true');
        expect(workToggle()).toHaveAccessibleName(/2 chats/);
        expect(workToggle().querySelector('bdi[dir="auto"]')).toHaveTextContent('Work');
    });

    it('folds a group, and remembers it on the next visit', () => {
        const { unmount } = render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(workToggle());
        expect(workToggle()).toHaveAttribute('aria-expanded', 'false');
        expect(rowTitles()).not.toContain('Parsers');
        expect(rowTitles()).toContain('Lisbon hotels');
        expect(JSON.parse(localStorage.getItem(FOLDED_GROUPS_KEY)!)).toEqual(['Work']);
        unmount();

        render(<Sidebar onNewChat={vi.fn()} />);
        expect(workToggle()).toHaveAttribute('aria-expanded', 'false');
        fireEvent.click(workToggle());
        expect(rowTitles()).toContain('Parsers');
        expect(JSON.parse(localStorage.getItem(FOLDED_GROUPS_KEY)!)).toEqual([]);
    });

    it('keeps the open chat in view inside a folded group, under the chat that started it', () => {
        mockedApi.markSessionRead.mockResolvedValue({} as never);
        useChatStore.setState({ currentSessionId: 'k1' });
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(workToggle());
        expect(workToggle()).toHaveAttribute('aria-expanded', 'false');
        expect(titlesIn(sectionOf(/^Work/))).toEqual(['Parsers', 'Compare CSV parsers']);

        act(() => useChatStore.setState({ currentSessionId: 'w2' }));
        expect(titlesIn(sectionOf(/^Work/))).toEqual(['Quarterly numbers']);

        act(() => useChatStore.setState({ currentSessionId: 'o' }));
        expect(titlesIn(sectionOf(/^Work/))).toEqual([]);
    });

    it('still lists and folds chats when site data is blocked', () => {
        vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new DOMException('blocked', 'SecurityError'); });
        vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('blocked', 'SecurityError'); });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(rowTitles()).toContain('Parsers');
        fireEvent.click(workToggle());
        expect(workToggle()).toHaveAttribute('aria-expanded', 'false');
        expect(rowTitles()).not.toContain('Parsers');
    });

    it('marks a folded group where a chat inside, or a chat it started, is working or waiting', () => {
        localStorage.setItem(FOLDED_GROUPS_KEY, JSON.stringify(['Work']));
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(workToggle().querySelector('.sb-state')).toBeNull();

        act(() => useChatStore.setState({ runningSessionIds: ['k1'] }));
        const dot = workToggle().querySelector('.sb-state')!;
        expect(dot).toHaveClass('is-running');
        expect(dot).toHaveAttribute('aria-label', 'A chat in this group is working');
        expect(workToggle()).toHaveAccessibleName(/A chat in this group is working/);

        act(() => useChatStore.setState({ runningSessionIds: [], awaitingBySession: { w2: 'question' } }));
        // A waiting chat moves to Needs you, so the folded group has nothing running.
        expect(workToggle().querySelector('.sb-state')).toBeNull();

        fireEvent.click(workToggle());
        act(() => useChatStore.setState({ awaitingBySession: {}, runningSessionIds: ['w2'] }));
        expect(workToggle().querySelector('.sb-state'), 'an open group needs no summary').toBeNull();
    });

    it('moves a chat into an existing group, and takes it out again', async () => {
        mockedApi.setSessionGroup.mockResolvedValueOnce(chat('o', 'Other chat', { group: 'Trips' }));
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Move Other chat to a group' }));
        const menu = screen.getByRole('dialog', { name: 'Move to group' });
        expect(within(menu).getByRole('button', { name: 'Work' })).toBeInTheDocument();
        expect(within(menu).queryByRole('button', { name: 'Remove from group' })).not.toBeInTheDocument();
        fireEvent.click(within(menu).getByRole('button', { name: 'Trips' }));

        await waitFor(() => expect(mockedApi.setSessionGroup).toHaveBeenCalledWith('o', 'Trips'));
        await waitFor(() => expect(titlesIn(sectionOf(/^Trips/))).toEqual(['Lisbon hotels', 'Other chat']));
        expect(screen.queryByRole('dialog', { name: 'Move to group' })).not.toBeInTheDocument();

        mockedApi.setSessionGroup.mockResolvedValueOnce(chat('o', 'Other chat', { group: null }));
        fireEvent.click(screen.getByRole('button', { name: 'Move Other chat to a group' }));
        const again = screen.getByRole('dialog', { name: 'Move to group' });
        expect(within(again).getByRole('button', { name: 'Trips' })).toHaveAttribute('aria-current', 'true');
        fireEvent.click(within(again).getByRole('button', { name: 'Remove from group' }));
        await waitFor(() => expect(mockedApi.setSessionGroup).toHaveBeenLastCalledWith('o', null));
        await waitFor(() => expect(titlesIn(sectionOf(/^Trips/))).toEqual(['Lisbon hotels']));
    });

    it('does not call the server for the group the chat is already in', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Move Lisbon hotels to a group' }));
        fireEvent.click(within(screen.getByRole('dialog', { name: 'Move to group' })).getByRole('button', { name: 'Trips' }));
        expect(mockedApi.setSessionGroup).not.toHaveBeenCalled();
    });

    it('names a new group, trimmed, and refuses an empty name', async () => {
        mockedApi.setSessionGroup.mockResolvedValue(chat('o', 'Other chat', { group: 'Garden plans' }));
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Move Other chat to a group' }));
        fireEvent.click(within(screen.getByRole('dialog', { name: 'Move to group' })).getByRole('button', { name: 'New group…' }));
        const input = screen.getByRole('textbox', { name: 'Group name' });
        expect(input).toHaveFocus();
        expect(input).toHaveAttribute('maxLength', '40');

        fireEvent.change(input, { target: { value: '   ' } });
        fireEvent.keyDown(input, { key: 'Enter' });
        expect(mockedApi.setSessionGroup).not.toHaveBeenCalled();
        expect(input).toHaveAttribute('aria-invalid', 'true');

        fireEvent.change(input, { target: { value: '  Garden   plans ' } });
        fireEvent.keyDown(input, { key: 'Enter' });
        await waitFor(() => expect(mockedApi.setSessionGroup).toHaveBeenCalledWith('o', 'Garden plans'));
        await waitFor(() => expect(titlesIn(sectionOf(/^Garden plans/))).toEqual(['Other chat']));
    });

    it('cancels a new group with Escape', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Move Other chat to a group' }));
        fireEvent.click(within(screen.getByRole('dialog', { name: 'Move to group' })).getByRole('button', { name: 'New group…' }));
        fireEvent.keyDown(screen.getByRole('textbox', { name: 'Group name' }), { key: 'Escape' });
        expect(screen.queryByRole('dialog', { name: 'Move to group' })).not.toBeInTheDocument();
        expect(mockedApi.setSessionGroup).not.toHaveBeenCalled();
    });

    it('says so when a move fails, and leaves the chat where it was', async () => {
        mockedApi.setSessionGroup.mockRejectedValue(new Error('Server not reachable'));
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Move Other chat to a group' }));
        fireEvent.click(within(screen.getByRole('dialog', { name: 'Move to group' })).getByRole('button', { name: 'Work' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('Could not move the chat: Server not reachable');
        expect(titlesIn(sectionOf(/^Work/))).not.toContain('Other chat');
    });

    it('has no Move on a chat another chat started', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(screen.getByRole('button', { name: 'Move Parsers to a group' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Move Compare CSV parsers to a group' })).not.toBeInTheDocument();
    });

    it('puts Move to group in the phone menu, but not a child\'s', async () => {
        setPhone(true);
        mockedApi.setSessionGroup.mockResolvedValue(chat('o', 'Other chat', { group: 'Work' }));
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'More actions for Compare CSV parsers' }));
        expect(within(screen.getByRole('dialog', { name: 'Chat actions' })).queryByRole('button', { name: 'Move to group' })).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'More actions for Compare CSV parsers' }));

        fireEvent.click(screen.getByRole('button', { name: 'More actions for Other chat' }));
        fireEvent.click(within(screen.getByRole('dialog', { name: 'Chat actions' })).getByRole('button', { name: 'Move to group' }));
        fireEvent.click(within(screen.getByRole('dialog', { name: 'Move to group' })).getByRole('button', { name: 'Work' }));
        await waitFor(() => expect(mockedApi.setSessionGroup).toHaveBeenCalledWith('o', 'Work'));
    });

    it('renames a group with the exact names', async () => {
        mockedApi.renameSessionGroup.mockResolvedValue({ changed: 2 });
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Rename group Work' }));
        const input = screen.getByRole('textbox', { name: 'Rename group Work' });
        expect(input).toHaveValue('Work');
        fireEvent.change(input, { target: { value: '  Job ' } });
        fireEvent.keyDown(input, { key: 'Enter' });
        expect(mockedApi.renameSessionGroup).toHaveBeenCalledWith('Work', 'Job');
        expect(titlesIn(sectionOf(/^Job/))).toEqual(['Parsers', 'Compare CSV parsers', 'Quarterly numbers']);
        await waitFor(() => expect(screen.getByRole('button', { name: /^Job/ })).toHaveFocus());
    });

    it('keeps a folded group folded under its new name', async () => {
        mockedApi.renameSessionGroup.mockResolvedValue({ changed: 2 });
        localStorage.setItem(FOLDED_GROUPS_KEY, JSON.stringify(['Work']));
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Rename group Work' }));
        const input = screen.getByRole('textbox', { name: 'Rename group Work' });
        fireEvent.change(input, { target: { value: 'Job' } });
        fireEvent.keyDown(input, { key: 'Enter' });
        expect(screen.getByRole('button', { name: /^Job/ })).toHaveAttribute('aria-expanded', 'false');
        expect(JSON.parse(localStorage.getItem(FOLDED_GROUPS_KEY)!)).toEqual(['Job']);
    });

    it('leaves the name alone on Escape or an unchanged name', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Rename group Work' }));
        fireEvent.keyDown(screen.getByRole('textbox', { name: 'Rename group Work' }), { key: 'Enter' });
        fireEvent.click(screen.getByRole('button', { name: 'Rename group Work' }));
        const input = screen.getByRole('textbox', { name: 'Rename group Work' });
        fireEvent.change(input, { target: { value: 'Job' } });
        fireEvent.keyDown(input, { key: 'Escape' });
        expect(mockedApi.renameSessionGroup).not.toHaveBeenCalled();
        expect(workToggle()).toBeInTheDocument();
    });

    it('ungroups every chat in a group', async () => {
        mockedApi.renameSessionGroup.mockResolvedValue({ changed: 2 });
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Ungroup Work' }));
        expect(mockedApi.renameSessionGroup).toHaveBeenCalledWith('Work', null);
        expect(screen.queryByRole('button', { name: /^Work/ })).not.toBeInTheDocument();
        const today = within(list()).getByRole('heading', { name: 'Today' }).closest('section')!;
        expect(titlesIn(today)).toEqual(expect.arrayContaining(['Parsers', 'Quarterly numbers', 'Other chat']));
    });

    it('offers Undo after a move, and puts the chat back where it was', async () => {
        mockedApi.setSessionGroup.mockImplementation(async (id, group) => chat(id, 'Other chat', { group }));
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Move Other chat to a group' }));
        fireEvent.click(within(screen.getByRole('dialog', { name: 'Move to group' })).getByRole('button', { name: 'Trips' }));

        const status = (await screen.findByText('Moved to Trips')).closest('p')!;
        expect(status).toHaveAttribute('role', 'status');
        fireEvent.click(within(status).getByRole('button', { name: 'Undo' }));

        await waitFor(() => expect(mockedApi.setSessionGroup).toHaveBeenLastCalledWith('o', null));
        await waitFor(() => expect(titlesIn(sectionOf(/^Trips/))).toEqual(['Lisbon hotels']));
        expect(screen.queryByText('Moved to Trips')).not.toBeInTheDocument();
    });

    it('undoes an ungroup by filing each chat back, and a rename by renaming back', async () => {
        mockedApi.renameSessionGroup.mockResolvedValue({ changed: 2 });
        mockedApi.setSessionGroup.mockImplementation(async (id, group) => chat(id, id, { group }));
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Ungroup Work' }));
        fireEvent.click(within((await screen.findByText('Ungrouped Work')).closest('p')!).getByRole('button', { name: 'Undo' }));
        await waitFor(() => expect(mockedApi.setSessionGroup.mock.calls).toEqual([['p', 'Work'], ['w2', 'Work']]));
        await waitFor(() => expect(screen.getByRole('button', { name: /^Work/ })).toBeInTheDocument());

        fireEvent.click(screen.getByRole('button', { name: 'Rename group Trips' }));
        const field = screen.getByRole('textbox');
        fireEvent.change(field, { target: { value: 'Travel' } });
        fireEvent.keyDown(field, { key: 'Enter' });
        fireEvent.click(within((await screen.findByText('Renamed to Travel')).closest('p')!).getByRole('button', { name: 'Undo' }));
        await waitFor(() => expect(mockedApi.renameSessionGroup).toHaveBeenLastCalledWith('Travel', 'Trips'));
        await waitFor(() => expect(screen.getByRole('button', { name: /^Trips/ })).toBeInTheDocument());
    });

    it('keeps Undo on offer while the pointer or the keyboard is on it', async () => {
        vi.useFakeTimers();
        mockedApi.setSessionGroup.mockResolvedValueOnce(chat('o', 'Other chat', { group: 'Trips' }));
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Move Other chat to a group' }));
        fireEvent.click(within(screen.getByRole('dialog', { name: 'Move to group' })).getByRole('button', { name: 'Trips' }));
        await act(async () => { await vi.advanceTimersByTimeAsync(10); });
        const notice = screen.getByText('Moved to Trips').closest('p')!;

        fireEvent.mouseEnter(notice);
        await act(async () => { await vi.advanceTimersByTimeAsync(UNDO_OFFER_MS * 2); });
        expect(screen.getByText('Moved to Trips')).toBeInTheDocument();
        fireEvent.mouseLeave(notice);
        fireEvent.focus(within(notice).getByRole('button', { name: 'Undo' }));
        await act(async () => { await vi.advanceTimersByTimeAsync(UNDO_OFFER_MS * 2); });
        expect(screen.getByText('Moved to Trips')).toBeInTheDocument();
        fireEvent.blur(within(notice).getByRole('button', { name: 'Undo' }));
        await act(async () => { await vi.advanceTimersByTimeAsync(UNDO_OFFER_MS); });
        expect(screen.queryByText('Moved to Trips')).not.toBeInTheDocument();
    });

    it('gives a touch screen of any width the one row menu, since nothing can hover', () => {
        Object.defineProperty(window, 'matchMedia', {
            configurable: true,
            value: (query: string) => ({ matches: query === '(hover: none)', media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
        });
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'More actions for Other chat' }));
        expect(screen.getByRole('button', { name: 'Move to group' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Move Other chat to a group' })).not.toBeInTheDocument();
    });

    it('withdraws the Undo offer after a few seconds, and says so when undoing fails', async () => {
        vi.useFakeTimers();
        mockedApi.setSessionGroup.mockResolvedValueOnce(chat('o', 'Other chat', { group: 'Trips' }));
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Move Other chat to a group' }));
        fireEvent.click(within(screen.getByRole('dialog', { name: 'Move to group' })).getByRole('button', { name: 'Trips' }));
        await act(async () => { await vi.advanceTimersByTimeAsync(10); });
        expect(screen.getByText('Moved to Trips')).toBeInTheDocument();
        await act(async () => { await vi.advanceTimersByTimeAsync(UNDO_OFFER_MS); });
        expect(screen.queryByText('Moved to Trips')).not.toBeInTheDocument();

        mockedApi.setSessionGroup.mockResolvedValueOnce(chat('o', 'Other chat', { group: null }));
        fireEvent.click(screen.getByRole('button', { name: 'Move Other chat to a group' }));
        fireEvent.click(within(screen.getByRole('dialog', { name: 'Move to group' })).getByRole('button', { name: 'Remove from group' }));
        await act(async () => { await vi.advanceTimersByTimeAsync(10); });
        mockedApi.setSessionGroup.mockRejectedValueOnce(new Error('Database is locked'));
        fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
        await act(async () => { await vi.advanceTimersByTimeAsync(10); });
        expect(screen.getByRole('alert')).toHaveTextContent('Could not undo: Database is locked');
    });

    it('says so when a rename or ungroup fails, and puts the group back', async () => {
        mockedApi.renameSessionGroup.mockRejectedValue(new Error('Database is locked'));
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Ungroup Work' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('Could not ungroup the chats: Database is locked');
        expect(titlesIn(sectionOf(/^Work/))).toEqual(['Parsers', 'Compare CSV parsers', 'Quarterly numbers']);

        fireEvent.click(screen.getByRole('button', { name: 'Rename group Work' }));
        const input = screen.getByRole('textbox', { name: 'Rename group Work' });
        fireEvent.change(input, { target: { value: 'Job' } });
        fireEvent.keyDown(input, { key: 'Enter' });
        await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Could not rename the group: Database is locked'));
        expect(workToggle()).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /^Job/ })).not.toBeInTheDocument();
    });

    it('offers Rename and Ungroup in a phone menu', async () => {
        setPhone(true);
        mockedApi.renameSessionGroup.mockResolvedValue({ changed: 2 });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(screen.queryByRole('button', { name: 'Ungroup Work' })).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'More actions for group Work' }));
        fireEvent.click(within(screen.getByRole('dialog', { name: 'Group actions' })).getByRole('button', { name: 'Ungroup' }));
        expect(mockedApi.renameSessionGroup).toHaveBeenCalledWith('Work', null);
    });
});

describe('A parent with many started chats', () => {
    beforeEach(() => {
        useChatStore.setState({
            sessions: [
                chat('p', 'Parsers'),
                ...Array.from({ length: 8 }, (_, i) => kid(`k${i}`, `Child ${i}`, i)),
            ],
        });
    });

    it('shows five, then the rest on request', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(rowTitles()).toEqual(['Parsers', 'Child 3', 'Child 4', 'Child 5', 'Child 6', 'Child 7']);
        const more = screen.getByRole('button', { name: 'Show 3 more' });
        expect(more).toHaveAttribute('aria-expanded', 'false');
        expect(more.closest('li')).toHaveClass('is-child');

        fireEvent.click(more);
        expect(rowTitles()).toEqual(['Parsers', ...Array.from({ length: 8 }, (_, i) => `Child ${i}`)]);
        fireEvent.click(screen.getByRole('button', { name: 'Show fewer' }));
        expect(rowTitles()).toHaveLength(6);
    });

    it('keeps working children and the open chat in view', () => {
        useChatStore.setState({ runningSessionIds: ['k0'], currentSessionId: 'k1' });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(rowTitles()).toEqual(['Parsers', 'Child 0', 'Child 1', 'Child 5', 'Child 6', 'Child 7']);
    });

    it('needs no Show more for five or fewer', () => {
        useChatStore.setState((st) => ({ sessions: st.sessions.slice(0, 6) }));
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(rowTitles()).toHaveLength(6);
        expect(screen.queryByRole('button', { name: /Show \d+ more/ })).not.toBeInTheDocument();
    });
});
