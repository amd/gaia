// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { openFileInApp, openFileOrFolder } from '../../services/api';
import { getOutputs } from '../../services/sessionPanelApi';
import type { OutputItem, SessionOutputs } from '../../types/sessionPanel';
import { SavedFiles } from '../SavedFiles';

vi.mock('../../services/api', () => ({ openFileInApp: vi.fn(), openFileOrFolder: vi.fn() }));
vi.mock('../../services/sessionPanelApi', () => ({ getOutputs: vi.fn() }));

const path = 'C:/Board/June.pptx';
const other = 'C:/Operations/June.pptx';
function live(overrides: Partial<OutputItem> = {}): SessionOutputs {
    return { session_id: 'board', items: [{
        id: 'turn-file', path, kind: 'export', name: 'June.pptx', created_at: null, detail: null, message_id: 12,
        state: 'present', change: null, openable: true, revealable: true, ...overrides,
    }] };
}
const open = () => screen.getByRole('button', { name: /Open current file ·/ });
afterEach(() => vi.resetAllMocks());

it('leaves text, media and runnable files to their existing controls', () => {
    const { container } = render(<SavedFiles session="board" files={['note.md', 'chart.png', 'sound.mp3', 'app.exe', 'index.html']} />);
    expect(container).toBeEmptyDOMElement();
    expect(getOutputs).not.toHaveBeenCalled();
});

it('keeps file order and folder identity with a keyboard route back from a long stack', async () => {
    const rows = [path, other, ...Array.from({ length: 28 }, (_, i) => 'C:/Team/' + i + '.xlsx')];
    render(<SavedFiles session="board" files={rows} />);
    expect(screen.getAllByText('June.pptx')).toHaveLength(1);
    const stack = screen.getByRole('button', { name: '30 files' });
    fireEvent.click(stack);
    const items = screen.getAllByRole('button', { name: /Open current file/ });
    expect(items.map(el => el.title)).toEqual(rows);
    expect(getOutputs).not.toHaveBeenCalled();
    vi.mocked(getOutputs).mockResolvedValue(live({ path: other }));
    fireEvent.click(items[1]);
    await waitFor(() => expect(openFileInApp).toHaveBeenCalledWith(other, 'board'));
    fireEvent.keyDown(items[1], { key: 'Escape' });
    expect(stack).toHaveFocus();
    expect(screen.getAllByText('June.pptx')).toHaveLength(1);
});

it('rechecks before opening or revealing and never auto-opens an observed replacement', async () => {
    render(<SavedFiles session="board" files={[path]} />);
    vi.mocked(getOutputs)
        .mockResolvedValueOnce(live({ state: 'undone' }))
        .mockResolvedValueOnce(live({ path: other }))
        .mockResolvedValueOnce(live({ observed_only: true }))
        .mockResolvedValue(live({ path: 'c:\\Board\\June.pptx' }));
    fireEvent.click(open());
    expect(await screen.findByText(/change was undone/i)).toBeInTheDocument();
    fireEvent.click(open());
    expect(await screen.findByText(/current file couldn/i)).toBeInTheDocument();
    fireEvent.click(open());
    expect(await screen.findByText(/Another app may/i)).toBeInTheDocument();
    expect(openFileInApp).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /Show in folder/ }));
    await waitFor(() => expect(openFileOrFolder).toHaveBeenCalledWith('c:\\Board\\June.pptx', true, 'board'));
    expect(getOutputs).toHaveBeenCalledTimes(4);
});

it('distinguishes same-name files even when the closest folders are identical', () => {
    const summary = 'Board/Final/Briefing.pptx';
    render(<SavedFiles session="board" files={['C:/Product/' + summary, 'C:/Finance/' + summary]} />);
    fireEvent.click(screen.getByRole('button', { name: '2 files' }));
    expect(screen.getByText('Product / Board / Final')).toBeInTheDocument();
    expect(screen.getByText('Finance / Board / Final')).toBeInTheDocument();
});

it('only confirms the exact observed file while it is still there', async () => {
    const first = live({ observed_only: true, id: 'first' });
    const next = live({ observed_only: true, id: 'second', created_at: '2026-01-01 10:00:00' });
    const latest = live({ observed_only: true, id: 'second', created_at: '2026-01-01 11:00:00' });
    vi.mocked(getOutputs)
        .mockResolvedValueOnce(first).mockResolvedValueOnce(live({ state: 'gone' }))
        .mockResolvedValueOnce(next).mockResolvedValueOnce(next)
        .mockResolvedValueOnce(latest).mockResolvedValueOnce(latest)
        .mockResolvedValueOnce(first).mockResolvedValueOnce(live());
    render(<SavedFiles session="board" files={[path]} />);
    const confirm = () => screen.getByRole('button', { name: 'Open current file' });
    const click = async (button: HTMLElement) => act(async () => { fireEvent.click(button); });
    await click(open());
    await click(confirm());
    expect(screen.getByText(/current file couldn/i)).toBeInTheDocument();
    await click(open());
    await click(open());
    await click(confirm()); // A different observation arrived while confirming.
    expect(openFileInApp).not.toHaveBeenCalled();
    await click(confirm());
    expect(openFileInApp).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/Another app may/i)).toBeNull();
    await click(open());
    expect(screen.getByText(/Another app may/i)).toBeInTheDocument();
    await click(open());
    expect(screen.queryByText(/Another app may/i)).toBeNull();
    expect(openFileInApp).toHaveBeenCalledTimes(2);
});

it('cancels a slow open when leaving the answer and ignores repeat clicks', async () => {
    let finish!: (value: SessionOutputs) => void;
    vi.mocked(getOutputs).mockReturnValue(new Promise(resolve => { finish = resolve; }));
    const { unmount } = render(<SavedFiles session="board" files={[path]} />);
    fireEvent.click(open());
    fireEvent.click(open());
    expect(getOutputs).toHaveBeenCalledTimes(1);
    unmount();
    await act(async () => finish(live()));
    expect(openFileInApp).not.toHaveBeenCalled();
});
