// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { InfoBubble } from '../InfoBubble';

describe('InfoBubble', () => {
    const show = () => {
        render(<InfoBubble label="Speed">Median per day</InfoBubble>);
        return screen.getByRole('button', { name: 'Speed' });
    };
    /** What a browser sends for one tap. */
    const tap = (icon: HTMLElement) => {
        fireEvent.pointerDown(icon);
        fireEvent.mouseEnter(icon);
        act(() => icon.focus());
        fireEvent.click(icon, { detail: 1 });
    };

    it('opens on the first tap and closes on the second', () => {
        const icon = show();
        tap(icon);
        expect(screen.getByRole('tooltip')).toHaveTextContent('Median per day');
        tap(icon);
        expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    });

    it('opens for the keyboard, and Enter closes it', () => {
        const icon = show();
        act(() => icon.focus());
        expect(screen.getByRole('tooltip')).toBeInTheDocument();
        fireEvent.click(icon, { detail: 0 });
        expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    });
});
