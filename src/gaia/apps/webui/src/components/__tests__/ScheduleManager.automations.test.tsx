// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** What GAIA set up when asked in chat shows in Scheduled, beside the schedules made here. */

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ScheduleManager } from '../ScheduleManager';
import { useChatStore } from '../../stores/chatStore';
import { useScheduleStore } from '../../stores/scheduleStore';
import * as scheduleApi from '../../services/scheduleApi';
import * as automationsApi from '../../services/automationsApi';
import type { Automation } from '../../services/automationsApi';
import type { Schedule } from '../../types';

vi.mock('../../services/api');
vi.mock('../../services/scheduleApi');
vi.mock('../../services/automationsApi');

const news: Automation = {
    id: '9540878c',
    name: 'Weekday tech news',
    kind: 'summary',
    heartbeat: false,
    paused: false,
    every_seconds: 86400,
    next_at: Date.now() / 1000 + 3 * 3600,
    last_run_at: 0,
    runs: 0,
    prompt: 'Summarize the top tech news from the last 24 hours.',
    say: '',
    check: '',
    quiet: '',
    days: 'mon,tue,wed,thu,fri',
    failures: 0,
};

const schedule: Schedule = {
    id: 's1',
    name: 'inbox',
    interval_seconds: 3600,
    description: 'Every hour',
    description_parts: { kind: 'every', count: 1, unit: 'hour', days: null, time: null, start_hour: null, end_hour: null },
    prompt: 'summarise my inbox',
    status: 'active',
    created_at: null,
    last_run_at: null,
    next_run_at: null,
    last_result: null,
    run_count: 0,
    error_count: 0,
    session_id: null,
    schedule_config: null,
    last_error: null,
};

function reset() {
    useScheduleStore.setState({
        schedules: [], automations: [], automationsDeliver: null, automationsError: null,
        loading: false, error: null, actionError: null, errorCounts: null, finishedCounts: {},
    });
}

async function open() {
    await act(async () => { render(<ScheduleManager />); });
}

function card(name: string): HTMLElement {
    return screen.getByText(name).closest('.schedule-card') as HTMLElement;
}

beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    reset();
    useChatStore.setState({ showSchedules: true });
    vi.mocked(scheduleApi.listSchedules).mockResolvedValue({ schedules: [], total: 0 });
    vi.mocked(automationsApi.listAutomations).mockResolvedValue({ automations: [news], delivers: true });
});

