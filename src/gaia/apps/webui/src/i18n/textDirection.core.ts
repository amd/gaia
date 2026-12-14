// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The direction of a mixed-language line. Pure, so the phone app can import it. */

const LETTER = /\p{L}/u;
const RTL_LETTER = /[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF]/;

/** Share of the strong letters one side needs to set the line's direction. */
const CLEAR_MAJORITY = 0.6;

/**
 * `rtl` or `ltr` when more than 60% of a line's letters are in that direction's scripts; otherwise `auto`,
 * which leaves it to the platform's first-strong rule. Digits, punctuation and spaces don't count.
 */
export function dominantDirection(text: string): 'ltr' | 'rtl' | 'auto' {
    let rtl = 0;
    let ltr = 0;
    for (const ch of text) {
        if (!LETTER.test(ch)) continue;
        if (RTL_LETTER.test(ch)) rtl++;
        else ltr++;
    }
    const total = rtl + ltr;
    if (total === 0) return 'auto';
    if (rtl / total > CLEAR_MAJORITY) return 'rtl';
    if (ltr / total > CLEAR_MAJORITY) return 'ltr';
    return 'auto';
}
