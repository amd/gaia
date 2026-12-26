// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { UndoBar } from '../../components/UndoBar';
import { holdUndo, resetUndo } from '../undoStore';

beforeEach(() => { resetUndo(); vi.useFakeTimers(); });
afterEach(() => { resetUndo(); vi.useRealTimers(); });

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

describe('the Undo clock', () => {
    it('pauses while the bar has focus, so a chat removal waits', async () => {
        const onCommit = vi.fn();
        render(<UndoBar />);
        act(() => holdUndo({ message: { key: 'undo.grantsRemoved' }, onUndo: vi.fn(), onCommit }));
        fireEvent.focus(screen.getByRole('button', { name: 'Undo' }));
        await advance(20_000);
        expect(onCommit).not.toHaveBeenCalled();
    });

    it('keeps running with focus or hover when pauseOnInteract is false', async () => {
        const onCommit = vi.fn();
        render(<UndoBar />);
        act(() => holdUndo({ message: { key: 'undo.grantsRemoved' }, onUndo: vi.fn(), onCommit, pauseOnInteract: false }));
        const undo = screen.getByRole('button', { name: 'Undo' });
        fireEvent.focus(undo);
        fireEvent.mouseEnter(undo.parentElement!);
        await advance(5100);
        expect(onCommit).toHaveBeenCalledExactlyOnceWith('expired');
    });
});
