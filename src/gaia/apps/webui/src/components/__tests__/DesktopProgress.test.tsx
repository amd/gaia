// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { AgentActivity, type ActivityRow } from '../AgentActivity';

const reads: ActivityRow[] = Array.from({ length: 7 }, (_, id) => ({
    id, timestamp: id, type: 'tool', label: 'Tool', tool: 'pc_app', active: false,
    success: true, result: 'ok', detail: JSON.stringify({ operation: 'controls', app: 'app:chrome', offset: id * 10 }),
}));

afterEach(() => { cleanup(); vi.useRealTimers(); });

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
