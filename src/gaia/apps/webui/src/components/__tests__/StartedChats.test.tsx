// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The parent chat lists the chats it started and how each is doing, live.

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { startedThatFit, StartedChats } from '../StartedChats';
import { useChatStore } from '../../stores/chatStore';
import { useNotificationStore } from '../../stores/notificationStore';
import { stripIsolates } from '../../i18n/registry';
import { resetUiLocale, setUiLocale } from '../../test/dates';
import type { Session } from '../../types';

vi.mock('../../services/api');

function chat(id: string, title: string, extra: Partial<Session> = {}): Session {
    return {
        id, title, created_at: '2026-11-28T09:00:00Z', updated_at: '2026-11-28T09:00:00Z', model: '',
        system_prompt: null, message_count: 2, document_ids: [], kind: 'chat', ...extra,
    };
}

const kid = (id: string, title: string, minute: number, extra: Partial<Session> = {}) =>
    chat(id, title, { parent_session_id: 'p', created_at: `2026-11-28T09:${String(minute).padStart(2, '0')}:00Z`, ...extra });

const parent = chat('p', 'Parsers');
const group = () => screen.getByRole('group', { name: 'Chats this one started' });
const names = () => within(group()).getAllByRole('button').map((b) => b.getAttribute('aria-label') ?? b.textContent);

beforeEach(() => {
    useNotificationStore.setState({ notifications: [] });
    useChatStore.setState({
        sessions: [
            parent,
            kid('k2', 'Check quoted-field tests', 2, { last_run_status: 'done' }),
            kid('k1', 'Compare CSV parsers', 1),
            kid('k3', 'Review in Arabic', 3, { last_run_status: 'failed' }),
            chat('o', 'Other chat'),
        ],
        currentSessionId: 'p', runningSessionIds: ['k1'], queuedSessionIds: [], awaitingBySession: {},
    });
});

afterEach(resetUiLocale);

describe('StartedChats', () => {
    it('lists the chats this one started, oldest first, each naming its state', () => {
        const { container } = render(<StartedChats session={parent} />);
        expect(container.querySelector('.task-started-label')?.textContent).toBe('Started:');
        expect(names()).toEqual([
            'Compare CSV parsers, Working',
            'Check quoted-field tests, Done',
            'Review in Arabic, Failed',
        ]);
        const marks = [...container.querySelectorAll('.task-started-chat')].map((b) => b.querySelector('.sb-dot, .state-mark')!.getAttribute('class')!);
        // Each state has its own shape: a dot while working, a check, a cross.
        expect(marks[0]).toBe('sb-dot is-running');
        expect(marks[1]).toContain('lucide-check');
        expect(marks[1]).toContain('state-mark is-done');
        expect(marks[2]).toContain('lucide-x');
        expect(marks[2]).toContain('state-mark is-failed');
        expect(container.querySelector('.task-started-title')?.tagName).toBe('BDI');
        expect(container.querySelector('.task-started-title')).toHaveAttribute('dir', 'auto');
        expect(container.querySelector('.task-started-alert')).toBeNull();
    });

    it('follows a chat from working to done without a reload', () => {
        render(<StartedChats session={parent} />);
        expect(names()[0]).toBe('Compare CSV parsers, Working');
        act(() => {
            useChatStore.setState((s) => ({
                runningSessionIds: [],
                sessions: s.sessions.map((x) => (x.id === 'k1' ? { ...x, last_run_status: 'done' } : x)),
            }));
        });
        expect(names()[0]).toBe('Compare CSV parsers, Done');
        act(() => {
            useChatStore.setState((s) => ({ sessions: [...s.sessions, kid('k4', 'A new one', 4)], runningSessionIds: ['k4'] }));
        });
        expect(names()).toContain('A new one, Working');
    });

    it('says so when one waits on the user, in the line and on its button', () => {
        useChatStore.setState({ awaitingBySession: { k1: 'permission' } });
        const { container } = render(<StartedChats session={parent} />);
        expect(container.querySelector('.task-started-alert')?.textContent).toBe('A chat this one started needs you');
        const waiting = screen.getByRole('button', { name: 'Compare CSV parsers, Needs you' });
        expect(waiting.querySelector('.task-started-needs')?.textContent).toBe('Needs you');
        expect(waiting.querySelector('.state-mark')).toHaveClass('is-waiting');
    });

    it('opens a chat on click', () => {
        render(<StartedChats session={parent} />);
        fireEvent.click(screen.getByRole('button', { name: 'Review in Arabic, Failed' }));
        expect(useChatStore.getState().currentSessionId).toBe('k3');
    });

    it('shows four, the busy ones kept, and "+N more" for the rest', () => {
        const many = Array.from({ length: 7 }, (_, i) => kid(`m${i}`, `Task ${i}`, i, { last_run_status: 'done' }));
        useChatStore.setState({ sessions: [parent, ...many], runningSessionIds: ['m0'] });
        render(<StartedChats session={parent} />);
        const more = screen.getByRole('button', { name: '+3 more' });
        expect(more).toHaveAttribute('aria-expanded', 'false');
        expect(names()).toEqual(['Task 0, Working', 'Task 4, Done', 'Task 5, Done', 'Task 6, Done', '+3 more']);
        fireEvent.click(more);
        expect(names()).toHaveLength(8);
        expect(screen.getByRole('button', { name: 'Show fewer' })).toHaveAttribute('aria-expanded', 'true');
    });

    it('shows nothing for a chat that started none, or no chat', () => {
        const { container, rerender } = render(<StartedChats session={chat('o', 'Other chat')} />);
        expect(container).toBeEmptyDOMElement();
        rerender(<StartedChats session={undefined} />);
        expect(container).toBeEmptyDOMElement();
    });

    it('reads in Arabic', () => {
        setUiLocale('ar');
        useChatStore.setState({ awaitingBySession: { k1: 'permission' } });
        const { container } = render(<StartedChats session={parent} />);
        expect(container.querySelector('.task-started-label')?.textContent).toBe('بدأت:');
        expect(stripIsolates(container.querySelector('.task-started-alert')?.textContent ?? '')).toContain('محادثة بدأتها هذه المحادثة بانتظارك');
        expect(container.querySelector('.task-started-needs')?.textContent).toBe('بانتظارك');
    });
});


describe('how many started chats fit the row', () => {
    it('gives each one room to be told apart, and always shows at least one', () => {
        expect(startedThatFit(1140)).toBe(4);
        expect(startedThatFit(920)).toBe(3);
        expect(startedThatFit(730)).toBe(2);
        expect(startedThatFit(640)).toBe(1);
        expect(startedThatFit(300)).toBe(1);
        // Not measured yet (no layout): the usual four.
        expect(startedThatFit(0)).toBe(4);
    });
});
