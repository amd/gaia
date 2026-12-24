// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useTweened } from '../motion';

describe('useTweened', () => {
    let frames: FrameRequestCallback[] = [];

    beforeEach(() => {
        frames = [];
        vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => frames.push(cb));
        vi.stubGlobal('cancelAnimationFrame', () => {});
    });
    afterEach(() => vi.unstubAllGlobals());

    const frame = (now: number) => act(() => frames.splice(0).forEach((cb) => cb(now)));

    it('stays between the old and new value when a frame began before the change', () => {
        const { result, rerender } = renderHook(({ value }) => useTweened(value, 150), { initialProps: { value: 10 } });
        frame(0);
        frame(150);
        rerender({ value: 20 });
        const began = performance.now() - 500;
        const seen = [0, 50, 100].map((ms) => {
            frame(began + ms);
            return result.current;
        });
        expect(Math.min(...seen)).toBeGreaterThanOrEqual(10);
        expect(Math.max(...seen)).toBeLessThan(20);
        frame(began + 150);
        expect(result.current).toBe(20);
    });
});
