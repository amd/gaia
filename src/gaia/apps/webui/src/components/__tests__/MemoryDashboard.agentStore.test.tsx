// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Native memory and goals remain available when a backend upgrades from the
 * legacy agent name. The reported capabilities determine which tools to show.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryDashboard } from '../MemoryDashboard';
import { ApiError } from '../../services/apiErrors';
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
    mockedApi.getGoalStoreHealth.mockResolvedValue({ error: null, damaged: false });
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

describe('Memory page on gaiacpp', () => {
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
        expect(document.querySelector('.mem-store-only')).toBeNull();

        fireEvent.click(screen.getByRole('tab', { name: /Advanced/ }));
        expect(await screen.findByRole('button', { name: 'Maintenance actions' })).toBeInTheDocument();
        expect(document.querySelector('.mem-store-only')).toBeNull();

        fireEvent.click(screen.getByRole('tab', { name: /Goals/ }));
        expect(document.querySelector('.mem-goals-tab')).toBeVisible();
        expect(document.querySelector('.mem-store-only')).toBeNull();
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

describe('Memory page with the legacy agent name', () => {
    it('runs goals too', async () => {
        mockedApi.getMemoryStore.mockResolvedValue(PYTHON_MEMORY_STORE);
        await open();

        expect(mockedApi.listGoals).toHaveBeenCalled();
        fireEvent.click(screen.getByRole('tab', { name: /Goals/ }));
        expect(document.querySelector('.mem-goals-tab')).toBeVisible();
        expect(document.querySelector('.mem-store-only')).toBeNull();
    });

    it('keeps the same memories if a backend starts reporting the native name', async () => {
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
        mockedApi.getMemoryStats.mockResolvedValue({ knowledge: { total: 2 } });
        await open();
        fireEvent.click(screen.getByRole('tab', { name: /Advanced/ }));
        return screen.findByRole('button', { name: 'Delete all' });
    }

    it('counts every saved memory, even outside the current page, and focuses Cancel', async () => {
        const remove = await openAdvanced();
        mockedApi.getMemoryStats.mockResolvedValue({ knowledge: { total: 217 } });
        fireEvent.click(remove);

        const sheet = await screen.findByRole('alertdialog');
        expect(sheet).toHaveAccessibleName('Delete all 217 memories and history?');
        expect(sheet).toHaveTextContent('Permanently wipe all knowledge entries');
        expect(sheet).toHaveTextContent('This cannot be undone.');
        const cancel = within(sheet).getByRole('button', { name: 'Cancel' });
        expect(cancel).toHaveFocus();
        fireEvent.click(cancel);

        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
        expect(mockedApi.clearAllMemory).not.toHaveBeenCalled();
        expect(screen.getByText('Sister Odalys lives in Trondheim')).toBeInTheDocument();
    });

    it.each([
        [1, 'Delete 1 memory and history?'],
        [0, 'Clear memory history?'],
    ] as const)('uses the count of %i and lets Escape cancel', async (total, title) => {
        const remove = await openAdvanced();
        mockedApi.getMemoryStats.mockResolvedValue({ knowledge: { total } });
        fireEvent.click(remove);
        expect(await screen.findByRole('alertdialog')).toHaveAccessibleName(title);
        fireEvent.keyDown(document, { key: 'Escape' });

        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
        expect(mockedApi.clearAllMemory).not.toHaveBeenCalled();
    });

    it.each(['Cancel', 'Escape'])('returns focus after a slow count and %s', async (action) => {
        const remove = await openAdvanced();
        const before = mockedApi.getMemoryStats.mock.calls.length;
        let finish!: () => void;
        mockedApi.getMemoryStats.mockImplementationOnce(() => new Promise(resolve => {
            finish = () => resolve({ knowledge: { total: 2 } });
        }));
        remove.focus();
        fireEvent.click(remove);
        await waitFor(() => expect(finish).toBeDefined());
        // A native disabled button loses focus in a browser, even though jsdom keeps it.
        expect(remove).toBeEnabled();
        expect(remove).toHaveAttribute('aria-disabled', 'true');
        expect(remove).toHaveFocus();
        fireEvent.click(remove);
        await act(async () => finish());
        expect(mockedApi.getMemoryStats).toHaveBeenCalledTimes(before + 1);

        const cancel = within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Cancel' });
        expect(cancel).toHaveFocus();
        if (action === 'Escape') fireEvent.keyDown(document, { key: 'Escape' });
        else fireEvent.click(cancel);
        expect(remove).toHaveFocus();
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
        expect(mockedApi.clearAllMemory).not.toHaveBeenCalled();
    });

    it('aborts a stalled count, restores the controls and allows a retry', async () => {
        const remove = await openAdvanced();
        const reinit = screen.getByRole('button', { name: 'Re-initialize' });
        let request: AbortSignal | undefined;
        mockedApi.getMemoryStats.mockImplementationOnce(signal => new Promise((_, reject) => {
            request = signal;
            signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
        }));
        vi.useFakeTimers();
        try {
            await act(async () => { fireEvent.click(remove); });
            expect(request?.aborted).toBe(false);
            expect(reinit).toBeDisabled();
            await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
            expect(request?.aborted).toBe(true);
            expect(screen.getByText(/Failed to load memory data/)).toBeInTheDocument();
            expect(reinit).toBeEnabled();
            expect(remove).not.toHaveAttribute('aria-disabled', 'true');
            expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
            expect(mockedApi.clearAllMemory).not.toHaveBeenCalled();
        } finally {
            vi.useRealTimers();
        }
        fireEvent.click(remove);
        expect(await screen.findByRole('alertdialog')).toHaveAccessibleName('Delete all 2 memories and history?');
    });

    it('refreshes the count after a pending row deletion has settled', async () => {
        const remove = await openAdvanced();
        let finish!: () => void;
        mockedApi.deleteKnowledge.mockImplementation(() => new Promise(resolve => {
            finish = () => resolve({ status: 'deleted' });
        }));
        fireEvent.click(screen.getAllByRole('button', { name: /Delete memory/ })[0]);
        fireEvent.click(remove);
        expect(remove).toHaveAttribute('aria-disabled', 'true');
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
        await waitFor(() => expect(mockedApi.deleteKnowledge).toHaveBeenCalledTimes(1));
        mockedApi.getMemoryStats.mockResolvedValue({ knowledge: { total: 1 } });
        await act(async () => finish());
        expect(await screen.findByRole('alertdialog')).toHaveAccessibleName('Delete 1 memory and history?');
        expect(mockedApi.clearAllMemory).not.toHaveBeenCalled();
    });

    it('does not ask for an irreversible deletion using a stale or missing count', async () => {
        const remove = await openAdvanced();
        mockedApi.getMemoryStats.mockRejectedValueOnce(new Error('offline'));
        fireEvent.click(remove);
        expect(await screen.findByText(/Failed to load memory data/)).toBeInTheDocument();
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
        expect(mockedApi.clearAllMemory).not.toHaveBeenCalled();
        fireEvent.click(remove);
        expect(await screen.findByRole('alertdialog')).toHaveAccessibleName('Delete all 2 memories and history?');
    });

    it('does not reopen a delayed confirmation after leaving Advanced', async () => {
        const remove = await openAdvanced();
        let finish!: () => void;
        mockedApi.getMemoryStats.mockImplementationOnce(() => new Promise(resolve => {
            finish = () => resolve({ knowledge: { total: 2 } });
        }));
        fireEvent.click(remove);
        await waitFor(() => expect(finish).toBeDefined());
        const request = mockedApi.getMemoryStats.mock.lastCall?.[0];
        fireEvent.click(screen.getByRole('tab', { name: /Profile setup/ }));
        expect(request?.aborted).toBe(true);
        await act(async () => finish());
        expect(screen.queryByText(/Failed to load memory data/)).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('tab', { name: /Advanced/ }));
        expect(await screen.findByRole('button', { name: 'Delete all' })).toBeEnabled();
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
        expect(mockedApi.clearAllMemory).not.toHaveBeenCalled();
    });

    function countChanged(count: unknown) {
        return new ApiError('Count changed', 409, 'Count changed', 'memory_count_changed', [], { current_count: count });
    }

    it('requires a fresh confirmation on every count change, including zero', async () => {
        const remove = await openAdvanced();
        mockedApi.getMemoryStats.mockResolvedValue({ knowledge: { total: 217 } });
        mockedApi.clearAllMemory
            .mockRejectedValueOnce(countChanged(218))
            .mockRejectedValueOnce(countChanged(0))
            .mockResolvedValueOnce({ knowledge: 0, tool_history: 3, conversations: 1 });
        fireEvent.click(remove);
        const initial = await screen.findByRole('alertdialog', { name: 'Delete all 217 memories and history?' });
        fireEvent.click(within(initial).getByRole('button', { name: 'Delete memories and history' }));

        const changed = await screen.findByRole('alertdialog', { name: 'Delete all 218 memories and history?' });
        expect(changed).toHaveTextContent('Nothing was deleted.');
        expect(within(changed).getByRole('button', { name: 'Cancel' })).toHaveFocus();
        expect(mockedApi.clearAllMemory.mock.calls).toEqual([[217]]);
        fireEvent.click(within(changed).getByRole('button', { name: 'Delete memories and history' }));

        const history = await screen.findByRole('alertdialog', { name: 'Clear memory history?' });
        expect(within(history).getByRole('button', { name: 'Cancel' })).toHaveFocus();
        expect(mockedApi.clearAllMemory.mock.calls).toEqual([[217], [218]]);
        fireEvent.click(within(history).getByRole('button', { name: 'Clear history' }));

        await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument());
        expect(mockedApi.clearAllMemory.mock.calls).toEqual([[217], [218], [0]]);
    });

    it('can cancel a changed count and return to Delete all without retrying', async () => {
        const remove = await openAdvanced();
        mockedApi.clearAllMemory.mockRejectedValueOnce(countChanged(1));
        remove.focus();
        fireEvent.click(remove);
        fireEvent.click(await screen.findByRole('button', { name: 'Delete memories and history' }));
        await screen.findByRole('alertdialog', { name: 'Delete 1 memory and history?' });
        fireEvent.keyDown(document, { key: 'Escape' });
        expect(remove).toHaveFocus();
        expect(mockedApi.clearAllMemory.mock.calls).toEqual([[2]]);
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    });

    it('stops on a malformed conflict instead of offering an unsafe count', async () => {
        mockedApi.clearAllMemory.mockRejectedValueOnce(countChanged(-1));
        fireEvent.click(await openAdvanced());
        fireEvent.click(await screen.findByRole('button', { name: 'Delete memories and history' }));
        expect(await screen.findByText(/Couldn't clear memory/)).toBeInTheDocument();
        expect(mockedApi.clearAllMemory.mock.calls).toEqual([[2]]);
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    });

    it('clears once when the named destructive action is chosen', async () => {
        mockedApi.clearAllMemory.mockResolvedValue({ knowledge: 2, tool_history: 3, conversations: 1 });
        fireEvent.click(await openAdvanced());

        const confirm = within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Delete memories and history' });
        expect(confirm).toHaveClass('btn-danger');
        fireEvent.click(confirm);

        await waitFor(() => expect(mockedApi.clearAllMemory.mock.calls).toEqual([[2]]));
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
