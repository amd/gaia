// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useRef } from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Popover } from '../Popover';
import motionCss from '../../styles/motion.css?raw';

function Harness({ placement }: { placement?: 'above' | 'below' }) {
    const anchor = useRef<HTMLButtonElement>(null);
    return (
        <div>
            <button ref={anchor} type="button">Anchor</button>
            <Popover open onClose={() => {}} anchor={anchor} label="Menu" placement={placement}>
                <button type="button">Item</button>
            </Popover>
        </div>
    );
}

function layout(anchorTop: number, anchorBottom: number, menuHeight: number) {
    vi.spyOn(HTMLButtonElement.prototype, 'getBoundingClientRect').mockReturnValue(
        { top: anchorTop, bottom: anchorBottom } as DOMRect,
    );
    vi.spyOn(HTMLDivElement.prototype, 'scrollHeight', 'get').mockReturnValue(menuHeight);
}

beforeEach(() => {
    vi.stubGlobal('innerHeight', 960);
});

afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

describe('Popover placement', () => {
    it('tracks a button that moves before the first frame and stops tracking on close', () => {
        let frame: FrameRequestCallback;
        vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frame = cb; return 9; });
        const cancel = vi.fn();
        vi.stubGlobal('cancelAnimationFrame', cancel);
        vi.stubGlobal('ResizeObserver', undefined);
        layout(700, 730, 300);
        const { unmount } = render(<Harness />);
        const menu = screen.getByRole('dialog', { name: 'Menu' });
        expect(menu).toHaveClass('popover-above');

        vi.mocked(HTMLButtonElement.prototype.getBoundingClientRect).mockReturnValue(
            { top: 80, bottom: 110 } as DOMRect,
        );
        act(() => frame(16));
        expect(menu).toHaveClass('popover-below');
        expect(menu.style.getPropertyValue('--popover-room')).toBe('836px');
        unmount();
        expect(cancel).toHaveBeenCalledWith(9);
    });

    it('opens above when the menu fits there', () => {
        layout(700, 730, 300);
        render(<Harness />);
        const menu = screen.getByRole('dialog', { name: 'Menu' });
        expect(menu).toHaveClass('popover-above');
        expect(menu.style.getPropertyValue('--popover-room')).toBe('686px');
    });

    it('flips below when there is not enough room above', () => {
        layout(250, 280, 400);
        render(<Harness />);
        const menu = screen.getByRole('dialog', { name: 'Menu' });
        expect(menu).toHaveClass('popover-below');
        expect(menu.style.getPropertyValue('--popover-room')).toBe('666px');
    });

    it('stays put and caps its height when neither side has more room', () => {
        layout(500, 530, 800);
        render(<Harness />);
        const menu = screen.getByRole('dialog', { name: 'Menu' });
        expect(menu).toHaveClass('popover-above');
        expect(menu.style.getPropertyValue('--popover-room')).toBe('486px');
    });

    it('measures its room to the end of an ancestor that clips it, not past it to the window', () => {
        layout(250, 280, 900);
        vi.spyOn(HTMLDivElement.prototype, 'getBoundingClientRect').mockReturnValue({ top: 40, bottom: 700 } as DOMRect);
        const anchorRef = { current: null as HTMLButtonElement | null };
        render(
            <div style={{ overflow: 'hidden' }}>
                <button ref={anchorRef} type="button">Anchor</button>
                <Popover open onClose={() => {}} anchor={anchorRef} label="Menu">
                    <button type="button">Item</button>
                </Popover>
            </div>,
        );
        const menu = screen.getByRole('dialog', { name: 'Menu' });
        expect(menu).toHaveClass('popover-below');
        // 700 - 280 - 14, where the window alone would allow 666.
        expect(menu.style.getPropertyValue('--popover-room')).toBe('406px');
    });

    it('re-measures when its content arrives after opening', async () => {
        vi.spyOn(HTMLButtonElement.prototype, 'getBoundingClientRect').mockReturnValue(
            { top: 250, bottom: 280 } as DOMRect,
        );
        const height = vi.spyOn(HTMLDivElement.prototype, 'scrollHeight', 'get').mockReturnValue(40);
        const anchorRef = { current: null as HTMLButtonElement | null };
        const view = (items: number) => (
            <div>
                <button ref={anchorRef} type="button">Anchor</button>
                <Popover open onClose={() => {}} anchor={anchorRef} label="Menu">
                    {Array.from({ length: items }, (_, i) => <button key={i} type="button">Model {i}</button>)}
                </Popover>
            </div>
        );
        const { rerender } = render(view(1));
        expect(screen.getByRole('dialog', { name: 'Menu' })).toHaveClass('popover-above');

        height.mockReturnValue(400);
        rerender(view(12));
        await waitFor(() => expect(screen.getByRole('dialog', { name: 'Menu' })).toHaveClass('popover-below'));
    });

    it('flips above when asked for below but the space is above', () => {
        layout(800, 830, 300);
        render(<Harness placement="below" />);
        expect(screen.getByRole('dialog', { name: 'Menu' })).toHaveClass('popover-above');
    });

    it('adds a caller class without dropping its placement classes', () => {
        layout(700, 730, 300);
        const anchorRef = { current: null as HTMLButtonElement | null };
        render(
            <div>
                <button ref={anchorRef} type="button">Anchor</button>
                <Popover open onClose={() => {}} anchor={anchorRef} label="Menu" align="end" className="model-menu">
                    <button type="button">Item</button>
                </Popover>
            </div>,
        );
        expect(screen.getByRole('dialog', { name: 'Menu' })).toHaveClass('popover', 'popover-above', 'popover-end', 'model-menu');
    });
});

