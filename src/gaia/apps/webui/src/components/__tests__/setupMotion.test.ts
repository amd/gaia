// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, renderHook } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { useTweened } from '../setup/motion';

afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

it('keeps agent download totals in range when a frame predates selection', () => {
    let frame: FrameRequestCallback;
    vi.stubGlobal('requestAnimationFrame', (fn: FrameRequestCallback) => { frame = fn; return 1; });
    vi.stubGlobal('cancelAnimationFrame', vi.fn());
    const now = vi.spyOn(performance, 'now').mockReturnValue(6000);
    const { result, rerender } = renderHook((gb: number) => useTweened(gb), { initialProps: 0.3 });
    rerender(0.307);
    now.mockReturnValue(6050);
    act(() => frame(20));
    expect(result.current).toBeGreaterThan(0.3);
    expect(result.current).toBeLessThan(0.307);
    now.mockReturnValue(6150);
    act(() => frame(120));
    expect(result.current).toBe(0.307);
});
