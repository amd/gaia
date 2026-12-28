// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The short times at the end of a chat row. */

import { dateLocale, type Translate } from '../i18n/translator';
import type { Session } from '../types';

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** How long ago, in short words: "now", "6 min. ago", "3 days ago". Empty for a time that can't be read. */
export function shortAgo(iso: string, now: number, t: Translate): string {
    const at = new Date(iso).getTime();
    if (Number.isNaN(at)) return '';
    const ago = Math.max(0, now - at);
    const [size, unit]: [number, Intl.RelativeTimeFormatUnit] = ago < MINUTE ? [Infinity, 'second']
        : ago < HOUR ? [MINUTE, 'minute'] : ago < DAY ? [HOUR, 'hour'] : [DAY, 'day'];
    const past = Math.floor(ago / size);
    return new Intl.RelativeTimeFormat(dateLocale(t), { numeric: past ? 'always' : 'auto', style: 'short' }).format(-past, unit);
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
        const group = byTitle.get(title);
        if (group) group.push(s);
        else byTitle.set(title, [s]);
    }
    const out = new Map<string, string>();
    const midnight = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
    // Construct each formatter only when needed, once for the entire list.
    const formats = new Map<Intl.DateTimeFormatOptions, Intl.DateTimeFormat>();
    const seconds = { ...CLOCK, second: '2-digit' as const };
    const earlier = [DATE, { ...DATE, ...CLOCK }, { ...DATE, ...seconds }];
    for (const twins of byTitle.values()) {
        if (twins.length < 2) continue;
        const times = twins.map(s => Date.parse(s.updated_at));
        for (let detail = 0; detail < 3; detail++) {
            const labels = times.map(at => {
                if (Number.isNaN(at)) return '';
                const parts = at < midnight ? earlier[detail] : detail === 2 ? seconds : CLOCK;
                let format = formats.get(parts);
                if (!format) {
                    format = new Intl.DateTimeFormat(dateLocale(t), parts);
                    formats.set(parts, format);
                }
                return format.format(at);
            });
            if (detail < 2 && new Set(labels).size !== labels.length) continue;
            twins.forEach((s, i) => { if (labels[i]) out.set(s.id, labels[i]); });
            break;
        }
    }
    return out;
}
