// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Both agents share one memory, so the Memory page is the same whichever is
 * selected. Only goals stay with the Python agent, which runs them.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryDashboard } from '../MemoryDashboard';
import * as memoryApi from '../../services/memoryApi';
import { useChatStore } from '../../stores/chatStore';
import { NATIVE_MEMORY_STORE, PYTHON_MEMORY_STORE } from '../../test/memoryStore';

vi.mock('../../services/memoryApi');

const mockedApi = vi.mocked(memoryApi);

function memoryRow(over: Record<string, unknown>) {
    return {
        id: 'n', category: 'fact', content: '', domain: null, source: 'tool', confidence: 0.7,
        use_count: 0, last_used: null, due_at: null, context: 'global', sensitive: false, entity: null,
        created_at: '2026-11-20T10:00:00+00:00', updated_at: '2026-11-20T10:00:00+00:00', ...over,
    };
}

const ODALYS = memoryRow({ id: 'n1', content: 'Sister Odalys lives in Trondheim' });
const STANDUP = memoryRow({ id: 'n2', category: 'reminder', content: 'Stand-up moves to nine', due_at: '2099-12-01T09:00:00+00:00' });

beforeEach(() => {
    vi.resetAllMocks();
    useChatStore.setState({ settingsSection: null });
    let items = [ODALYS, STANDUP];
    mockedApi.getMemoryStore.mockResolvedValue(NATIVE_MEMORY_STORE);
    mockedApi.getKnowledge.mockImplementation(async () => ({ items, total: items.length, offset: 0, limit: 200 }));
    mockedApi.getMemorySettings.mockResolvedValue({ memory_enabled: true, mcp_memory_enabled: false, system_discovery_consent: false });
    mockedApi.deleteKnowledge.mockImplementation(async (id: string) => {
        items = items.filter((i) => i.id !== id);
        return { status: 'deleted' };
    });
    mockedApi.editKnowledge.mockResolvedValue({ status: 'updated', knowledge_id: 'n1' });
    mockedApi.createKnowledge.mockResolvedValue({ status: 'created', knowledge_id: 'n9' });
    mockedApi.getMemoryStats.mockResolvedValue(null);
    mockedApi.getMemoryActivity.mockResolvedValue([]);
    mockedApi.getToolSummary.mockResolvedValue([]);
    mockedApi.getMemoryConversations.mockResolvedValue([]);
    mockedApi.getUpcomingItems.mockResolvedValue([]);
    mockedApi.getEmbeddingCoverage.mockResolvedValue({ total_items: 0, with_embedding: 0, without_embedding: 0, coverage_pct: 0 });
    mockedApi.getEntities.mockResolvedValue([]);
    mockedApi.listGoals.mockResolvedValue({ goals: [], total: 0 });
    mockedApi.getGoalStats.mockResolvedValue({ goals: {}, tasks: {} });
});

const row = (text: string) => screen.getByText(text).closest('li') as HTMLElement;

async function open() {
    render(<MemoryDashboard />);
    await screen.findByText('Sister Odalys lives in Trondheim');
}

