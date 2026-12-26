// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** An automation's repeat, days and time of day as one plain phrase ("Weekdays at 8:00 AM"). */

import type { ScheduleDescription } from '../types';
import { dateLocale, type Translate } from '../i18n/useT';
import { DEFAULT_LOCALE } from '../i18n/registry';
import { describeSchedule } from './scheduleText';

const DAY_CODES = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];
const ALL_DAYS = [0, 1, 2, 3, 4, 5, 6];
const UNIT_SECONDS: Array<[NonNullable<ScheduleDescription['unit']>, number]> = [
    ['week', 604800], ['day', 86400], ['hour', 3600], ['minute', 60],
];

function dayIndex(word: string): number {
    return DAY_CODES.indexOf(word.trim().toLowerCase().slice(0, 3));
}

/** "mon-fri", "weekdays", "mon,wed,fri" as day numbers (0 = Monday); null for anything else. */
export function parseDays(text: string): number[] | null {
    const raw = text.trim().toLowerCase();
    if (raw === 'weekdays') return [0, 1, 2, 3, 4];
    if (raw === 'weekends') return [5, 6];
    const days = new Set<number>();
    for (const part of raw.split(',')) {
        const [from, to, extra] = part.split('-').map(dayIndex);
        if (from < 0 || extra !== undefined) return null;
        if (to === undefined) {
            days.add(from);
        } else if (to < 0 || to < from) {
            return null;
        } else {
            for (let d = from; d <= to; d++) days.add(d);
        }
    }
    return days.size > 0 ? [...days].sort((a, b) => a - b) : null;
}

/** "1d", "every 30m", "2 hours" as seconds; null for anything else. */
function parseEvery(text: string): number | null {
    const m = /^(?:every\s+)?(\d+)\s*(m|min|mins|minutes?|h|hr|hrs|hours?|d|days?|w|weeks?)$/i.exec(text.trim());
    if (!m) return null;
    const unit = m[2].toLowerCase()[0];
    return Number(m[1]) * { m: 60, h: 3600, d: 86400, w: 604800 }[unit]!;
}

const DELAY_UNIT = '(m|mins?|minutes?|h|hrs?|hours?|d|days?|w|wks?|weeks?)';
const DELAY_RE = new RegExp(`^(?:in\\s+|\\+)?((?:\\s*\\d+\\s*${DELAY_UNIT}\\s*(?:and\\s*)?)+)$`, 'i');
const DELAY_PART_RE = new RegExp(`(\\d+)\\s*${DELAY_UNIT}`, 'gi');
const RELATIVE_UNITS: Array<[Intl.RelativeTimeFormatUnit, number]> = [
    ['week', 604800], ['day', 86400], ['hour', 3600], ['minute', 60],
];

/** A one-time "10m" or "in 2 hours" as "in 2 hours" in the UI language; null for a clock time or a date. */
function delayPhrase(at: string, t: Translate): string | null {
    const m = DELAY_RE.exec(at.trim());
    if (!m) return null;
    let seconds = 0;
    for (const [, n, unit] of m[1].matchAll(DELAY_PART_RE)) {
        seconds += Number(n) * { m: 60, h: 3600, d: 86400, w: 604800 }[unit[0].toLowerCase() as 'm' | 'h' | 'd' | 'w'];
    }
    if (seconds <= 0) return null;
    const [unit, size] = RELATIVE_UNITS.find(([, s]) => seconds % s === 0)!;
    const locale = t.locale === DEFAULT_LOCALE ? DEFAULT_LOCALE : dateLocale(t);
    return new Intl.RelativeTimeFormat(locale, { numeric: 'always' }).format(seconds / size, unit);
}

/** "8am", "8:30 pm", "17:30" as "HH:MM"; null for anything else (a date, "tomorrow 9am"). */
function parseClock(text: string): string | null {
    const m = /^(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$/i.exec(text.trim());
    if (!m) return null;
    let hour = Number(m[1]);
    const minute = Number(m[2] ?? 0);
    const meridiem = m[3]?.toLowerCase();
    if (minute > 59 || hour > 23 || (meridiem && (hour < 1 || hour > 12))) return null;
    if (meridiem === 'pm' && hour < 12) hour += 12;
    if (meridiem === 'am' && hour === 12) hour = 0;
    return `${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')}`;
}

/** The parts of a repeating schedule; null when it has no single plain wording ("every 2 days at 8am"). */
export function repeatParts(seconds: number, days: number[] | null, time: string | null): ScheduleDescription | null {
    if (seconds <= 0) return null;
    if (seconds === 86400 && time) return { kind: 'days', count: null, unit: null, days: days ?? ALL_DAYS, time, start_hour: null, end_hour: null };
    if (time) return null;
    const unit = UNIT_SECONDS.find(([, size]) => seconds % size === 0);
    if (!unit) return null;
    return { kind: 'every', count: seconds / unit[1], unit: unit[0], days, time: null, start_hour: null, end_hour: null };
}

/**
 * The create_automation arguments as one phrase in the UI language; null when
 * any part is not one this reads, so the card shows the arguments as sent.
 */
export function automationArgsPhrase(args: { every: string; at: string; days: string }, t: Translate): string | null {
    if (!args.every && !args.days && args.at) return delayPhrase(args.at, t);
    const seconds = args.every ? parseEvery(args.every) : null;
    const days = args.days ? parseDays(args.days) : null;
    const time = args.at ? parseClock(args.at) : null;
    if (seconds === null || (args.days && !days) || (args.at && !time)) return null;
    return describeSchedule(repeatParts(seconds, days, time), t);
}

/** A saved automation's repeat as one phrase; its time of day is the one of its next run, 0 when that can't be read. */
export function automationRepeatPhrase(
    item: { every_seconds: number; days: string; next_at: number },
    t: Translate,
): string | null {
    const days = parseDays(item.days);
    if (!days) return null;
    const next = new Date(item.next_at * 1000);
    const time = item.every_seconds === 86400 && item.next_at > 0
        ? `${String(next.getHours()).padStart(2, '0')}:${String(next.getMinutes()).padStart(2, '0')}`
        : null;
    return describeSchedule(repeatParts(item.every_seconds, days, time), t);
}
