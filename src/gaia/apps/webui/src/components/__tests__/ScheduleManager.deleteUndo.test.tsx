// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Deleting a scheduled task is immediate, with Undo until the delete commits (#7710). */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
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

const news: Schedule = {
    id: 's1',
    name: 'news',
    interval_seconds: 3600,
    description: 'Every hour',
    description_parts: { kind: 'every', count: 1, unit: 'hour', days: null, time: null, start_hour: null, end_hour: null },
    prompt: 'summarise the news',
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

const digest: Schedule = { ...news, id: 's2', name: 'digest' };

const automation: Automation = {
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

function show() {
    useScheduleStore.setState({
        schedules: [news, digest], automations: [automation], automationsDeliver: null, automationsError: null,
        loading: false, error: null, actionError: null, errorCounts: null, finishedCounts: {},
        loadSchedules: vi.fn(async () => {}), loadAutomations: vi.fn(async () => {}),
    });
    render(<ScheduleManager />);
}

const cardFor = (name: string) => (screen.queryByText(name)?.closest('.schedule-card') as HTMLElement | null | undefined) ?? null;

function deleteCard(name: string) {
    fireEvent.click(within(cardFor(name)!).getByRole('button', { name: /Delete/ }));
}

beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    useChatStore.setState({ showSchedules: true });
});

afterEach(() => {
    vi.useRealTimers();
});

describe('Deleting a scheduled task', () => {
    it('hides the card at once and Undo brings it back with no backend delete', async () => {
        show();

        deleteCard('news');

        expect(cardFor('news')).toBeNull();
        expect(screen.getByRole('status')).toHaveTextContent('Deleted "news"');
        expect(scheduleApi.deleteSchedule).not.toHaveBeenCalled();

        fireEvent.click(screen.getByRole('button', { name: /Undo/ }));

        expect(cardFor('news')).not.toBeNull();
        expect(screen.queryByRole('status')).not.toBeInTheDocument();
        expect(scheduleApi.deleteSchedule).not.toHaveBeenCalled();
    });

    it('commits the delete when the Undo window runs out', async () => {
        vi.useFakeTimers();
        vi.mocked(scheduleApi.deleteSchedule).mockResolvedValue(undefined);
        show();

        deleteCard('news');
        expect(scheduleApi.deleteSchedule).not.toHaveBeenCalled();

        await act(async () => { await vi.advanceTimersByTimeAsync(6000); });

        expect(scheduleApi.deleteSchedule).toHaveBeenCalledWith('news');
        expect(screen.queryByRole('status')).not.toBeInTheDocument();
    });

    it('shows the task again when the committed delete fails', async () => {
        vi.useFakeTimers();
        vi.mocked(scheduleApi.deleteSchedule).mockRejectedValue(new Error('server down'));
        show();

        deleteCard('news');
        await act(async () => { await vi.advanceTimersByTimeAsync(6000); });

        expect(scheduleApi.deleteSchedule).toHaveBeenCalledWith('news');
        expect(cardFor('news')).not.toBeNull();
        expect(screen.getByRole('alert')).toHaveTextContent('server down');
    });

    it('commits the first delete at once when a second one starts', async () => {
        vi.mocked(scheduleApi.deleteSchedule).mockResolvedValue(undefined);
        show();

        deleteCard('news');
        deleteCard('digest');

        expect(scheduleApi.deleteSchedule).toHaveBeenCalledTimes(1);
        expect(scheduleApi.deleteSchedule).toHaveBeenCalledWith('news');
        expect(screen.getByRole('status')).toHaveTextContent('Deleted "digest"');

        fireEvent.click(screen.getByRole('button', { name: /Undo/ }));
        expect(cardFor('digest')).not.toBeNull();
        await waitFor(() => expect(cardFor('news')).toBeNull());
    });

    it('commits on pagehide, so a reload or quit cannot lose the delete', () => {
        vi.mocked(scheduleApi.deleteSchedule).mockResolvedValue(undefined);
        show();

        deleteCard('news');
        expect(scheduleApi.deleteSchedule).not.toHaveBeenCalled();

        fireEvent(window, new Event('pagehide'));

        expect(scheduleApi.deleteSchedule).toHaveBeenCalledWith('news');
        expect(screen.queryByRole('status')).not.toBeInTheDocument();
    });

    it('does the same for an automation set up in chat', async () => {
        vi.useFakeTimers();
        vi.mocked(automationsApi.removeAutomation).mockResolvedValue(automation);
        show();

        deleteCard('Weekday tech news');
        expect(cardFor('Weekday tech news')).toBeNull();
        expect(screen.getByRole('status')).toHaveTextContent('Deleted "Weekday tech news"');
        expect(automationsApi.removeAutomation).not.toHaveBeenCalled();

        fireEvent.click(screen.getByRole('button', { name: /Undo/ }));
        expect(cardFor('Weekday tech news')).not.toBeNull();
        expect(automationsApi.removeAutomation).not.toHaveBeenCalled();

        deleteCard('Weekday tech news');
        await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
        expect(automationsApi.removeAutomation).toHaveBeenCalledWith('9540878c');
    });
});
