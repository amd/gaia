// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { openFileInApp, openFileOrFolder } from '../../services/api';
import { getOutputs } from '../../services/sessionPanelApi';
import type { OutputItem, SessionOutputs } from '../../types/sessionPanel';
import type { TurnChanges } from '../../types/changes';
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

it('opens a linked folder through the matching output, never by leaf name', async () => {
    const canonical = '/private/tmp/club/May.csv';
    const alias = '/tmp/club/May.csv';
    const result = live({ path: '/other/club/May.csv' });
    result.items.push({ ...result.items[0], path: canonical, aliases: [alias] });
    vi.mocked(getOutputs).mockResolvedValue(result);
    render(<SavedFiles session="board" files={[alias]} />);
    fireEvent.click(open());
    await waitFor(() => expect(openFileInApp).toHaveBeenCalledWith(canonical, 'board'));
    fireEvent.click(screen.getByRole('button', { name: /Show in folder/ }));
    await waitFor(() => expect(openFileOrFolder).toHaveBeenCalledWith(canonical, true, 'board'));
});

const changed = (extra: Partial<TurnChanges> = {}): TurnChanges => ({
    session_id: 'board', message_id: 12, turn_id: 'changed', restored_at: null,
    started_at: '2026-01-01 09:00:00', finished_at: '2026-01-01 09:01:00', incomplete: true,
    files: [{ path, change: 'created', tool: 'bash_execute' }],
    untracked: [{ kind: 'shell', detail: 'weekly.py', paths: [path, other] }],
    ...extra,
});

it('puts command results beside the answer, marking only the unverified copy', async () => {
    render(<SavedFiles session="board" files={[]} turn={changed()} />);
    expect(getOutputs).not.toHaveBeenCalled();
    expect(screen.queryByText(/Another app may/i)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '2 files' }));
    expect(screen.getAllByText(/Another app may/i)).toHaveLength(1);
    const buttons = screen.getAllByRole('button', { name: /Open current file ·/ });
    // Even if an older direct write wins the session-wide list, warn about this observation.
    vi.mocked(getOutputs).mockResolvedValue(live({ path: other, message_id: 2 }));
    fireEvent.click(buttons[1]);
    const confirm = await screen.findByRole('button', { name: 'Open current file' });
    expect(openFileInApp).not.toHaveBeenCalled();
    fireEvent.click(confirm);
    await waitFor(() => expect(openFileInApp).toHaveBeenCalledWith(other, 'board'));
    expect(screen.getByText(/Another app may/i)).toBeInTheDocument();
});

it('deduplicates command observations and leaves out deleted, pending and unrelated paths', () => {
    const turn = changed({
        files: [{ path, change: 'deleted', tool: 'bash_execute' }],
        untracked: [
            { kind: 'shell', detail: 'weekly.py', paths: [path, other, 'C:/Operations/JUNE.PPTX', 'C:/Ops/setup.exe'] },
            { kind: 'other', detail: '', paths: ['C:/Ops/Not a command.docx'] },
        ],
    });
    const { rerender } = render(<SavedFiles session="board" files={[]} turn={turn} />);
    expect(open()).toHaveAttribute('title', other);
    expect(screen.getByText(/Another app may/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /files$/ })).toBeNull();
    rerender(<SavedFiles session="board" files={[]} turn={{ ...turn, finished_at: null }} />);
    expect(screen.queryAllByRole('button')).toHaveLength(0);
    rerender(<SavedFiles session="other" files={[]} turn={turn} />);
    expect(screen.queryAllByRole('button')).toHaveLength(0);
    rerender(<SavedFiles session="board" files={[other]} turn={turn} />);
    expect(open()).toHaveAttribute('title', other);
    expect(screen.queryByText(/Another app may/i)).toBeNull();
});

it('leaves text, media and runnable files to their existing controls', () => {
    const { container } = render(<SavedFiles session="board" files={['note.md', 'chart.png', 'sound.mp3', 'app.exe', 'index.html']} />);
    expect(container).toBeEmptyDOMElement();
    expect(getOutputs).not.toHaveBeenCalled();
});

it('counts a linked summary and its observed target as one confirmed result', () => {
    const name = '/tmp/club/May.csv';
    const real = '/private/tmp/club/May.csv';
    const turn = changed({
        aliases: { [name]: real },
        files: [{ path: real, change: 'created', tool: 'bash_execute' }],
        untracked: [{ kind: 'shell', detail: 'weekly.py', paths: [real] }],
    });
    render(<SavedFiles session="board" files={[name]} turn={turn} />);
    expect(open()).toHaveAttribute('title', name);
    expect(screen.queryByText(/Another app may/i)).toBeNull();
    expect(screen.queryByRole('button', { name: /files$/ })).toBeNull();
});

it('keeps only a page of 1,001 exports mounted and finds the last by folder or name', () => {
    const exports = Array.from({ length: 1000 }, (_, i) => 'C:/Café ' + i + '/April.csv');
    const turn = changed({
        files: [{ path, change: 'created', tool: 'run_shell_command' }],
        untracked: [{ kind: 'shell', detail: 'export.py', paths: exports }],
    });
    const { container } = render(<SavedFiles session="board" files={[]} turn={turn} />);
    const stack = screen.getByRole('button', { name: '1,001 files' });
    expect(container.querySelectorAll('.saved-sheet')).toHaveLength(1);
    fireEvent.click(stack);
    expect(container.querySelectorAll('.saved-sheet')).toHaveLength(9);
    expect(screen.getAllByText(/Another app may/i)).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(screen.getByTitle(exports[8])).toHaveAccessibleDescription(/Another app may/i);
    const search = screen.getByRole('searchbox');
    fireEvent.change(search, { target: { value: 'cafe 999 april' } });
    const last = screen.getByTitle(exports[999]);
    expect(screen.getByText('1 file')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Next' })).toBeNull();
    expect(last).toHaveAccessibleDescription(/Another app may/i);
    expect(container.querySelectorAll('.saved-sheet')).toHaveLength(2);
    fireEvent.keyDown(last, { key: 'Escape' });
    expect(stack).toHaveFocus();
    expect(container.querySelectorAll('.saved-sheet')).toHaveLength(1);
    expect(getOutputs).not.toHaveBeenCalled();
});

it('keeps file order and folder identity with a keyboard route back from a long stack', async () => {
    const rows = [path, other, ...Array.from({ length: 28 }, (_, i) => 'C:/Team/' + i + '.xlsx')];
    render(<SavedFiles session="board" files={rows} />);
    expect(screen.getAllByText('June.pptx')).toHaveLength(1);
    const stack = screen.getByRole('button', { name: '30 files' });
    fireEvent.click(stack);
    const readPage = () => screen.getAllByRole('button', { name: /Open current file/ });
    const ordered = readPage().map(el => el.title);
    const next = screen.getByRole('button', { name: 'Next' });
    for (let i = 1; i < 4; i++) {
        fireEvent.click(next);
        const page = readPage();
        expect(page[0].title).toBe(rows[0]);
        ordered.push(...page.slice(1).map(el => el.title));
    }
    expect(ordered).toEqual(rows);
    expect(next).toHaveAttribute('aria-disabled', 'true');
    for (let i = 1; i < 4; i++) fireEvent.click(screen.getByRole('button', { name: 'Previous' }));
    const items = readPage();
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