describe('Memory page with gaiacpp selected', () => {
    it('shows the one shared memory with no line about separate memories', async () => {
        await open();

        expect(screen.queryByText(/separate memory/)).not.toBeInTheDocument();
        expect(screen.queryByText(/doesn't keep due dates|doesn't record where/)).not.toBeInTheDocument();
        expect(within(row('Stand-up moves to nine')).getByText(/Due /)).toBeInTheDocument();
        expect(within(row('Sister Odalys lives in Trondheim')).getByText(/You asked GAIA to remember this/)).toBeInTheDocument();
        expect(within(screen.getByRole('combobox', { name: 'Kind' })).getByRole('option', { name: 'Reminder' })).toBeInTheDocument();

        fireEvent.click(within(row('Stand-up moves to nine')).getByRole('button', { name: /Edit/ }));
        expect(screen.getByLabelText('When to remind you')).toBeInTheDocument();
    });

    it('keeps Profile setup, Advanced and Goals on Fast and light', async () => {
        await open();
        expect(mockedApi.getMemoryActivity).toHaveBeenCalled();

        fireEvent.click(screen.getByRole('tab', { name: /Profile setup/ }));
        expect(screen.getByRole('button', { name: /Start Scan/i })).toBeInTheDocument();
        expect(screen.queryByText(/isn't available while Fast and light/)).not.toBeInTheDocument();

        fireEvent.click(screen.getByRole('tab', { name: /Advanced/ }));
        expect(await screen.findByRole('button', { name: 'Maintenance actions' })).toBeInTheDocument();
        expect(screen.queryByText(/aren't available while Fast and light/)).not.toBeInTheDocument();

        fireEvent.click(screen.getByRole('tab', { name: /Goals/ }));
        expect(screen.queryByText("Goals work on Full-featured's memory and aren't available while Fast and light is your agent.")).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: /New goal/i })).toBeInTheDocument();
        expect(mockedApi.listGoals).toHaveBeenCalled();
        expect(mockedApi.getGoalStats).toHaveBeenCalled();
    });

    it('restores a forgotten reminder with its due date', async () => {
        await open();

        fireEvent.click(within(row('Stand-up moves to nine')).getByRole('button', { name: /Forget/ }));
        await waitFor(() => expect(mockedApi.deleteKnowledge).toHaveBeenCalledWith('n2'));
        fireEvent.click(await screen.findByRole('button', { name: /Undo/ }));
        await waitFor(() => expect(mockedApi.createKnowledge).toHaveBeenCalledTimes(1));
        expect(mockedApi.createKnowledge.mock.calls[0][0]).toMatchObject({
            content: 'Stand-up moves to nine', category: 'reminder', due_at: '2099-12-01T09:00:00+00:00',
        });
    });
});

describe('Memory page with the Python agent selected', () => {
    it('runs goals too', async () => {
        mockedApi.getMemoryStore.mockResolvedValue(PYTHON_MEMORY_STORE);
        await open();

        expect(mockedApi.listGoals).toHaveBeenCalled();
        fireEvent.click(screen.getByRole('tab', { name: /Goals/ }));
        expect(screen.queryByText(/aren't available while Fast and light/)).not.toBeInTheDocument();
    });

    it('keeps the same memories after the agent changes in Settings', async () => {
        mockedApi.getMemoryStore.mockResolvedValue(PYTHON_MEMORY_STORE);
        await open();

        act(() => useChatStore.getState().openSettings('model'));
        mockedApi.getMemoryStore.mockResolvedValue(NATIVE_MEMORY_STORE);
        act(() => useChatStore.setState({ settingsSection: null }));

        await waitFor(() => expect(mockedApi.getMemoryStore).toHaveBeenCalledTimes(2));
        expect(await screen.findByText('Sister Odalys lives in Trondheim')).toBeInTheDocument();
        expect(screen.queryByText(/separate memory/)).not.toBeInTheDocument();
        expect(mockedApi.listGoals).toHaveBeenCalledTimes(2);
    });
});

describe('Memory page when it cannot tell whose memory this is', () => {
    it('shows the error and reads no memory at all', async () => {
        mockedApi.getMemoryStore.mockRejectedValue(new Error('Memory store is locked by another process'));
        render(<MemoryDashboard />);

        expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't tell which agent's memory to show: Memory store is locked by another process");
        expect(screen.queryByRole('heading', { name: 'What GAIA knows about you' })).not.toBeInTheDocument();
        expect(mockedApi.getKnowledge).not.toHaveBeenCalled();
        expect(mockedApi.getMemoryStats).not.toHaveBeenCalled();

        mockedApi.getMemoryStore.mockResolvedValue(NATIVE_MEMORY_STORE);
        fireEvent.click(screen.getByRole('button', { name: /Retry/ }));
        expect(await screen.findByText('Sister Odalys lives in Trondheim')).toBeInTheDocument();
    });
});

describe('Delete all confirmation', () => {
    async function openAdvanced() {
        await open();
        fireEvent.click(screen.getByRole('tab', { name: /Advanced/ }));
        fireEvent.click(await screen.findByRole('button', { name: 'Delete all' }));
    }

    it('asks in the shared dialog and Cancel leaves every memory', async () => {
        mockedApi.clearAllMemory.mockResolvedValue({ knowledge: 2, tool_history: 3, conversations: 1 });
        await openAdvanced();

        const sheet = screen.getByRole('alertdialog');
        expect(sheet).toHaveTextContent('Delete all memories');
        expect(sheet).toHaveTextContent('Permanently wipe all knowledge entries');
        fireEvent.click(within(sheet).getByRole('button', { name: 'Cancel' }));

        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
        expect(mockedApi.clearAllMemory).not.toHaveBeenCalled();
        expect(screen.getByText('Sister Odalys lives in Trondheim')).toBeInTheDocument();
    });

    it('Escape cancels the same way', async () => {
        mockedApi.clearAllMemory.mockResolvedValue({ knowledge: 2, tool_history: 3, conversations: 1 });
        await openAdvanced();

        fireEvent.keyDown(document, { key: 'Escape' });

        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
        expect(mockedApi.clearAllMemory).not.toHaveBeenCalled();
    });

    it('Yes, delete all clears the memory', async () => {
        mockedApi.clearAllMemory.mockResolvedValue({ knowledge: 2, tool_history: 3, conversations: 1 });
        await openAdvanced();

        fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Yes, delete all' }));

        await waitFor(() => expect(mockedApi.clearAllMemory).toHaveBeenCalledTimes(1));
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    });
});

describe('Re-initialize confirmation', () => {
    async function openReinit() {
        await open();
        fireEvent.click(screen.getByRole('tab', { name: /Advanced/ }));
        fireEvent.click(await screen.findByRole('button', { name: 'Re-initialize' }));
    }

    const reinitialized = { system_context: { stored: 1 }, cleared: { knowledge: 2, tool_history: 0, conversations: 0 } };

    it('asks in the shared dialog and Cancel leaves everything', async () => {
        mockedApi.reinitializeMemory.mockResolvedValue(reinitialized);
        await openReinit();

        const sheet = screen.getByRole('alertdialog');
        expect(sheet).toHaveTextContent('Re-initialize memory');
        expect(sheet).toHaveTextContent('Wipe all memories, conversations, and tool logs');
        fireEvent.click(within(sheet).getByRole('button', { name: 'Cancel' }));

        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
        expect(mockedApi.reinitializeMemory).not.toHaveBeenCalled();
    });

    it('Escape cancels the same way', async () => {
        mockedApi.reinitializeMemory.mockResolvedValue(reinitialized);
        await openReinit();

        fireEvent.keyDown(document, { key: 'Escape' });

        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
        expect(mockedApi.reinitializeMemory).not.toHaveBeenCalled();
    });

    it('Yes, re-initialize runs it', async () => {
        mockedApi.reinitializeMemory.mockResolvedValue(reinitialized);
        await openReinit();

        fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Yes, re-initialize' }));

        await waitFor(() => expect(mockedApi.reinitializeMemory).toHaveBeenCalledTimes(1));
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    });
});
