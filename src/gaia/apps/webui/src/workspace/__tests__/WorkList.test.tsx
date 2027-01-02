// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { WorkList } from '../WorkParts';

vi.mock('../deskContext', () => ({ useDesk: () => ({}) }));

it('does not move Enter to a different action after paging through revisions', () => {
    vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame'] });
    try {
        render(<WorkList items={[20, 19]} page={1}>
            {id => <section key={id}><button>Open {id}</button><button>Save {id}</button></section>}
        </WorkList>);
        fireEvent.click(screen.getByRole('button', { name: 'Next' }));
        // A keyboard user reaches Save before the browser paints the new page.
        const save = screen.getByRole('button', { name: 'Save 19' });
        save.focus();
        act(() => vi.advanceTimersToNextFrame());
        expect(document.activeElement).toBe(save);
        fireEvent.click(screen.getByRole('button', { name: 'Previous' }));
        expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Open 20' }));
    } finally {
        vi.useRealTimers();
    }
});
