// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Profiler } from 'react';
import { render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';

import { openLayerCount } from '../../../hooks/useEscapeToClose';
import { ConfirmSheet } from '../ConfirmSheet';

it('focuses Cancel before a destructive confirmation can be painted, including a corrected count', () => {
    // Record focus at the commit, before a later effect could make an unfocused dialog look safe.
    const focus: (Element | null)[] = [];
    const layers: number[] = [];
    const initial = openLayerCount();
    const sheet = (count: number) => (
        <Profiler id="confirmation" onRender={() => {
            focus.push(document.activeElement);
            layers.push(openLayerCount());
        }}>
            <ConfirmSheet
                key={count}
                title={`Delete ${count} memories?`}
                confirmLabel="Delete"
                cancelLabel="Cancel"
                danger
                onConfirm={vi.fn()}
                onCancel={vi.fn()}
            />
        </Profiler>
    );
    const { rerender } = render(sheet(217));
    expect(layers[0]).toBe(initial + 1);
    expect(focus[0]).toBe(screen.getByRole('button', { name: 'Cancel' }));
    screen.getByRole('button', { name: 'Delete' }).focus();
    focus.length = 0;
    layers.length = 0;
    rerender(sheet(218));
    expect(layers[0]).toBe(initial + 1);
    expect(focus[0]).toBe(screen.getByRole('button', { name: 'Cancel' }));
});

it.each([false, true])('returns focus to the re-enabled opener unless focus moved elsewhere (moved: %s)', async (moved) => {
    const view = (open: boolean, busy: boolean) => (
        <>
            <button type="button" disabled={busy}>Change setting</button>
            <button type="button">Other action</button>
            {open && (
                <ConfirmSheet
                    title="Change setting?"
                    confirmLabel="Confirm"
                    cancelLabel="Cancel"
                    onConfirm={vi.fn()}
                    onCancel={vi.fn()}
                    busy={busy}
                />
            )}
        </>
    );
    const { rerender } = render(view(false, false));
    const opener = screen.getByRole('button', { name: 'Change setting' });
    opener.focus();
    rerender(view(true, false));
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus();
    rerender(view(true, true));
    expect(opener).toBeDisabled();
    rerender(view(false, false));
    const other = screen.getByRole('button', { name: 'Other action' });
    if (moved) other.focus();
    await Promise.resolve();
    expect(moved ? other : opener).toHaveFocus();
});
