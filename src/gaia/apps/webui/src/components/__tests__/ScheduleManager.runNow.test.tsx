// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A new schedule can be tried at once instead of waiting for its first due time (#5718). */

import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ScheduleManager } from '../ScheduleManager';
import { useChatStore } from '../../stores/chatStore';
import { useScheduleStore } from '../../stores/scheduleStore';
import * as api from '../../services/scheduleApi';
import type { Schedule } from '../../types';

vi.mock('../../services/api');
vi.mock('../../services/scheduleApi');

const base: Schedule = {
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

function show(schedule: Schedule) {
    useScheduleStore.setState({ schedules: [schedule], loading: false, error: null, actionError: null, loadSchedules: vi.fn(async () => {}), loadAutomations: vi.fn(async () => {}) });
    render(<ScheduleManager />);
}

beforeEach(() => {
    vi.clearAllMocks();
    useChatStore.setState({ showSchedules: true });
});

describe('Run now', () => {
    it('runs the schedule and shows it running', async () => {
        vi.mocked(api.runScheduleNow).mockResolvedValue({ ...base, running: true });
        show(base);

        await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Run now/ })); });

        expect(api.runScheduleNow).toHaveBeenCalledWith('news');
        expect(screen.getByRole('button', { name: /Running…/ })).toBeDisabled();
    });

    it('says why when the run could not start', async () => {
        vi.mocked(api.runScheduleNow).mockRejectedValue(new Error("'news' is already running"));
        show(base);

        await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Run now/ })); });

        expect(screen.getByRole('alert')).toHaveTextContent('already running');
        expect(screen.getByText('news')).toBeInTheDocument();
        expect(useScheduleStore.getState().error).toBeNull();
    });

    it('clears an earlier action error once a run starts', async () => {
        vi.mocked(api.runScheduleNow)
            .mockRejectedValueOnce(new Error("'news' is already running"))
            .mockResolvedValueOnce({ ...base, running: true });
        show(base);

        await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Run now/ })); });
        expect(screen.getByRole('alert')).toBeInTheDocument();

        await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Run now/ })); });
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: /Running…/ })).toBeDisabled();
    });

    it('does not wipe a list-load error on success', async () => {
        vi.mocked(api.runScheduleNow).mockResolvedValue({ ...base, running: true });
        show(base);
        await act(async () => { useScheduleStore.setState({ error: 'Failed to load schedules', schedules: [base] }); });

        await act(async () => { await useScheduleStore.getState().runScheduleNow('news'); });
        expect(useScheduleStore.getState().error).toBe('Failed to load schedules');
    });
});
