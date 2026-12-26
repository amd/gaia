// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Knowledge-browser row actions and the state they must keep current:
 * delete waits on its Undo, an edit refreshes the "% embedded"
 * indicator, a save the backend could not embed says so, and the tool stats
 * say memory tools are not counted. The layout contract pins the CSS that keeps
 * wide tables scrolling inside their own box instead of the whole panel.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryDashboard } from '../MemoryDashboard';
import * as memoryApi from '../../services/memoryApi';
import dashboardCss from '../MemoryDashboard.css?raw';
import { PYTHON_MEMORY_STORE } from '../../test/memoryStore';

vi.mock('../../services/memoryApi');

const mockedApi = vi.mocked(memoryApi);

const ENTRY = {
    id: 'k1', category: 'preference', content: 'Prefers dark mode', domain: null,
    source: 'user', confidence: 0.8, metadata: null, use_count: 0, context: 'work',
    sensitive: false, entity: null, created_at: '2026-10-01T10:00:00+00:00',
    updated_at: '2026-10-01T10:00:00+00:00', last_used: null, due_at: null,
    reminded_at: null, superseded_by: null,
};

const coverage = (pct: number) => ({
    total_items: 4, with_embedding: Math.round(pct / 25), without_embedding: 4 - Math.round(pct / 25), coverage_pct: pct,
});

beforeEach(() => {
    vi.resetAllMocks();
    mockedApi.getMemoryStats.mockResolvedValue({
        knowledge: { total: 1 }, conversations: {}, tools: { total_calls: 2, unique_tools: 1 },
    });
    mockedApi.getMemoryActivity.mockResolvedValue([]);
    mockedApi.getKnowledge.mockResolvedValue({ items: [ENTRY], total: 1, offset: 0, limit: 25 });
    mockedApi.getToolSummary.mockResolvedValue([
        { tool_name: 'write_file', total_calls: 2, success_count: 2, failure_count: 0, success_rate: 1, avg_duration_ms: 10, last_used: null, last_error: null },
    ]);
    mockedApi.getMemoryConversations.mockResolvedValue([]);
    mockedApi.getUpcomingItems.mockResolvedValue([]);
    mockedApi.getEmbeddingCoverage.mockResolvedValue(coverage(100));
    mockedApi.getEntities.mockResolvedValue([]);
    mockedApi.listGoals.mockResolvedValue({ goals: [], total: 0 });
    mockedApi.getGoalStats.mockResolvedValue({ goals: {}, tasks: {} });
    mockedApi.getMemoryStore.mockResolvedValue(PYTHON_MEMORY_STORE);
    mockedApi.getMemorySettings.mockResolvedValue({
        memory_enabled: true, mcp_memory_enabled: false, system_discovery_consent: false,
    });
    mockedApi.deleteKnowledge.mockResolvedValue({ status: 'deleted' });
});

async function renderTable() {
    render(<MemoryDashboard />);
    // Stats and the knowledge table live under Advanced.
    fireEvent.click(screen.getByRole('tab', { name: /Advanced/ }));
    const cell = await screen.findByText('Prefers dark mode', { selector: '.mem-content-cell *, .mem-content-cell' });
    return cell.closest('tr')!;
}

