// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { stripIsolates } from '../../i18n/registry';
import { translator } from '../../i18n/useT';
import { automationArgsPhrase, automationRepeatPhrase, parseDays } from '../automationSchedule';

const phrase = (every: string, at: string, days: string, locale = 'en') =>
    automationArgsPhrase({ every, at, days }, translator(locale));

describe('an automation card schedule', () => {
    it('reads every weekday at 8am as one phrase, not "1d", "8am" and "mon-fri"', () => {
        expect(phrase('1d', '8am', 'mon-fri')).toBe('Weekdays at 8:00 AM');
    });

    it('words a daily run, an interval and an interval on some days', () => {
        expect(phrase('1d', '17:30', '')).toBe('Daily at 5:30 PM');
        expect(phrase('30m', '', '')).toBe('Every 30 minutes');
        expect(phrase('3h', '', 'mon-fri')).toBe('Every 3 hours on weekdays');
        expect(phrase('1d', '9am', 'mon,wed,fri')).toBe('Every Monday, Wednesday, Friday at 9:00 AM');
    });

    it('says it in the other languages too', () => {
        expect(stripIsolates(phrase('1d', '8am', 'mon-fri', 'pt-BR') ?? '')).toBe('Dias úteis às 8:00');
        expect(stripIsolates(phrase('1d', '8am', 'mon-fri', 'es-419') ?? '')).toBe('Días hábiles a las 8:00 a.m.');
        expect(stripIsolates(phrase('1d', '8am', 'mon-fri', 'ar') ?? '')).toContain('من الاثنين إلى الجمعة الساعة 8:00 ص');
    });

    it('words a one-time delay as plain words, not "2m"', () => {
        expect(phrase('', '2m', '')).toBe('in 2 minutes');
        expect(phrase('', 'in 1 hour', '')).toBe('in 1 hour');
        expect(phrase('', '1h 30m', '')).toBe('in 90 minutes');
        expect(phrase('', '2m', '', 'pt-BR')).toBe('em 2 minutos');
        expect(phrase('', 'tomorrow 9am', '')).toBeNull();
    });

    it('gives up on what it cannot read so the card shows the arguments as sent', () => {
        expect(phrase('2d', '8am', '')).toBeNull();
        expect(phrase('1d', 'tomorrow 9am', '')).toBeNull();
        expect(phrase('1d', '8am', 'fri-mon')).toBeNull();
        expect(phrase('', '9am', '')).toBeNull();
    });

    it('reads day lists and ranges', () => {
        expect(parseDays('mon-fri')).toEqual([0, 1, 2, 3, 4]);
        expect(parseDays('Sat,Sun')).toEqual([5, 6]);
        expect(parseDays('weekends')).toEqual([5, 6]);
        expect(parseDays('someday')).toBeNull();
    });
});

describe('a saved automation with days', () => {
    it('takes its time of day from its next run', () => {
        const next = new Date(2026, 11, 1, 8, 0).getTime() / 1000;
        expect(automationRepeatPhrase({ every_seconds: 86400, days: 'mon,tue,wed,thu,fri', next_at: next }, translator('en')))
            .toBe('Weekdays at 8:00 AM');
        expect(automationRepeatPhrase({ every_seconds: 7200, days: 'mon,tue,wed,thu,fri', next_at: next }, translator('en')))
            .toBe('Every 2 hours on weekdays');
    });

    it('names no time of day when its next run could not be read', () => {
        expect(automationRepeatPhrase({ every_seconds: 86400, days: 'mon,tue,wed,thu,fri', next_at: 0 }, translator('en')))
            .toBe('Every day on weekdays');
    });
});
