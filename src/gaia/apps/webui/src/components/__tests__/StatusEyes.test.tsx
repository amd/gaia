// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { GaiaEyes } from '../GaiaEyes';
import { StatusEyes } from '../StatusEyes';

let reduced = false;
let visibility: DocumentVisibilityState = 'visible';
let seen: ((visible: boolean) => void)[] = [];

beforeEach(() => {
    vi.useFakeTimers();
    reduced = false;
    visibility = 'visible';
    seen = [];
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: reduced && query.includes('reduce'), media: query, addEventListener() {}, removeEventListener() {} }));
    vi.stubGlobal('IntersectionObserver', class {
        constructor(cb: (entries: { isIntersecting: boolean }[]) => void) { seen.push((visible) => cb([{ isIntersecting: visible }])); }
        observe() {}
        disconnect() {}
    });
    vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility);
});
afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

const eyes = () => document.querySelector<HTMLElement>('.status-eyes')!;
const picture = () => eyes().style.getPropertyValue('mask-position');

/** How many pictures are shown over `ms`. */
function changes(ms: number): number {
    const set = vi.spyOn(eyes().style, 'setProperty');
    vi.advanceTimersByTime(ms);
    const n = set.mock.calls.filter(([name]) => name === 'mask-position').length;
    set.mockRestore();
    return n;
}

describe('StatusEyes', () => {
    it.each(['think', 'read', 'tool'] as const)('plays %s for as long as it is on screen, waking only for a new picture', (what) => {
        render(<StatusEyes act={what} />);
        const n = changes(10_000);
        expect(n).toBeGreaterThan(40);
        // 40 frames a second would be 400.
        expect(n).toBeLessThan(260);
    });

    it('does nothing in a hidden window or out of view, and goes on after', () => {
        render(<StatusEyes act="tool" />);
        visibility = 'hidden';
        document.dispatchEvent(new Event('visibilitychange'));
        expect(changes(5_000)).toBe(0);
        expect(vi.getTimerCount()).toBe(0);
        visibility = 'visible';
        document.dispatchEvent(new Event('visibilitychange'));
        expect(changes(2_000)).toBeGreaterThan(0);

        seen.forEach((show) => show(false));
        expect(changes(5_000)).toBe(0);
        expect(eyes()).not.toHaveAttribute('data-playing');
        seen.forEach((show) => show(true));
        expect(changes(2_000)).toBeGreaterThan(0);
    });

    it('smiles once, then says so', () => {
        const done = vi.fn();
        render(<StatusEyes act="happy" onDone={done} />);
        expect(done).not.toHaveBeenCalled();
        act(() => { vi.advanceTimersByTime(3_000); });
        expect(done).toHaveBeenCalledTimes(1);
        expect(vi.getTimerCount()).toBe(0);
    });

    it('holds a still pose under reduced motion, and skips the smile', () => {
        reduced = true;
        const done = vi.fn();
        const { rerender } = render(<StatusEyes act="read" onDone={done} />);
        expect(picture()).not.toBe('');
        expect(changes(5_000)).toBe(0);
        expect(done).not.toHaveBeenCalled();
        rerender(<StatusEyes act="happy" onDone={done} />);
        expect(done).toHaveBeenCalledTimes(1);
    });

    it('sleeps without a timer', () => {
        render(<StatusEyes act="sleepy" />);
        expect(picture()).not.toBe('');
        expect(vi.getTimerCount()).toBe(0);
    });

    it('leaves the pair in the chat on its stage', () => {
        render(<><GaiaEyes phase="think" /><StatusEyes act="read" /><StatusEyes act="tool" /></>);
        expect(document.querySelector('.gaia-eyes')).not.toHaveAttribute('data-offstage');
        expect(document.querySelectorAll('.status-eyes')).toHaveLength(2);
    });

    it('is decoration for a screen reader', () => {
        render(<StatusEyes act="think" />);
        expect(eyes()).toHaveAttribute('aria-hidden', 'true');
    });
});
