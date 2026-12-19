// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { AgentActivity, type ActivityRow } from '../AgentActivity';
import { consolidateSteps, desktopProgress, stepsSummary } from '../../utils/agentActivity.core';
import { toolResultUpdates } from '../../utils/toolEvents';
import type { StreamEvent } from '../../types/stream';

const reads: ActivityRow[] = Array.from({ length: 7 }, (_, id) => ({
    id, timestamp: id, type: 'tool', label: 'Tool', tool: 'pc_app', active: false,
    success: true, result: 'ok', detail: JSON.stringify({ operation: 'controls', app: 'app:chrome', offset: id * 10 }),
}));

afterEach(() => { cleanup(); vi.useRealTimers(); });

it('reconstructs a completed grid selection after reload without guessing across failures', () => {
    const inspect = { ...reads[0], detail: 'app: Managed Chrome, operation: controls, query: Jan 24 to Jan 28' };
    const preview = { ...reads[1], detail: 'app: Managed Chrome, control: $58, cheapest price, Jan 24 to Jan 28 [0123456789ab], operation: click' };
    const confirm = { ...reads[2], detail: 'app: Managed Chrome, control: OK [0987654321ab], operation: click' };
    const rows = consolidateSteps([inspect, preview, confirm], false);
    expect(stepsSummary(rows.slice(0, 2))).toBe('Previewed dates');
    expect(stepsSummary(rows.slice(-1))).toBe('Applied dates');
    const failed = consolidateSteps([{ ...preview, success: false }, confirm], false);
    expect(stepsSummary(failed.slice(-1))).toBe('Clicked control');
    expect(confirm).not.toHaveProperty('desktopObservation');
});

it('uses the latest flight observation for a successful group and preserves failed rows', () => {
    const open = { ...reads[0], detail: 'operation: open, query: Google Flights' };
    const inspect = { ...reads[1], detail: 'operation: controls, app: Managed Chrome, query: Date grid' };
    const click = { ...reads[2], detail: JSON.stringify({ operation: 'click', app: 'app:managedchrome',
        control: 'Scroll right [0123456789ab]' }), result: JSON.stringify({ calendar: {
        lowest_first: ['$58, Jan 24 to Jan 28'] } }) };
    expect(stepsSummary([open, inspect])).toBe('Checked flights');
    expect(stepsSummary([open, inspect, click])).toBe('Checked the date grid');
    const openedGrid = { ...click, result: 'Done', detail: 'operation: click, app: Managed Chrome, control: Date grid' };
    const loading = { ...inspect, detail: 'operation: controls, app: Managed Chrome, query: calendar' };
    const recovered = [open, inspect, openedGrid, loading, inspect, click]
        .map((row, id) => ({ ...row, id }));
    expect(stepsSummary(consolidateSteps(recovered, false))).toBe('Checked the date grid');
    expect(stepsSummary(consolidateSteps([loading], false))).toBe('Inspected controls');
    const updates = toolResultUpdates({ type: 'tool_result', tool: 'pc_app', summary: 'Done',
        success: true, data: { calendar: { lowest_first: ['private'] } } } as StreamEvent);
    expect(JSON.stringify(updates)).not.toContain('private');
    expect(stepsSummary([{ ...click, ...updates }])).toBe('Checked the date grid');
    expect(desktopProgress([{ ...click, ...updates }], false)?.label).toBe('Comparing calendar prices');
    expect(stepsSummary([{ ...click, ...updates, desktopObservation: 'search',
        detail: 'app: app:managedchrome, control: OK [0123456789ab], operation: click' }])).toBe('Applied dates');
    expect(desktopProgress([click], false)?.label).toBe('Comparing calendar prices · Jan 24 – Jan 28 · $58');
    expect(stepsSummary([open, { ...click, success: false }])).toContain('failed');
    expect(stepsSummary([{ ...click, detail: 'operation: click, app: Slack, control: Date grid' }]))
        .toBe('Clicked control');
});

it('folds a live batch into one readable status and keeps details on demand', () => {
    render(<AgentActivity isActive steps={reads} />);
    expect(screen.getByRole('status').textContent).toContain('Chrome');
    expect(screen.queryByText('Inspected controls')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Chrome/ }));
    expect(screen.getAllByText('Inspected controls')).toHaveLength(7);
});

it('holds updates for reading but immediately surfaces a user interruption', () => {
    vi.useFakeTimers();
    const { rerender } = render(<AgentActivity isActive steps={reads} />);
    const priced = [...reads, { ...reads[0], id: 10, result: '$58, cheapest price, Jan 22 to Jan 28' }];
    rerender(<AgentActivity isActive steps={priced} />);
    act(() => vi.advanceTimersByTime(2200));
    expect(screen.getByRole('status').textContent).toContain('Chrome');
    act(() => vi.advanceTimersByTime(201));
    expect(screen.getByRole('status').textContent).toContain('Comparing calendar prices');
    rerender(<AgentActivity isActive steps={[...priced, { ...reads[0], id: 11, success: false,
        result: 'error: The user is active. Pause until they ask to resume.' }]} />);
    expect(screen.getByRole('status').textContent).toContain('paused');
});

it('distinguishes live flight work and waiting from completed price comparisons', () => {
    const live = { ...reads[0], active: true, success: undefined };
    expect(desktopProgress([{ ...live, detail: 'operation: open, query: Google Flights' }], false)?.label)
        .toBe('Opening Google Flights');
    const detail = 'operation: controls, app: Managed Chrome, query: Date grid';
    expect(desktopProgress([{ ...live, detail }], false)?.label).toBe('Checking flights');
    for (const data of [{ calendar_status: 'loading' }, { status: 'loading', app: 'app:managedchrome' }]) {
        const updates = toolResultUpdates({ type: 'tool_result', tool: 'pc_app', success: true, data } as StreamEvent);
        const row = { ...live, detail, ...updates };
        expect(desktopProgress([row], false)?.label).toBe('Waiting for prices');
        expect(stepsSummary([row])).toBe('Calendar prices still loading');
        expect(desktopProgress([row], true)?.label).toBe('Waiting for your permission');
    }
});
