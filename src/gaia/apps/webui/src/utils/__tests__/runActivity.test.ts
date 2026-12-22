// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { nextActivity } from '../runActivity';

describe('nextActivity', () => {
    const first = nextActivity({}, { a: { elapsed_ms: 5_000, step: { kind: 'thinking' } }, b: { elapsed_ms: 100 } }, 10_000);

    it('anchors each turn to this device\'s clock', () => {
        expect(first.a).toEqual({ startedAt: 5_000, step: { kind: 'thinking' } });
        expect(first.b).toEqual({ startedAt: 9_900 });
    });

    it('is the same object when a poll says nothing new, whatever the request took', () => {
        const again = nextActivity(first, { a: { elapsed_ms: 6_300, step: { kind: 'thinking' } }, b: { elapsed_ms: 1_050 } }, 11_000);
        expect(again).toBe(first);
    });

    it('replaces only the chat that moved on', () => {
        const next = nextActivity(first, { a: { elapsed_ms: 6_000, step: { kind: 'writing' } }, b: { elapsed_ms: 1_100 } }, 11_000);
        expect(next.a.step).toEqual({ kind: 'writing' });
        expect(next.a.startedAt).toBe(5_000);
        expect(next.b).toBe(first.b);
    });

    it('restarts the clock for a new turn, and drops a finished one', () => {
        const next = nextActivity(first, { a: { elapsed_ms: 200 } }, 60_000);
        expect(next).toEqual({ a: { startedAt: 59_800 } });
    });
});
