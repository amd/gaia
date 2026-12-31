// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

const NAMED = /token|key|secret|credential|passw|passcode|bearer/i;
const PLACE = new RegExp([
    /^https?:[^?=@]*$/, /^[/~.\\]/, /^[A-Za-z]:[\\/]/,
    /^\d{4}-\d\d(?:-\d\d)?(?:[T_ -]?\d\d[:.-]?\d\d.*)?$/, // a date
    /-(?:GGUF|FLM)\b/, // a model
    /^[\w./\\-]+\.[A-Za-z]\w{0,4}(?::\d+)*$/, // a file, with a line number
].map((r) => r.source).join('|'));

/** How much of a word is whole words, as in a model or function name. */
function wordy(word: string): number {
    const pieces = word.match(/[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+/g) ?? [];
    const length = (parts: string[]) => parts.reduce((n, p) => n + p.length, 0);
    return length(pieces.filter((p) => p.length >= 4 && /[aeiouy]/i.test(p))) / Math.max(1, length(pieces));
}

/** The words that are all there is on a line, after any `/skill`. Joined drafts keep each on its own line. */
function aloneOnALine(text: string): Set<string> {
    return new Set(text.split('\n').map((line) => line.trim().replace(/^\/\S+\s+/, '').replace(/[.:!?]+$/, '')));
}

/**
 * Whether unsent text may hold a skill's token, so it is kept in memory and never
 * written to disk. The server decides what a token is once the text is sent.
 */
export function mayHoldToken(text: string): boolean {
    const named = NAMED.test(text);
    let alone: Set<string> | undefined; // read once, and only for text that needs it
    return (text.match(/[!#-&*+\-./0-9:=?@A-Z\\^_a-z|~]{12,}/g) ?? []).some((found) => {
        const word = found.replace(/[.:!?]+$/, '');
        if (word.length < (named ? 12 : 16) || PLACE.test(word) || !/[a-z]/i.test(word)) return false;
        const digits = word.match(/\d+/g)?.length ?? 0;
        // A short word without digits is never one, so skip the slower checks.
        if (digits === 0 && word.length < 20) return false;
        // Mid-sentence, a short one counts only as one run of letters with digits all through it.
        if (word.length < 20 && !named && !(digits > 3 && /^[a-z\d]+$/i.test(word)) && !(alone ??= aloneOnALine(text)).has(word)) return false;
        const jumble = word.length >= 20 && /[a-z]/.test(word) && /[A-Z]/.test(word);
        return (jumble || digits > 0) && (wordy(word) < 0.65 || (word.length >= 20 && (digits > 2 || /^[a-z\d]+$/.test(word))));
    });
}
