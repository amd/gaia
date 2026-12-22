// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The short times at the end of a chat row. */

import { dateLocale, type Translate } from '../i18n/translator';
import type { Session } from '../types';

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** How long ago, as short as it goes: "now", "6m", "2h", "3d". Empty for a time that can't be read. */
export function shortAgo(iso: string, now: number, t: Translate): string {
    const at = new Date(iso).getTime();
    if (Number.isNaN(at)) return '';
    const locale = dateLocale(t);
    const ago = Math.max(0, now - at);
    if (ago < MINUTE) return new Intl.RelativeTimeFormat(locale, { numeric: 'auto' }).format(0, 'second');
    const [n, unit] = ago < HOUR ? [ago / MINUTE, 'minute'] : ago < DAY ? [ago / HOUR, 'hour'] : [ago / DAY, 'day'];
    return new Intl.NumberFormat(locale, { style: 'unit', unit: unit as string, unitDisplay: 'narrow', maximumFractionDigits: 0 })
        .format(Math.floor(n as number));
}

const CLOCK: Intl.DateTimeFormatOptions = { hour: 'numeric', minute: '2-digit' };
const DATE: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric' };

/**
 * When each chat that shares its title with another was last used, by chat id, so
 * two "Weekly report"s can be told apart. Each set uses the shortest form that
 * differs: a time today or a date before that, then both, then seconds.
 */
export function sameTitleTimes(sessions: Session[], today: Date, t: Translate): Map<string, string> {
    const byTitle = new Map<string, Session[]>();
    for (const s of sessions) {
        const title = s.title.trim().toLowerCase();
        byTitle.set(title, [...(byTitle.get(title) ?? []), s]);
    }
    const out = new Map<string, string>();
    const midnight = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
    for (const twins of byTitle.values()) {
        if (twins.length < 2) continue;
        const forms = [0, 1, 2].map((detail) => twins.map((s) => {
            const at = new Date(s.updated_at);
            if (Number.isNaN(at.getTime())) return '';
            const clock = detail === 2 ? { ...CLOCK, second: '2-digit' as const } : CLOCK;
            const parts = at.getTime() >= midnight ? clock : detail === 0 ? DATE : { ...DATE, ...clock };
            return new Intl.DateTimeFormat(dateLocale(t), parts).format(at);
        }));
        const labels = forms.find((f) => new Set(f).size === twins.length) ?? forms[2];
        twins.forEach((s, i) => { if (labels[i]) out.set(s.id, labels[i]); });
    }
    return out;
}
