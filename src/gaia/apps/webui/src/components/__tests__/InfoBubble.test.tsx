// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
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

    it('stays open after a mouse click, until the pointer leaves and it loses focus', () => {
        const icon = show();
        fireEvent.mouseEnter(icon);
        fireEvent.click(icon, { detail: 1 });
        fireEvent.mouseLeave(icon);
        expect(screen.getByRole('tooltip')).toBeInTheDocument();
        fireEvent.blur(icon);
        expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    });

    // A browser can deliver a click without ever focusing the button.
    const clickWithoutFocus = (icon: HTMLElement) => {
        fireEvent.pointerDown(icon);
        fireEvent.mouseEnter(icon);
        fireEvent.click(icon, { detail: 1 });
        fireEvent.mouseLeave(icon);
        expect(icon).not.toHaveFocus();
    };

    it('closes on an outside tap even if the icon never focused', () => {
        const icon = show();
        clickWithoutFocus(icon);
        expect(screen.getByRole('tooltip')).toBeVisible();
        fireEvent.pointerDown(document.body);
        expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    });

    it('keeps only the newly tapped tip and lets a second tap close it without focus', () => {
        const first = show();
        render(<InfoBubble label="Savings">Estimated cost</InfoBubble>);
        const second = screen.getByRole('button', { name: 'Savings' });
        clickWithoutFocus(first);
        clickWithoutFocus(second);
        expect(screen.getByRole('tooltip')).toHaveTextContent('Estimated cost');
        clickWithoutFocus(second);
        expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    });

    it('dismisses a tip opened without focus when the keyboard moves to another icon', () => {
        const first = show();
        render(<InfoBubble label="Savings">Estimated cost</InfoBubble>);
        clickWithoutFocus(first);
        act(() => screen.getByRole('button', { name: 'Savings' }).focus());
        expect(screen.getByRole('tooltip')).toHaveTextContent('Estimated cost');
    });

    it('keeps open help beside a visible icon when a phone turns sideways', () => {
        const icon = show();
        const rect = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect');
        try {
            vi.stubGlobal('innerWidth', 390);
            vi.stubGlobal('innerHeight', 844);
            rect.mockImplementation(function (this: HTMLElement) {
                if (this === icon) {
                    return window.innerWidth === 390
                        ? new DOMRect(140, 580, 24, 24)
                        : new DOMRect(560, 300, 24, 24);
                }
                return new DOMRect(0, 0, 280, 160);
            });

            tap(icon);
            const tip = screen.getByRole('tooltip');
            expect(parseFloat(tip.style.top)).toBeGreaterThan(390);
            vi.stubGlobal('innerWidth', 844);
            vi.stubGlobal('innerHeight', 390);
            fireEvent.resize(window);

            expect(tip).toBeVisible();
            expect(parseFloat(tip.style.top) + 160).toBeLessThanOrEqual(390);
            expect(parseFloat(tip.style.left) + 280).toBeLessThanOrEqual(844);
        } finally {
            rect.mockRestore();
            vi.unstubAllGlobals();
        }
    });

    it('opens for the keyboard, and Escape closes it', () => {
        const icon = show();
        act(() => icon.focus());
        expect(screen.getByRole('tooltip')).toBeInTheDocument();
        fireEvent.keyDown(icon, { key: 'Escape' });
        expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    });
});