describe('Scheduled lists what GAIA set up in chat', () => {
    it('shows an automation made in chat, though no schedule was made here', async () => {
        await open();

        const c = card('Weekday tech news');
        expect(c).toBeInTheDocument();
        expect(screen.queryByText(/No scheduled tasks yet/)).not.toBeInTheDocument();
        expect(within(c).getByText('Summary')).toHaveAttribute('title', expect.stringMatching(/asked in chat/));
        expect(within(c).getByText(/Weekdays/)).toBeInTheDocument();
        // Only what the automations store can do: no Run now, Edit or Past runs.
        expect(within(c).queryByRole('button', { name: /Run now/ })).not.toBeInTheDocument();
        expect(within(c).queryByRole('button', { name: /Edit/ })).not.toBeInTheDocument();
    });

    it('lists both kinds together, schedules first', async () => {
        vi.mocked(scheduleApi.listSchedules).mockResolvedValue({ schedules: [schedule], total: 1 });
        await open();

        const names = [...document.querySelectorAll('.schedule-card-name')].map((n) => n.textContent);
        expect(names).toEqual(['inbox', 'Weekday tech news']);
    });

    it('pauses and resumes an automation through its own store', async () => {
        vi.mocked(automationsApi.setAutomationPaused).mockResolvedValue({ ...news, paused: true });
        await open();

        await act(async () => { fireEvent.click(within(card('Weekday tech news')).getByRole('button', { name: /Pause/ })); });

        expect(automationsApi.setAutomationPaused).toHaveBeenCalledWith('9540878c', true);
        expect(scheduleApi.updateSchedule).not.toHaveBeenCalled();
        expect(within(card('Weekday tech news')).getByRole('button', { name: /Resume/ })).toBeInTheDocument();
    });

    it('deletes an automation at once, and Undo restores it without a backend call', async () => {
        vi.mocked(automationsApi.removeAutomation).mockResolvedValue(news);
        await open();

        fireEvent.click(within(card('Weekday tech news')).getByRole('button', { name: /Delete/ }));

        expect(screen.queryByText('Weekday tech news')).not.toBeInTheDocument();
        expect(screen.getByRole('status')).toHaveTextContent('Deleted "Weekday tech news"');
        expect(automationsApi.removeAutomation).not.toHaveBeenCalled();
        expect(scheduleApi.deleteSchedule).not.toHaveBeenCalled();

        fireEvent.click(screen.getByRole('button', { name: /Undo/ }));
        expect(card('Weekday tech news')).toBeInTheDocument();
        expect(automationsApi.removeAutomation).not.toHaveBeenCalled();
    });

    it('keeps a pending delete (and its Undo) through a poll when no schedule was made here', async () => {
        await open();
        fireEvent.click(within(card('Weekday tech news')).getByRole('button', { name: /Delete/ }));

        let answer!: (v: Awaited<ReturnType<typeof scheduleApi.listSchedules>>) => void;
        vi.mocked(scheduleApi.listSchedules).mockReturnValueOnce(new Promise((r) => { answer = r; }));
        let poll!: Promise<void>;
        act(() => { poll = useScheduleStore.getState().loadSchedules(); });
        expect(screen.getByRole('status')).toHaveTextContent('Deleted "Weekday tech news"');

        await act(async () => { answer({ schedules: [], total: 0 }); await poll; });
        expect(screen.getByRole('status')).toHaveTextContent('Deleted "Weekday tech news"');
        expect(screen.queryByText('Weekday tech news')).not.toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: /Undo/ }));
        expect(card('Weekday tech news')).toBeInTheDocument();
        expect(automationsApi.removeAutomation).not.toHaveBeenCalled();
    });

    it('says when nothing would deliver them, with a way to fix it', async () => {
        vi.mocked(automationsApi.listAutomations).mockResolvedValue({ automations: [news], delivers: false });
        const openSettings = vi.fn();
        useChatStore.setState({ openSettings });
        await open();

        expect(screen.getByText(/automations reach you through Discord/)).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Open Messaging' }));
        expect(openSettings).toHaveBeenCalledWith('messaging');
    });

    it('still shows the schedules when the automations cannot be read', async () => {
        vi.mocked(scheduleApi.listSchedules).mockResolvedValue({ schedules: [schedule], total: 1 });
        vi.mocked(automationsApi.listAutomations).mockRejectedValue(new Error('automations.json is corrupt'));
        await open();

        expect(card('inbox')).toBeInTheDocument();
        expect(screen.getByRole('alert')).toHaveTextContent('Could not load your automations: automations.json is corrupt');
    });

    it('still shows the automations when the schedules cannot be read', async () => {
        vi.mocked(scheduleApi.listSchedules).mockRejectedValue(new Error('db locked'));
        await open();

        expect(card('Weekday tech news')).toBeInTheDocument();
        expect(screen.getByText('Failed to load schedules')).toBeInTheDocument();
    });

    it('keeps a pause when an older list lands after it', async () => {
        vi.mocked(automationsApi.setAutomationPaused).mockResolvedValue({ ...news, paused: true });
        await open();
        let answer!: (v: automationsApi.AutomationList) => void;
        vi.mocked(automationsApi.listAutomations).mockReturnValueOnce(new Promise((r) => { answer = r; }));
        const poll = useScheduleStore.getState().loadAutomations();

        await act(async () => { fireEvent.click(within(card('Weekday tech news')).getByRole('button', { name: /Pause/ })); });
        await act(async () => { answer({ automations: [news], delivers: true }); await poll; });

        expect(within(card('Weekday tech news')).getByRole('button', { name: /Resume/ })).toBeInTheDocument();
    });

    it('keeps a deleted automation gone when an older list lands after it', async () => {
        vi.mocked(automationsApi.removeAutomation).mockResolvedValue(news);
        await open();
        let answer!: (v: automationsApi.AutomationList) => void;
        vi.mocked(automationsApi.listAutomations).mockReturnValueOnce(new Promise((r) => { answer = r; }));
        const poll = useScheduleStore.getState().loadAutomations();

        await act(async () => { await useScheduleStore.getState().removeAutomation('9540878c'); });
        await act(async () => { answer({ automations: [news], delivers: true }); await poll; });

        expect(screen.queryByText('Weekday tech news')).not.toBeInTheDocument();
    });
});

describe('the app-wide schedule poll', () => {
    it('does not read the automations', async () => {
        await act(async () => { await useScheduleStore.getState().loadSchedules(); });
        expect(automationsApi.listAutomations).not.toHaveBeenCalled();
    });
});
