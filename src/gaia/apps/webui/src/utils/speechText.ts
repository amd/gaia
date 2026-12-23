// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Turning a reply's markdown into text a voice can read, in pieces. */

/** Longest text one `/speech` request takes; mirrors MAX_SPEECH_CHARS in routers/speech.py. */
export const MAX_SPEECH_CHARS = 1000;

import { stripInlineLinks } from './inlineLinks';

/** The first piece is short so speech starts quickly; the rest are longer. */
export const FIRST_PIECE_CHARS = 180;
export const PIECE_CHARS = 600;

// Only expand weekdays paired with a date. Some voices read Fri as "fry".
const weekdays: Record<string, string> = {
    Mon: 'Monday', Tue: 'Tuesday', Wed: 'Wednesday', Thu: 'Thursday',
    Fri: 'Friday', Sat: 'Saturday', Sun: 'Sunday',
};
const months: Record<string, string> = {
    Jan: 'January', Feb: 'February', Mar: 'March', Apr: 'April', May: 'May', Jun: 'June',
    Jul: 'July', Aug: 'August', Sep: 'September', Oct: 'October', Nov: 'November', Dec: 'December',
};
const dateLabel = String.raw`\b(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\.?,? +)?(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.? +(?:[12]\d|3[01]|[1-9])\b`;
const dateRange = new RegExp(String.raw`(${dateLabel}(?:,? +\d{4})?) *[→–] *(${dateLabel})`, 'g');
const spokenDate = new RegExp(dateLabel, 'g');
// Keep the day and fare separate even if the voice ignores punctuation.
const datePrice = new RegExp('(' + dateLabel + '(?:,? +\\d{4})?) +[-–—] +(\\$\\d)', 'g');
const trailingWeekday = new RegExp('(' + dateLabel + ') +\\((Mon|Tue|Wed|Thu|Fri|Sat|Sun)\\.?\\)', 'g');
// Keep menu navigation arrows literal. Spell out the airport codes on named routes.
const namedRoute = /\(([A-Z])([A-Z])([A-Z])\)(?: *→ *| +to +)([A-Z][A-Za-z.'-]*(?: +[A-Za-z][A-Za-z.'-]*){0,5}) +\(([A-Z])([A-Z])([A-Z])\)/g;
const plainRoute = /\b([A-Z][a-z]+) +([A-Z])([A-Z])([A-Z]) *→ *([A-Z][a-z]+(?: +[A-Za-z][A-Za-z.'-]*){0,5}) +([A-Z])([A-Z])([A-Z])\b/g;
function spokenDates(text: string): string {
    text = text.replace(plainRoute, '$1 $2 $3 $4 to $5 $6 $7 $8');
    text = text.replace(namedRoute, '($1 $2 $3) to $4 ($5 $6 $7)');
    // Flight tables often put the weekday after the date, e.g. Feb 5 (Fri).
    text = text.replace(trailingWeekday, '$2, $1');
    // "Right arrow" is meaningful in keyboard instructions, but not between two dates.
    return text.replace(dateRange, '$1 to $2').replace(datePrice, '$1 for $2').replace(spokenDate, date => {
        const day = weekdays[date.slice(0, 3)];
        const rest = day ? date.slice(3).replace(/^\.?,? +/, '') : date;
        return (day ? day + (date.includes(',') ? ', ' : ' ') : '') + months[rest.slice(0, 3)] + rest.slice(rest.indexOf(' '));
    });
}

// Some voices pronounce "$58" as "dollar fifty-eight", which sounds like $1.58.
// Only expand standalone whole amounts. Keep fractions and scaled figures intact.
function spokenDollars(text: string): string {
    return text.replace(/\$(?:\d{1,3}(?:,\d{3})+|\d+)/g, (match, at: number) => {
        const next = at + match.length;
        if (at && /[\w$]/.test(text[at - 1])) return match;
        if (/^(?:[\w$]|[.,]\d|\s+(?:million|billion|trillion|thousand|dollars?)\b)/i.test(text.slice(next))) return match;
        const amount = match.slice(1).replace(/,/g, '');
        return amount === '1' ? '1 dollar' : amount + ' dollars';
    });
}

/**
 * The words of a markdown reply, as a person would read them aloud.
 *
 * Code blocks, images, raw URLs and table rules are skipped; links read as
 * their text; list, heading and emphasis marks are dropped.
 */
export function speakableText(markdown: string): string {
    const noCode = markdown.replace(/```[\s\S]*?(```|$)/g, '\n');
    return stripInlineLinks(noCode, { image: 'drop', link: 'label', allowEmptyLink: false })
        .replace(/<\/?[a-z][^>]*>/gi, '')
        .replace(/https?:\/\/\S+/g, '')
        .replace(/`([^`]*)`/g, '$1')
        .replace(/^[ \t]*([-*_][ \t]*){3,}$/gm, '')
        .replace(/^[ \t]{0,3}#{1,6}[ \t]+/gm, '')
        .replace(/^[ \t]*>[ \t]?/gm, '')
        .replace(/^[ \t]*([-*+]|\d+[.)])[ \t]+/gm, '')
        .replace(/^[ \t]*\|?[ \t:|-]+\|[ \t:|-]*$/gm, '')
        .replace(/^[ \t]*\|(.*?)\|?[ \t]*$/gm, (_, cells: string) => cells.split('|').map((c) => c.trim()).filter(Boolean).join(', '))
        .replace(/(\*\*|\*|~~)(\S(?:[\s\S]*?\S)??)\1/g, '$2')
        // Underscores mark emphasis only outside a word, never in snake_case.
        .replace(/(?<!\w)(__|_)(\S(?:[\s\S]*?\S)??)\1(?!\w)/g, '$2')
        .split('\n')
        .map((line) => spokenDollars(spokenDates(line.trim())))
        .filter(Boolean)
        .join('\n')
        .trim();
}

/** *text* cut at sentence ends into pieces no longer than *max*. */
function cutLong(sentence: string, max: number): string[] {
    const pieces: string[] = [];
    let rest = sentence.trim();
    while (rest.length > max) {
        const window = rest.slice(0, max);
        // A last space always beats the comma immediately before it. Pick a
        // phrase boundary first so a spoken price and its qualifier stay together.
        const phrase = Math.max(window.lastIndexOf(', '), window.lastIndexOf('; '), window.lastIndexOf(' ('));
        const at = phrase > max / 3 ? phrase : window.lastIndexOf(' ');
        const cut = at > max / 3 ? at + 1 : max;
        pieces.push(rest.slice(0, cut).trim());
        rest = rest.slice(cut).trim();
    }
    if (rest) pieces.push(rest);
    return pieces;
}

/**
 * The reply as pieces of whole sentences to request one at a time.
 *
 * Every piece is at most *max* characters, the server's limit; a sentence
 * longer than that is cut at a comma or space.
 */
export function speechPieces(markdown: string, max = 1000): string[] {
    // A space alone can make a voice merge a date and the next line's count.
    // Keep a spoken currency amount separate from the next row or summary.
    const text = speakableText(markdown).replace(/(\d(?=\n\d)|\b\d+ dollars?)\n/g, '$1.\n');
    if (!text) return [];
    const sentences = text
        .split(/(?<=[.!?…؟])\s+|\n+/)
        .flatMap((s, i) => cutLong(s, Math.min(i === 0 ? FIRST_PIECE_CHARS : PIECE_CHARS, max)));
    const pieces: string[] = [];
    // Start playback at a sentence boundary while the next request runs.
    // Keep enough speech buffered for prefetch, especially on longer replies.
    const firstTarget = Math.max(60, Math.ceil(text.length / 4));
    let current = '';
    for (const sentence of sentences) {
        const limit = Math.min(pieces.length === 0 ? FIRST_PIECE_CHARS : PIECE_CHARS, max);
        const startPlayback = pieces.length === 0 && text.length > FIRST_PIECE_CHARS
            && current.length >= firstTarget && /[.!?…؟]$/.test(current);
        if (current && (startPlayback || current.length + 1 + sentence.length > limit)) {
            pieces.push(current);
            current = sentence;
        } else {
            current = current ? `${current} ${sentence}` : sentence;
        }
    }
    if (current) pieces.push(current);
    return pieces;
}