describe('MemoryDashboard knowledge rows', () => {
    it('takes a deleted memory off the table at once, and Undo puts it back untouched', async () => {
        const row = await renderTable();
        fireEvent.click(within(row).getByRole('button', { name: 'Delete memory' }));

        expect(screen.queryByRole('button', { name: 'Delete memory' })).toBeNull();
        expect(screen.getByRole('status')).toHaveTextContent('Deleted "Prefers dark mode".');
        fireEvent.click(screen.getByRole('button', { name: 'Undo' }));

        expect(screen.getByRole('button', { name: 'Delete memory' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull();
        // Leaving would send a delete still waiting.
        fireEvent.click(screen.getByRole('tab', { name: /Goals/ }));
        expect(mockedApi.deleteKnowledge).not.toHaveBeenCalled();
    });

    it('sends the delete when the tab is left, without the row coming back meanwhile', async () => {
        const row = await renderTable();
        let done: (r: { status: string }) => void = () => {};
        mockedApi.deleteKnowledge.mockReturnValue(new Promise((r) => { done = r; }));
        fireEvent.click(within(row).getByRole('button', { name: 'Delete memory' }));
        expect(mockedApi.deleteKnowledge).not.toHaveBeenCalled();

        fireEvent.click(screen.getByRole('tab', { name: /Goals/ }));
        expect(mockedApi.deleteKnowledge).toHaveBeenCalledWith('k1', { keepalive: false });
        fireEvent.click(screen.getByRole('tab', { name: /Advanced/ }));
        expect(screen.queryByRole('button', { name: 'Delete memory' })).toBeNull();
        done({ status: 'deleted' });
        await waitFor(() => expect(mockedApi.getKnowledge.mock.calls.length).toBeGreaterThan(1));
    });

    it('never names a deleted sensitive memory', async () => {
        mockedApi.getKnowledge.mockResolvedValue({ items: [{ ...ENTRY, content: 'Bank PIN hint 4321', sensitive: true }], total: 1, offset: 0, limit: 25 });
        render(<MemoryDashboard />);
        fireEvent.click(screen.getByRole('tab', { name: /Advanced/ }));
        fireEvent.click(await screen.findByRole('button', { name: 'Delete memory' }));
        expect(screen.getByRole('status')).toHaveTextContent('Deleted a sensitive memory.');
        expect(document.body.innerHTML).not.toContain('4321');
    });

    it('drops a deleted reminder from Upcoming and the entity filter', async () => {
        const user = userEvent.setup();
        const reminder = { ...ENTRY, id: 'k1', category: 'reminder', content: 'Dentist Thursday 3:30pm', entity: 'person:Dr. Okonkwo', due_at: '2026-10-08T15:30:00-07:00' };
        mockedApi.getKnowledge.mockResolvedValue({ items: [{ ...ENTRY, content: 'Prefers dark mode' }], total: 1, offset: 0, limit: 25 });
        mockedApi.getUpcomingItems.mockResolvedValueOnce([reminder]);
        mockedApi.getEntities.mockResolvedValueOnce([{ entity: 'person:Dr. Okonkwo', count: 1 }]);
        const row = await renderTable();
        expect(await screen.findByText('Dentist Thursday 3:30pm')).toBeInTheDocument();
        const upcomingCalls = mockedApi.getUpcomingItems.mock.calls.length;
        const entityCalls = mockedApi.getEntities.mock.calls.length;

        await user.click(within(row).getByRole('button', { name: 'Delete memory' }));
        // Leaving the tab settles the delete instead of waiting out its Undo.
        await user.click(screen.getByRole('tab', { name: /Goals/ }));
        await user.click(screen.getByRole('tab', { name: /Advanced/ }));

        await waitFor(() => expect(mockedApi.getUpcomingItems.mock.calls.length).toBeGreaterThan(upcomingCalls));
        expect(mockedApi.getEntities.mock.calls.length).toBeGreaterThan(entityCalls);
        await waitFor(() => expect(screen.queryByText('Dentist Thursday 3:30pm')).not.toBeInTheDocument());
    });

    it('refreshes the embedded indicator after an edit', async () => {
        const user = userEvent.setup();
        mockedApi.editKnowledge.mockResolvedValue({ status: 'updated', knowledge_id: 'k1', embedded: true });
        const row = await renderTable();
        expect(await screen.findByText('100% embedded')).toBeInTheDocument();

        mockedApi.getEmbeddingCoverage.mockResolvedValue(coverage(75));
        await user.click(within(row).getByTitle('Edit'));
        await user.click(screen.getByRole('button', { name: 'Update' }));

        expect(await screen.findByText('75% embedded')).toBeInTheDocument();
    });

    it('says when a saved memory could not be embedded', async () => {
        const user = userEvent.setup();
        mockedApi.editKnowledge.mockResolvedValue({
            status: 'updated', knowledge_id: 'k1', embedded: false,
            embed_error: 'Saved, but not embedded: run Maintenance > Rebuild Embeddings.',
        });
        const row = await renderTable();

        await user.click(within(row).getByTitle('Edit'));
        await user.click(screen.getByRole('button', { name: 'Update' }));

        expect(await screen.findByText(/Saved, but not embedded/)).toBeInTheDocument();
        expect(screen.queryByText('Memory updated')).not.toBeInTheDocument();
    });

    it('labels tool stats as excluding memory tools', async () => {
        await renderTable();
        await waitFor(() => expect(screen.getByText('excludes memory tools')).toBeInTheDocument());
        expect(screen.getByText(/excl\. memory/)).toBeInTheDocument();
    });
});

describe('MemoryDashboard layout contract', () => {
    const rule = (selector: string) => {
        const i = dashboardCss.indexOf(`${selector} {`);
        expect(i, `${selector} rule missing`).toBeGreaterThanOrEqual(0);
        return dashboardCss.slice(i, dashboardCss.indexOf('}', i));
    };

    it('sizes the body by the panel, not the window', () => {
        expect(rule('.memory-dashboard-body')).toMatch(/container-type:\s*inline-size/);
    });

    it('lets grid columns shrink so tables scroll in their own box', () => {
        expect(rule('.mem-two-col')).toMatch(/minmax\(0,\s*1fr\)/);
        expect(rule('.mem-two-col > *')).toMatch(/min-width:\s*0/);
        expect(rule('.mem-stat-cards')).toMatch(/minmax\(0,\s*1fr\)/);
    });

    it('pins row actions to the visible edge of the table, in either direction', () => {
        const css = rule('.mem-knowledge-table .mem-actions-cell');
        expect(css).toMatch(/position:\s*sticky/);
        expect(css).toMatch(/inset-inline-end:\s*0/);
    });
});

describe('MemoryDashboard tool-error rows', () => {
    const LESSON = { ...ENTRY, id: 'k2', category: 'error', source: 'error_auto', content: 'load_skill: No skill named note-taker' };

    it('labels a tool error as something GAIA learned, and keeps it out of About you', async () => {
        mockedApi.getKnowledge.mockResolvedValue({ items: [ENTRY, LESSON], total: 2, offset: 0, limit: 25 });
        render(<MemoryDashboard />);
        expect(await screen.findByText('Prefers dark mode')).toBeInTheDocument();
        expect(screen.queryByText('load_skill: No skill named note-taker')).not.toBeInTheDocument();

        fireEvent.click(screen.getByRole('tab', { name: /Advanced/ }));
        const cell = await screen.findByText('load_skill: No skill named note-taker', { selector: '.mem-content-cell *, .mem-content-cell' });
        expect(within(cell.closest('tr')!).getByText('Learned by GAIA')).toBeInTheDocument();
    });

    it('keeps the Error label for an error the user wrote, and in the category picker', async () => {
        const OWN = { ...LESSON, id: 'k3', source: 'user', content: 'The VPN drops on hotel wifi' };
        mockedApi.getKnowledge.mockResolvedValue({ items: [ENTRY, LESSON, OWN], total: 3, offset: 0, limit: 25 });
        render(<MemoryDashboard />);
        fireEvent.click(await screen.findByRole('tab', { name: /Advanced/ }));
        const cell = await screen.findByText('The VPN drops on hotel wifi', { selector: '.mem-content-cell *, .mem-content-cell' });
        const row = within(cell.closest('tr')!);
        expect(row.getByText('Error')).toBeInTheDocument();
        expect(row.queryByText('Learned by GAIA')).not.toBeInTheDocument();
        expect(screen.queryByRole('option', { name: 'Learned by GAIA' })).not.toBeInTheDocument();
    });
});
