// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The Usage panel's arithmetic and number formats, shared by the desktop and the phone. */

import type { RateCard, UsageTokens } from '../types';

export const WINDOWS = [7, 30, 90] as const;

/** "812", "12.4K", "3.1M". */
export function formatTokens(n: number): string {
    if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
    if (n >= 1e3) return `${(n / 1e3).toFixed(1)}K`;
    return String(Math.round(n));
}

/** Four places for a share of a cent, so it never reads as $0.00; else two. */
export function formatUsd(n: number): string {
    return n > 0 && n < 0.01 ? `$${n.toFixed(4)}` : `$${n.toFixed(2)}`;
}

export interface Savings {
    fresh: number;
    reused: number;
    written: number;
    usd: number;
}

/**
 * What this PC's answers would have cost at *card*, billed the way a cloud
 * provider bills: new prompt text at the input price, re-sent context at the
 * cached price, the answer at the output price. Input whose reuse wasn't
 * reported is priced as reused, so the figure is then a floor.
 */
export function localSavings(tokens: UsageTokens, card: RateCard): Savings {
    const reused = tokens.tokens_cached + tokens.tokens_reuse_unknown;
    const fresh = Math.max(0, tokens.tokens_in - reused);
    const written = tokens.tokens_out;
    return { fresh, reused, written, usd: (fresh * card.input + reused * card.cached + written * card.output) / 1e6 };
}

/** The next round step at or above *v*, for a chart's top. */
export function niceMax(v: number): number {
    if (v <= 0) return 1;
    const decade = 10 ** Math.floor(Math.log10(v));
    return [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].map((m) => m * decade).find((x) => x >= v)!;
}

/** Runs of consecutive dates, for one shaded band per slower stretch. */
export function runs(dates: string[], all: string[]): string[][] {
    const out: string[][] = [];
    for (const date of all) {
        if (!dates.includes(date)) continue;
        const last = out[out.length - 1];
        const prev = last?.[last.length - 1];
        if (prev && all.indexOf(date) === all.indexOf(prev) + 1) last.push(date);
        else out.push([date]);
    }
    return out;
}
