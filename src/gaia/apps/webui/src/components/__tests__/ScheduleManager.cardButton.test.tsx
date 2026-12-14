// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A schedule card expands through its Past runs button, never a focusable card. */

import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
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

beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getScheduleResults).mockResolvedValue({ results: [], total: 0 });
    useChatStore.setState({ showSchedules: true });
    useScheduleStore.setState({
        schedules: [base], loading: false, error: null, actionError: null, selectedSchedule: null,
        loadSchedules: vi.fn(async () => {}), loadAutomations: vi.fn(async () => {}),
    });
});

const pastRuns = () => screen.getByRole('button', { name: /Past runs/ });

describe('schedule card', () => {
    it('expands through one real button that says whether it is open', () => {
        render(<ScheduleManager />);
        expect(pastRuns()).toHaveAttribute('aria-expanded', 'false');
        expect(screen.queryByRole('button', { name: /^news/ })).toBeNull();
    });

    it('opens on a click and on Enter, and points at the details it opens', async () => {
        const user = userEvent.setup();
        render(<ScheduleManager />);
        await act(async () => { await user.click(pastRuns()); });
        expect(pastRuns()).toHaveAttribute('aria-expanded', 'true');
        const id = pastRuns().getAttribute('aria-controls');
        expect(id).toBeTruthy();
        expect(document.getElementById(id!)).toHaveClass('schedule-results');

        await act(async () => { await user.click(pastRuns()); });
        expect(pastRuns()).toHaveAttribute('aria-expanded', 'false');
        expect(pastRuns()).not.toHaveAttribute('aria-controls');

        pastRuns().focus();
        await act(async () => { await user.keyboard('{Enter}'); });
        expect(pastRuns()).toHaveAttribute('aria-expanded', 'true');
    });

    it('leaves the card itself out of the tab order', () => {
        const { container } = render(<ScheduleManager />);
        const card = container.querySelector('.schedule-card');
        expect(card).not.toBeNull();
        expect(card).not.toHaveAttribute('tabindex');
    });

    it('does not toggle when an action button inside the card is clicked', async () => {
        vi.mocked(api.runScheduleNow).mockResolvedValue({ ...base, running: true });
        render(<ScheduleManager />);
        await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Run now/ })); });
        expect(pastRuns()).toHaveAttribute('aria-expanded', 'false');
    });

    it('still opens on a mouse click anywhere else on the card', async () => {
        const { container } = render(<ScheduleManager />);
        await act(async () => { fireEvent.click(container.querySelector('.schedule-card-prompt')!); });
        expect(pastRuns()).toHaveAttribute('aria-expanded', 'true');
    });
});
