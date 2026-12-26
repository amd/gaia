// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Sidebar } from '../Sidebar';
import { useChatStore } from '../../stores/chatStore';
import { useScheduleStore } from '../../stores/scheduleStore';
import type { Schedule } from '../../types';

vi.mock('../../services/api');

const FOLDED_KEY = 'gaia-chat-sidebar-pages-folded';
const PAGES = ['Memory', 'Usage', 'Scheduled', 'Connectors', 'Documents', 'Skills'];

const running = { id: 's1', name: 'Morning brief', running: true } as Schedule;
const toggle = () => screen.getByRole('button', { name: /^Pages/ });
const group = () => document.getElementById(toggle().getAttribute('aria-controls')!)!;

beforeEach(() => {
    localStorage.removeItem(FOLDED_KEY);
    useScheduleStore.setState({ schedules: [] });
    useChatStore.setState({
        sessions: [], currentSessionId: null, sidebarOpen: true, sidebarCollapsed: false, sidebarPagesFolded: false,
        settingsSection: null, showMemoryDashboard: false, showUsageDashboard: false, showSchedules: false, showDocLibrary: false, locale: 'en',
    });
});

afterEach(() => localStorage.removeItem(FOLDED_KEY));

describe('Sidebar pages', () => {
    it('are open until folded', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(toggle()).toHaveAttribute('aria-expanded', 'true');
        expect(group()).not.toHaveAttribute('inert');
        expect([...group().querySelectorAll('button')].map((b) => b.getAttribute('aria-label'))).toEqual(PAGES);
    });

    it('fold into one row, leaving New chat and search', async () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        await userEvent.click(toggle());
        expect(toggle()).toHaveAttribute('aria-expanded', 'false');
        // inert is what keeps the folded pages from the Tab key and screen readers.
        expect(group()).toHaveAttribute('inert');
        expect(toggle().querySelectorAll('.sb-pages-icons > svg')).toHaveLength(PAGES.length);
        expect(group()).not.toContainElement(screen.getByRole('button', { name: 'New chat' }));
        expect(group()).not.toContainElement(screen.getByRole('searchbox', { name: /Search chats/ }));
    });

    it('stay folded after a reload', async () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        await userEvent.click(toggle());
        vi.resetModules();
        const reloaded = await import('../../stores/chatStore');
        expect(reloaded.useChatStore.getState().sidebarPagesFolded).toBe(true);
        await userEvent.click(toggle());
        expect(localStorage.getItem(FOLDED_KEY)).toBe('false');
    });

    it('fold and unfold from the keyboard, keeping focus on the row', async () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        act(() => toggle().focus());
        await userEvent.keyboard('{Enter}');
        expect(toggle()).toHaveAttribute('aria-expanded', 'false');
        await userEvent.keyboard(' ');
        expect(toggle()).toHaveAttribute('aria-expanded', 'true');
        expect(toggle()).toHaveFocus();
    });

    it('show a running scheduled task, open or folded', async () => {
        useScheduleStore.setState({ schedules: [running] });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(screen.getByRole('button', { name: 'Scheduled, Running…' }).querySelector('.status-eyes')).toBeInTheDocument();
        await userEvent.click(toggle());
        expect(toggle()).toHaveAccessibleName('Pages, Scheduled: Running…');
        expect(toggle().querySelectorAll('.status-eyes')).toHaveLength(1);
        act(() => useScheduleStore.setState({ schedules: [{ ...running, running: false }] }));
        expect(toggle()).toHaveAccessibleName('Pages');
        expect(toggle().querySelector('.status-eyes')).toBeNull();
    });

    it('name the open page on the folded row', () => {
        useChatStore.setState({ sidebarPagesFolded: true, showMemoryDashboard: true });
        render(<Sidebar onNewChat={vi.fn()} />);
        expect(toggle()).toHaveTextContent('Memory');
        expect(toggle()).toHaveAccessibleName('Pages, Memory');
        expect(toggle()).toHaveAttribute('aria-current', 'page');
        act(() => useChatStore.setState({ showMemoryDashboard: false }));
        expect(toggle()).toHaveTextContent('Pages');
        expect(toggle()).not.toHaveAttribute('aria-current');
    });

    it('keep their own icons in the collapsed sidebar, folded or not', () => {
        useChatStore.setState({ sidebarPagesFolded: true, sidebarCollapsed: true });
        render(<Sidebar onNewChat={vi.fn()} />);
        for (const name of PAGES) expect(screen.getByRole('button', { name })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /^Pages/ })).not.toBeInTheDocument();
    });
});
