// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A memory that couldn't be read must never look like an empty one. */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { MemoryDashboard } from '../MemoryDashboard';
import * as memoryApi from '../../services/memoryApi';
import { PYTHON_MEMORY_STORE } from '../../test/memoryStore';

vi.mock('../../services/memoryApi');
const mockedApi = vi.mocked(memoryApi);

beforeEach(() => {
    vi.resetAllMocks();
    mockedApi.getMemoryStore.mockResolvedValue(PYTHON_MEMORY_STORE);
    mockedApi.getMemorySettings.mockResolvedValue({ memory_enabled: true, mcp_memory_enabled: false, system_discovery_consent: false });
    mockedApi.getMemoryStats.mockResolvedValue({ knowledge: { total: 7 }, conversations: {}, tools: {} });
    mockedApi.getKnowledge.mockResolvedValue({ items: [], total: 0, offset: 0, limit: 15 });
    mockedApi.getMemoryActivity.mockResolvedValue([]);
    mockedApi.getToolSummary.mockResolvedValue([]);
    mockedApi.getMemoryConversations.mockResolvedValue([]);
    mockedApi.getUpcomingItems.mockResolvedValue([]);
    mockedApi.getEntities.mockResolvedValue([]);
    mockedApi.listGoals.mockResolvedValue({ goals: [], total: 0 });
    mockedApi.getGoalStats.mockResolvedValue({ goals: {}, tasks: {} });
});

const openAdvanced = () => {
    render(<MemoryDashboard />);
    fireEvent.click(screen.getByRole('tab', { name: /Advanced/ }));
};

it('shows one error with Retry instead of an empty memory, and recovers', async () => {
    mockedApi.getMemoryStats.mockRejectedValue(new Error('locked'));
    mockedApi.getKnowledge.mockRejectedValue(new Error('locked'));
    openAdvanced();

    expect(await screen.findByText(/Failed to load memory data/)).toBeInTheDocument();
    expect(screen.getAllByRole('alert')).toHaveLength(1);
    expect(screen.queryByText('No memories stored yet')).toBeNull();
    expect(document.querySelector('.mem-stat-cards')).toBeNull();

    mockedApi.getMemoryStats.mockResolvedValue({ knowledge: { total: 7 }, conversations: {}, tools: {} });
    mockedApi.getKnowledge.mockResolvedValue({ items: [], total: 0, offset: 0, limit: 15 });
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(document.querySelector('.mem-stat-value')).toHaveTextContent('7'));
    expect(screen.queryByRole('alert')).toBeNull();
});

it('does not call memory off when only its settings could not be read', async () => {
    mockedApi.getMemorySettings.mockRejectedValue(new Error('locked'));
    openAdvanced();

    expect(await screen.findByRole('alert')).toHaveTextContent('Failed to load memory data');
    expect(screen.queryByText(/Memory is off/)).toBeNull();
});

it('keeps the memories on screen when only one panel failed, and never calls that panel empty', async () => {
    mockedApi.getToolSummary.mockRejectedValue(new Error('locked'));
    openAdvanced();

    expect(await screen.findByRole('alert')).toHaveTextContent('Failed to load memory data');
    expect(document.querySelector('.mem-stat-value')).toHaveTextContent('7');
    expect(screen.queryByText('No tool calls recorded yet')).toBeNull();
    expect(screen.getByText("Couldn't load")).toBeInTheDocument();
});
