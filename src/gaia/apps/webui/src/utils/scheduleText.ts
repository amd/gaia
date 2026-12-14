// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * How a schedule reads: when it runs and when it runs next. The wording lives
 * in scheduleText.core.ts, shared with the phone; this adds the web's forms.
 */

import { type Say } from '../i18n/registry';
import { dateLocale, tEn, type Translate } from '../i18n/useT';
import { formatClock as formatClockAt, formatNextRun as formatNextRunAt, formatTimeOfDay as formatTimeOfDayAt } from './scheduleText.core';

export { describeSchedule, formatTime, isCountdownRange } from './scheduleText.core';

/** Next run as the user's local clock time, plus how far away it is. */
export function formatNextRun(iso: string | null, now?: Date, say: Say = tEn.bare, locale?: string): string {
    return formatNextRunAt(iso, now, say, locale);
}

/** A clock time as the UI language writes it, 12h or 24h. */
export function formatClock(t: Translate, hour: number, minute = 0): string {
    return formatClockAt(dateLocale(t), hour, minute);
}

export function formatTimeOfDay(time: string, t: Translate): string {
    return formatTimeOfDayAt(time, dateLocale(t));
}
