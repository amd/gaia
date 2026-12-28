// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { nextActivity, runStart } from '../runActivity';

describe('nextActivity', () => {
    const first = nextActivity({}, { a: { elapsed_ms: 5_000, step: { kind: 'thinking' } }, b: { elapsed_ms: 100 } }, 10_000);

    it('anchors each turn to this device\'s clock', () => {
        expect(first.a).toEqual({ startedAt: 5_000, step: { kind: 'thinking' } });
        expect(first.b).toEqual({ startedAt: 9_900 });
    });

    it('is the same object when a poll says nothing new, whatever the request took', () => {
        const again = nextActivity(first, { a: { elapsed_ms: 6_300, step: { kind: 'thinking' } }, b: { elapsed_ms: 1_350 } }, 11_000, 11_400);
        expect(again).toBe(first);
    });

    it('replaces only the chat that moved on', () => {
        const next = nextActivity(first, { a: { elapsed_ms: 6_000, step: { kind: 'writing' } }, b: { elapsed_ms: 1_100 } }, 11_000);
        expect(next.a.step).toEqual({ kind: 'writing' });
        expect(next.a.startedAt).toBe(5_000);
        expect(next.b).toBe(first.b);
    });

    it('corrects a start that a slow poll could only guess', () => {
        const slow = nextActivity({}, { a: { elapsed_ms: 4_000 } }, 1_000, 5_000);
        expect(slow.a.startedAt).toBe(-1_000);
        const quick = nextActivity(slow, { a: { elapsed_ms: 5_020 } }, 6_000, 6_040);
        expect(quick.a.startedAt).toBe(1_000);
    });

    it('restarts the clock for a new turn, and drops a finished one', () => {
        const next = nextActivity(first, { a: { elapsed_ms: 200 } }, 60_000);
        expect(next).toEqual({ a: { startedAt: 59_800 } });
    });
});

describe('runStart', () => {
    it('counts from the send, unless that send began an earlier turn', () => {
        expect(runStart(50_000, 51_500)).toBe(50_000);
        expect(runStart(10_000, 51_500)).toBe(51_500);
        expect(runStart(undefined, 51_500)).toBe(51_500);
        expect(runStart(50_000, undefined)).toBeUndefined();
    });
});