describe('Popover sideways shift', () => {
    function place(naturalLeft: { value: number }, width = 358, dir = 'ltr') {
        vi.stubGlobal('innerWidth', 390);
        vi.spyOn(HTMLButtonElement.prototype, 'getBoundingClientRect').mockReturnValue(
            { top: 700, bottom: 730 } as DOMRect,
        );
        vi.spyOn(HTMLDivElement.prototype, 'scrollHeight', 'get').mockReturnValue(300);
        vi.spyOn(HTMLElement.prototype, 'offsetParent', 'get').mockReturnValue(document.body);
        vi.spyOn(HTMLElement.prototype, 'offsetLeft', 'get').mockImplementation(() => naturalLeft.value);
        vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(width);
        document.documentElement.dir = dir;
    }

    afterEach(() => { document.documentElement.dir = ''; });

    it.each(['ltr', 'rtl'])('keeps a phone-width menu inside the gutter during its opening animation (%s)', (dir) => {
        const natural = { value: dir === 'rtl' ? 64 : -28 };
        place(natural, 358, dir);
        render(<Harness />);
        const menu = screen.getByRole('dialog', { name: 'Menu' });
        // jsdom doesn't play animations. Apply the actual keyframes' transforms to the menu.
        const frames = motionCss.split('@keyframes popoverIn {')[1].split('\n}')[0];
        const transforms = Array.from(frames.matchAll(/transform:\s*([^;]+);/g), match => match[1]);
        expect(transforms).toHaveLength(2);
        expect(frames).not.toMatch(/\btranslate\s*:/);
        for (const transform of transforms) {
            menu.style.transform = transform;
            const left = natural.value + Number.parseFloat(menu.style.translate || '0');
            expect(left).toBeGreaterThanOrEqual(14);
            expect(left + menu.offsetWidth).toBeLessThanOrEqual(window.innerWidth - 14);
        }
    });

    it.each(['ltr', 'rtl'])('fits the chat as a side pane opens and closes without resizing the window (%s)', (dir) => {
        const natural = { value: dir === 'rtl' ? 420 : 140 };
        place(natural, 440, dir);
        vi.stubGlobal('innerWidth', 1000);
        const observed = new Set<Element>();
        let resize: () => void;
        vi.stubGlobal('ResizeObserver', class {
            constructor(callback: () => void) { resize = callback; }
            observe(target: Element) { observed.add(target); }
            disconnect() { observed.clear(); }
        });
        const bounds = dir === 'rtl' ? { left: 0, right: 740 } : { left: 260, right: 1000 };
        vi.spyOn(HTMLDivElement.prototype, 'getBoundingClientRect').mockImplementation(
            () => ({ ...bounds, top: 0, bottom: 960 }) as DOMRect,
        );
        // jsdom has no layout. Model a 440px menu responding to its CSS width limit.
        vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function (this: HTMLElement) {
            return Math.min(440, parseFloat(this.style.getPropertyValue('--popover-span')) || 440);
        });
        const { container, unmount } = render(<div style={{ overflowX: 'hidden' }}><Harness /></div>);
        const menu = screen.getByRole('dialog', { name: 'Menu' });
        expect(observed.has(container.firstElementChild!)).toBe(true);
        expect(menu.offsetWidth).toBe(440);
        act(() => {
            if (dir === 'rtl') bounds.left = 360;
            else bounds.right = 640;
            resize();
        });
        const left = natural.value + parseFloat(menu.style.translate || '0');
        expect(left).toBe(bounds.left + 14);
        expect(left + menu.offsetWidth).toBe(bounds.right - 14);

        act(() => {
            if (dir === 'rtl') bounds.left = 0;
            else bounds.right = 1000;
            resize();
        });
        expect(menu.offsetWidth).toBe(440);
        unmount();
        expect(observed.size).toBe(0);
    });

    it('measures from the shift on screen when it re-places before React commits one', () => {
        const natural = { value: 64 };
        place(natural);
        render(<Harness />);
        const menu = screen.getByRole('dialog', { name: 'Menu' });
        expect(menu.style.translate).toBe('-46px');

        natural.value = 100;
        act(() => {
            window.dispatchEvent(new Event('resize'));
            window.dispatchEvent(new Event('resize'));
        });
        expect(menu.style.translate).toBe('-82px');
    });

    it('keeps its shift when the painted box still carries the old one', () => {
        const natural = { value: 64 };
        place(natural);
        // A running transition paints the previous shift, whatever the inline style says.
        vi.spyOn(HTMLDivElement.prototype, 'getBoundingClientRect').mockReturnValue({ left: 18, right: 376 } as DOMRect);
        render(<Harness />);
        const menu = screen.getByRole('dialog', { name: 'Menu' });
        act(() => { window.dispatchEvent(new Event('resize')); });
        expect(menu.style.translate).toBe('-46px');
    });

    it.each(['ltr', 'rtl'])('pulls a box past either window edge inside the gutter (%s)', (dir) => {
        const natural = { value: -40 };
        place(natural, 200, dir);
        render(<Harness />);
        const menu = screen.getByRole('dialog', { name: 'Menu' });
        expect(menu.style.translate).toBe('54px');

        natural.value = 300;
        act(() => { window.dispatchEvent(new Event('resize')); });
        expect(menu.style.translate).toBe('-124px');
    });

    it.each([['ltr', 14], ['rtl', -24]])('pins a box wider than the window to its inline start (%s)', (dir, left) => {
        const natural = { value: 0 };
        place(natural, 400, dir);
        render(<Harness />);
        expect(screen.getByRole('dialog', { name: 'Menu' }).style.translate).toBe(`${left}px`);
    });
});
