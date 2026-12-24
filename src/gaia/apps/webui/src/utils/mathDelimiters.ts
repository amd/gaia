// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Rewrite the maths delimiters models write into the `$$` form remark-math
 * reads with single-dollar maths off. Single dollars stay off because "$5 and
 * $10" is money; a `$...$` span counts as maths only when it holds TeX
 * (a backslash, `^`, `_` or a brace) or is a single letter, like `$n$`.
 * Code, fenced or inline, is left alone.
 */

const FENCE_RE = /^\s*(```|~~~)/;
const CODE_SPAN_RE = /(`+)[\s\S]*?\1/g;
/** Pairing a run this long takes seconds, and no code span opens with one. */
const ENDLESS_BACKTICKS = '`'.repeat(200);
const TEX_HINT_RE = /[\\^_{}]/;
const ONE_LETTER_RE = /^[A-Za-z]$/;

const dollars = (tex: string) => `$$${tex}$$`;

/** Looks no further than the last *close*: past it, each opening would search the whole line for nothing. */
function convertPairs(text: string, close: string, pair: RegExp): string {
    const end = text.lastIndexOf(close) + close.length;
    return end < close.length ? text : text.slice(0, end).replace(pair, (_m, tex: string) => dollars(tex)) + text.slice(end);
}

function convertProse(text: string): string {
    const parens = convertPairs(text, '\\)', /\\\((.+?)\\\)/g);
    return convertPairs(parens, '\\]', /\\\[(.+?)\\\]/g)
        .replace(/(^|[^\\$])\$(?![\s$])([^$\n]*?[^\s$\\])\$(?![\d$])/g, (m, lead: string, tex: string) =>
            (TEX_HINT_RE.test(tex) || ONE_LETTER_RE.test(tex) ? lead + dollars(tex) : m));
}

function convertLine(line: string): string {
    // One formula only: two on a line are inline spans. The indent is kept so a
    // formula under a list item stays in it.
    const whole = /^(\s*)(?:\\\[((?:(?!\\\]).)+)\\\]|\$\$((?:(?!\$\$).)+)\$\$)\s*$/.exec(line);
    if (whole) {
        const indent = whole[1];
        return `${indent}$$\n${indent}${(whole[2] ?? whole[3]).trim()}\n${indent}$$`;
    }
    const bare = /^(\s*)\\[[\]]\s*$/.exec(line);
    if (bare) return `${bare[1]}$$`;
    let out = '';
    let at = 0;
    for (const span of line.matchAll(CODE_SPAN_RE)) {
        out += convertProse(line.slice(at, span.index)) + span[0];
        at = span.index + span[0].length;
    }
    return out + convertProse(line.slice(at));
}

export function normalizeMathDelimiters(text: string): string {
    if (!text.includes('$') && !text.includes('\\')) return text;
    let inFence = false;
    return text.split('\n').map((line) => {
        if (FENCE_RE.test(line)) {
            inFence = !inFence;
            return line;
        }
        return inFence || line.includes(ENDLESS_BACKTICKS) ? line : convertLine(line);
    }).join('\n');
}
