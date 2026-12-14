// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** What is working or waiting stays in sight: on the collapsed rail, and over a long list. */

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Sidebar } from '../Sidebar';
import { useChatStore } from '../../stores/chatStore';
import { useModelStore } from '../../stores/modelStore';
import { useNotificationStore } from '../../stores/notificationStore';
import type { Session } from '../../types';

vi.mock('../../services/api');

function chat(id: string, title: string, extra: Partial<Session> = {}): Session {
    const at = new Date(2026, 10, 28, 9).toISOString();
    return {
        id, title, created_at: at, updated_at: at, model: '', system_prompt: null,
        message_count: 2, document_ids: [], inference_remote: false, kind: 'chat', group: null, ...extra,
    };
}

const rail = () => screen.queryByRole('button', { name: /Show the chat list$/ });
const list = () => screen.getByRole('navigation', { name: 'Recent chats' });
const activityLine = () => within(list()).queryByRole('group', { name: 'Chats working or waiting on you' });

/** jsdom lays nothing out; make the chat list taller than its box, as a long list is. */
function listScrolls(scrolls: boolean) {
    const tall = (el: Element) => scrolls && el.classList.contains('sb-list');
    Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
        configurable: true, get(this: HTMLElement) { return tall(this) ? 2000 : 0; },
    });
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
        configurable: true, get(this: HTMLElement) { return tall(this) ? 400 : 0; },
    });
}

beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 10, 28, 12));
    localStorage.clear();
    listScrolls(false);
    useModelStore.setState({ active: null });
    useNotificationStore.setState({ notifications: [] });
    useChatStore.setState({
        sessions: [
            chat('a', 'Plan the trip'),
            chat('b', 'Compare CSV parsers'),
            chat('c', 'Lisbon hotels'),
            chat('d', 'Needs a yes'),
            chat('e', 'Nightly eval', { kind: 'eval' }),
            chat('f', 'Quiet chat'),
        ],
        currentSessionId: null, runningSessionIds: ['b', 'e'], queuedSessionIds: ['c'], awaitingBySession: { d: 'permission' },
        pendingDeleteIds: [], sidebarOpen: true, sidebarCollapsed: true, settingsSection: null, messageQueues: {},
    });
});

afterEach(() => {
    vi.useRealTimers();
    delete (HTMLElement.prototype as { scrollHeight?: number }).scrollHeight;
    delete (HTMLElement.prototype as { clientHeight?: number }).clientHeight;
});

describe('the collapsed rail', () => {
    it('counts chats working and waiting, leaving out background runs', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        const button = rail()!;
        expect(button).toHaveAccessibleName('2 chats working, 1 needs you. Show the chat list');
        const parts = [...button.querySelectorAll('.sb-activity-part')].map((p) => [p.querySelector('.sb-dot, .state-mark')!.getAttribute('class'), p.textContent]);
        // Working is a pulsing dot and needs-you an alert mark: two shapes, not two near hues.
        expect(parts[0]).toEqual(['sb-dot is-running', '2']);
        expect(parts[1][0]).toContain('state-mark is-waiting');
        expect(parts[1][1]).toBe('1');
    });

    it('names only what there is', () => {
        useChatStore.setState({ runningSessionIds: ['b'], queuedSessionIds: [], awaitingBySession: {} });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(rail()).toHaveAccessibleName('1 chat working. Show the chat list');
        expect(rail()!.querySelector('.state-mark.is-waiting')).toBeNull();
    });

    it('counts background runs once they are shown', () => {
        localStorage.setItem('gaia-show-automated-runs', '1');
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(rail()).toHaveAccessibleName('3 chats working, 1 needs you. Show the chat list');
    });

    it('shows nothing when no chat works or waits', () => {
        useChatStore.setState({ runningSessionIds: [], queuedSessionIds: [], awaitingBySession: {} });
        const { container } = render(<Sidebar onNewChat={vi.fn()} />);
        expect(rail()).toBeNull();
        expect(container.querySelector('.sb-activity')).toBeNull();
    });

    it('opens the chat list', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(rail()!);
        expect(useChatStore.getState().sidebarCollapsed).toBe(false);
        expect(list()).toBeInTheDocument();
        expect(rail()).toBeNull();
    });
});

describe('the line over a long chat list', () => {
    beforeEach(() => useChatStore.setState({ sidebarCollapsed: false }));

    it('says what works and waits, and each part jumps to its first row', () => {
        listScrolls(true);
        render(<Sidebar onNewChat={vi.fn()} />);
        const line = activityLine()!;
        const [working, waiting] = within(line).getAllByRole('button');
        expect(working).toHaveTextContent('2 working');
        expect(waiting).toHaveTextContent('1 needs you');
        fireEvent.click(working);
        expect(document.activeElement?.closest('.sb-row')?.querySelector('.sb-row-title')?.textContent).toBe('Compare CSV parsers');
        fireEvent.click(waiting);
        expect(document.activeElement?.closest('.sb-row')?.querySelector('.sb-row-title')?.textContent).toBe('Needs a yes');
    });

    it('stays away from a list that fits, and once nothing is going on', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(activityLine()).toBeNull();
        listScrolls(true);
        act(() => useChatStore.setState({ runningSessionIds: [], queuedSessionIds: [], awaitingBySession: {} }));
        expect(activityLine()).toBeNull();
    });
});

describe('group actions', () => {
    beforeEach(() => {
        useChatStore.setState({
            sidebarCollapsed: false, runningSessionIds: [], queuedSessionIds: [], awaitingBySession: {},
            sessions: [chat('w', 'Quarterly numbers', { group: 'Work' }), chat('t', 'Lisbon hotels', { group: 'Trips' }), chat('o', 'Other chat')],
        });
    });

    it('draws Ungroup with its own icon, apart from Rename', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        const ungroup = screen.getByRole('button', { name: 'Ungroup Work' });
        expect(ungroup).toHaveAttribute('title', 'Ungroup');
        expect(ungroup.querySelector('svg')).toHaveClass('lucide-ungroup');
        expect(screen.getByRole('button', { name: 'Rename group Work' }).querySelector('svg')).toHaveClass('lucide-pencil');
    });

    it('separates the groups from New group in the move menu', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Move Other chat to a group' }));
        const menu = screen.getByRole('dialog', { name: 'Move to group' });
        const order = [...menu.querySelectorAll('.popover-item, [role="separator"]')].map((el) => el.getAttribute('role') ?? el.textContent);
        expect(order).toEqual(['Trips', 'Work', 'separator', 'New group…']);
    });
});
