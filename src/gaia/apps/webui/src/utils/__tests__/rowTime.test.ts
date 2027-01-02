// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it, vi } from 'vitest';
import { tEn } from '../../i18n/translator';
import type { Session } from '../../types';
import { sameTitleTimes, shortAgo } from '../rowTime';

const NOW = new Date(2026, 8, 29, 12);
const chat = (id: string, title: string, at: Date) => ({ id, title, updated_at: at.toISOString() }) as Session;
const ago = (ms: number) => shortAgo(new Date(NOW.getTime() - ms).toISOString(), NOW.getTime(), tEn);

describe('shortAgo', () => {
    it('counts in the largest unit that fits', () => {
        expect(ago(20_000)).toBe('now');
        expect(ago(6 * 60_000)).toMatch(/^6 min/);
        expect(ago(3 * 3_600_000)).toMatch(/^3 hr/);
        expect(ago(50 * 3_600_000)).toBe('2 days ago');
    });
    it('says "now" for a clock that runs ahead, and nothing for a time it cannot read', () => {
        expect(ago(-60_000)).toBe('now');
        expect(shortAgo('soon', NOW.getTime(), tEn)).toBe('');
    });
});

describe('sameTitleTimes', () => {
    const times = (...chats: Session[]) => sameTitleTimes(chats, NOW, tEn);
    it('leaves a chat with its own title alone', () => {
        expect(times(chat('a', 'Budget', NOW), chat('b', 'Trail map', NOW)).size).toBe(0);
    });
    it('shares formatters across a long list and stops once the times differ', () => {
        const chats = Array.from({ length: 120 }, (_, i) =>
            chat(String(i), 'Daily review ' + (i % 6), new Date(NOW.getTime() - i * 60_000)));
        const formatter = vi.spyOn(Intl, 'DateTimeFormat');
        try {
            const labels = times(...chats);
            expect(new Set(labels.values()).size).toBe(chats.length);
            expect(formatter).toHaveBeenCalledTimes(1);
        } finally {
            formatter.mockRestore();
        }
    });
    it('gives twins the time today and the date before', () => {
        const m = times(chat('a', 'Weekly report', new Date(2026, 8, 29, 9, 5)), chat('b', 'weekly report ', new Date(2026, 8, 22, 9, 5)));
        expect(m.get('a')).toMatch(/9:05/);
        expect(m.get('b')).toMatch(/22/);
        expect(m.get('b')).not.toMatch(/9:05/);
    });
    it('adds detail until twins differ', () => {
        const day = times(chat('a', 'R', new Date(2026, 8, 22, 9, 5)), chat('b', 'R', new Date(2026, 8, 22, 14, 5)));
        expect(day.get('a')).not.toBe(day.get('b'));
        const minute = times(chat('a', 'R', new Date(2026, 8, 29, 9, 5, 1)), chat('b', 'R', new Date(2026, 8, 29, 9, 5, 40)));
        expect(minute.get('a')).not.toBe(minute.get('b'));
    });
});
