// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A goal that runs in the background shows how it ended without a manual refresh. */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryDashboard, GOAL_POLL_MS } from '../MemoryDashboard';
import * as memoryApi from '../../services/memoryApi';
import { PYTHON_MEMORY_STORE } from '../../test/memoryStore';

vi.mock('../../services/memoryApi');

const mockedApi = vi.mocked(memoryApi);

const REASON = 'Stopped: writing a file needs your approval, and no one was there to give it.';

const goal = (status: string, progress_notes = '') => ({
    id: 'g1', title: 'Rain word list', description: 'Ten words about rain.', status,
    source: 'user', mode_required: 'manual', approved_for_auto: true, priority: 'medium',
    progress_notes, created_at: '', updated_at: '', tasks: [],
});

function serve(status: string, notes = '') {
    mockedApi.listGoals.mockResolvedValue({ goals: [goal(status, notes)], total: 1 } as never);
    mockedApi.getGoalStats.mockResolvedValue({ goals: { [status]: 1 }, tasks: {} });
}

/** Let pending promises settle under fake timers. */
async function flush() {
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
}

beforeEach(() => {
    vi.resetAllMocks();
    vi.useFakeTimers({ shouldAdvanceTime: false });
    mockedApi.getMemoryStats.mockResolvedValue({
        knowledge: { total: 0, total_retrievals: 0, by_category: {}, by_context: {}, sensitive_count: 0, entity_count: 0, avg_confidence: 0, oldest: null, newest: null },
        conversations: { total_turns: 0, total_sessions: 0, first_session: null, last_session: null },
        tools: { total_calls: 0, unique_tools: 0, overall_success_rate: 0, total_errors: 0 },
        temporal: { upcoming_count: 0, overdue_count: 0 },
        db_size_bytes: 0,
    });
    mockedApi.getMemoryActivity.mockResolvedValue([]);
    mockedApi.getKnowledge.mockResolvedValue({ items: [], total: 0, offset: 0, limit: 200 });
    mockedApi.getToolSummary.mockResolvedValue([]);
    mockedApi.getMemoryConversations.mockResolvedValue([]);
    mockedApi.getUpcomingItems.mockResolvedValue([]);
    mockedApi.getEmbeddingCoverage.mockResolvedValue({ total_items: 0, with_embedding: 0, without_embedding: 0, coverage_pct: 0 });
    mockedApi.getEntities.mockResolvedValue([]);
    mockedApi.getMemorySettings.mockResolvedValue({ memory_enabled: true, mcp_memory_enabled: false, system_discovery_consent: false });
    mockedApi.getMemoryStore.mockResolvedValue(PYTHON_MEMORY_STORE);
});

afterEach(() => {
    vi.useRealTimers();
});

async function openGoals() {
    const view = render(<MemoryDashboard />);
    await flush();
    fireEvent.click(screen.getByRole('tab', { name: /Goals/ }));
    await flush();
    return view;
}

const row = () => screen.getByText('Rain word list').closest('.mem-goal-card') as HTMLElement;
const statPill = (label: string) =>
    screen.getAllByText(label).map(el => el.closest('.mem-goals-stat-pill')).find(Boolean) as HTMLElement;

describe('Goals page while a goal runs', () => {
    it('shows a queued goal as failed, with its reason and no Cancel, once the server says so', async () => {
        serve('queued');
        await openGoals();
        expect(within(row()).getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
        expect(within(statPill('queued')).getByText('1')).toBeInTheDocument();

        serve('failed', REASON);
        await act(async () => { await vi.advanceTimersByTimeAsync(GOAL_POLL_MS); });

        expect(within(row()).queryByRole('button', { name: 'Cancel' })).not.toBeInTheDocument();
        expect(within(row()).getByRole('button', { name: 'Try again' })).toBeInTheDocument();
        expect(within(statPill('failed')).getByText('1')).toBeInTheDocument();
        fireEvent.click(within(row()).getByRole('button', { expanded: false }));
        expect(within(row()).getByText(REASON)).toBeInTheDocument();
    });

    it('keeps the list on screen while it checks again', async () => {
        serve('in_progress');
        await openGoals();
        const calls = mockedApi.listGoals.mock.calls.length;
        await act(async () => { await vi.advanceTimersByTimeAsync(GOAL_POLL_MS); });
        expect(mockedApi.listGoals.mock.calls.length).toBeGreaterThan(calls);
        expect(screen.queryByText('Loading goals...')).not.toBeInTheDocument();
        expect(screen.getByText('Rain word list')).toBeInTheDocument();
    });

    it('stops checking once no goal is queued or running', async () => {
        serve('queued');
        await openGoals();
        serve('failed', REASON);
        await act(async () => { await vi.advanceTimersByTimeAsync(GOAL_POLL_MS); });
        const calls = mockedApi.listGoals.mock.calls.length;
        await act(async () => { await vi.advanceTimersByTimeAsync(GOAL_POLL_MS * 5); });
        expect(mockedApi.listGoals.mock.calls.length).toBe(calls);
    });

    it('does not check when nothing is running', async () => {
        serve('completed');
        await openGoals();
        const calls = mockedApi.listGoals.mock.calls.length;
        await act(async () => { await vi.advanceTimersByTimeAsync(GOAL_POLL_MS * 5); });
        expect(mockedApi.listGoals.mock.calls.length).toBe(calls);
    });

    it('stops checking when the page closes', async () => {
        serve('queued');
        const view = await openGoals();
        view.unmount();
        const calls = mockedApi.listGoals.mock.calls.length;
        await act(async () => { await vi.advanceTimersByTimeAsync(GOAL_POLL_MS * 5); });
        expect(mockedApi.listGoals.mock.calls.length).toBe(calls);
    });
});
