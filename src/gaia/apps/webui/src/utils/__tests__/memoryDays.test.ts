// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The Memory page counts local calendar days, as the backend and the chat do. */

import { afterEach, describe, expect, it, vi } from 'vitest';
import { tEn } from '../../i18n/translator';
import { relativeDay, todayCount } from '../memoryFormat.core';

const day = (date: string, knowledge_added: number) => ({ date, knowledge_added, conversations: 0, tool_calls: 0, errors: 0 });

function at(tz: string, now: string) {
    vi.stubEnv('TZ', tz);
    vi.useFakeTimers({ toFake: ['Date'], now: new Date(now) });
}

afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllEnvs();
});

describe('todayCount', () => {
    it.each([
        ['America/Edmonton', '2026-10-16T19:30:00-06:00'],
        ['Asia/Tokyo', '2026-10-16T07:30:00+09:00'],
    ])('counts the local day in %s while UTC is on another', (tz, now) => {
        at(tz, now);
        expect(todayCount([day('2026-10-15', 1), day('2026-10-16', 4), day('2026-10-17', 9)])).toBe(4);
    });
});

describe('relativeDay', () => {
    it('calls last night yesterday, even an hour ago', () => {
        at('America/Edmonton', '2026-10-16T00:30:00-06:00');
        expect(relativeDay('2026-10-15T23:30:00-06:00', tEn)).toEqual({ ref: 'mem.day.yesterday' });
    });

    it('shows the time on a same-day row, so a newest-first list reads as one', () => {
        at('America/Edmonton', '2026-10-16T19:30:00-06:00');
        expect(relativeDay('2026-10-16T14:14:00-06:00', tEn)).toEqual({ ref: 'mem.day.todayAt', params: { time: expect.stringMatching(/^2:14.PM$/) } });
    });

    it.each([
        ['23-hour', '2026-03-09T00:10:00-06:00', '2026-03-08T00:05:00-07:00'],
        ['25-hour', '2026-11-02T00:10:00-07:00', '2026-11-01T00:05:00-06:00'],
    ])('counts a %s day as one', (_name, now, then) => {
        at('America/Edmonton', now);
        expect(relativeDay(then, tEn)).toEqual({ ref: 'mem.day.yesterday' });
    });
});
