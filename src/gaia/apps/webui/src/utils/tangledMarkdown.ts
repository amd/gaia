// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Markdown the parser would spend seconds or minutes on, made cheap.
 *
 * Its time grows with the square of some malformed text: marks that never pair
 * up, marks nested in each other, a table whose rows are nearly all missing.
 * `untangle` swaps the marks in such a paragraph for characters that mean
 * nothing in Markdown, and `remarkShowHidden` puts them back once it is parsed,
 * so it reads as it was written. (A backslash before each is slow in itself.)
 * Any text within the limits comes back unchanged.
 */

interface MdNode {
    type: string;
    value?: string;
    url?: string;
    alt?: string | null;
    title?: string | null;
    children?: MdNode[];
    data?: { hChildren?: MdNode[] };
}

/** One for each of the 32 code points Unicode sets aside for a program's own use: no text has them. */
const MARKUP = '!"#$%&\'()*+,-./:;<=>?@[\\]^_`{|}~';
const hidden = (mark: string) => String.fromCharCode(0xfdd0 + MARKUP.indexOf(mark));
const HIDDEN = /[\ufdd0-\ufdef]/g;
const hideAll = (text: string) => text.replace(/[!-/:-@[-`{-~]/g, hidden);
const shown = (text: string) => text.replace(HIDDEN, (c) => MARKUP[c.charCodeAt(0) - 0xfdd0]);

/** Remark plugin, to run last: what `untangle` hid reads as it was written. */
export function remarkShowHidden() {
    const visit = (node: MdNode) => {
        for (const key of ['value', 'url', 'alt', 'title'] as const) if (node[key]) node[key] = shown(node[key]!);
        node.children?.forEach(visit);
        node.data?.hChildren?.forEach(visit); // a formula's own copy
    };
    return visit;
}

/** Measured parser costs, in nanoseconds. */
const MISSED = 25; // a closing mark looking past one other for a partner it doesn't have
const NESTED = 400; // one mark between a pair
const UNCLOSED = 160; // one character searched for the end of a tag, a link title or code that has none
const CROWDED = 8; // a word and a mark in one paragraph, even when all the marks pair

/** A streaming answer is parsed again for every frame, so these are small. */
const PARAGRAPH_LIMIT = 100e6;
const ANSWER_LIMIT = 200e6;
/** Well-formed text only gets here with thousands of pairs in one paragraph. */
const CROWD_LIMIT = 4_000e6;
const LONGEST_RUN = 500;
const MISSING_CELLS = 20_000;
const DEEPEST = 24;
const MOST_LAZY_LINES = 2_000;
const LONGEST_WORD = 2_000;
const LONGEST_PUNCTUATION = 200;

const SPACE = /\s/;
const PUNCTUATION = /[\p{P}\p{S}]/u;
/** A whole formula is one: what is inside it is TeX, not emphasis. */
const MARKS = /\\[^\n]|\$\$[^$]+\$\$|\*+|_+|~+|`+|[[\]&<$]/g;
const WORD = /[\p{L}\p{N}]+/gu;

/** What must follow for the tag or link that starts at *at* to end; undefined when it starts neither. */
function closerAt(text: string, at: number): string | undefined {
    const next = text[at + 1];
    if (text[at] === ']') return next === '(' ? ')' : undefined;
    if (next === '?') return '?>';
    if (next !== '!') return undefined;
    if (text.startsWith('--', at + 2)) return '-->';
    return text[at + 2] === '[' ? ']]>' : '>';
}

/** What *text*, one paragraph, costs to pair up; Infinity past a limit of its own. */
function pairingCost(text: string): number {
    const open: Record<string, number[]> = { '*': [], _: [], '~': [], '[': [] };
    const lastOf: Record<string, number> = {};
    for (const ticks of text.matchAll(/`+/g)) lastOf[ticks[0]] = ticks.index;
    let seen = 0;
    let cost = 0;
    for (const match of text.matchAll(MARKS)) {
        const run = match[0];
        const kind = run[0];
        seen += 1;
        const closer = kind === '`' ? run : kind === '<' || kind === ']' ? closerAt(text, match.index) : undefined;
        if (closer && (lastOf[closer] ??= kind === '`' ? -1 : text.lastIndexOf(closer)) < match.index) cost += (text.length - match.index) * UNCLOSED;
        if ('\\&<`$'.includes(kind)) continue;
        if (run.length > LONGEST_RUN) return Infinity;
        let opens = kind === '[';
        let closes = kind === ']';
        if (!opens && !closes) {
            const before = text[match.index - 1] ?? ' ';
            const after = text[match.index + run.length] ?? ' ';
            const [spaceBefore, spaceAfter] = [SPACE.test(before), SPACE.test(after)];
            const [markBefore, markAfter] = [PUNCTUATION.test(before), PUNCTUATION.test(after)];
            opens = !spaceAfter && (!markAfter || spaceBefore || markBefore);
            closes = !spaceBefore && (!markBefore || spaceAfter || markAfter);
            if (kind === '_') [opens, closes] = [opens && (!closes || markBefore), closes && (!opens || markAfter)];
        }
        const waiting = open[kind === ']' ? '[' : kind];
        if (closes && waiting.length > 0) cost += (seen - waiting.pop()! - 1) * NESTED;
        else {
            if (closes) cost += seen * MISSED;
            if (opens) waiting.push(seen);
        }
    }
    // Words are only counted where they could matter.
    if (seen * text.length * CROWDED > CROWD_LIMIT && seen * (text.match(WORD)?.length ?? 0) * CROWDED > CROWD_LIMIT) return Infinity;
    return cost;
}

/** Every mark, code as a whole, and what would make a link of an address the marks run into. */
const TO_HIDE = /`[^`\n]+`|\\[^\n]|\$\$[^$]+\$\$|:\/\/|www\.|[*_~[\]&<`$@]/gi;

/** *text* with its marks out of the parser's sight. One it already escapes loses its backslash, as it would have. */
const hide = (text: string) => text.replace(TO_HIDE, (run) => {
    if (run.length > 1 && run[0] === '$') return run;
    if (run[0] === '\\' && MARKUP.includes(run[1])) return hidden(run[1]);
    return hideAll(run);
});

/** An endless word could be an email address from each "." on, and an address could end at each mark after it. */
const hideInLongRuns = (line: string) => line.replace(/\$\$[^$]+\$\$|[\w.+-]+|[!"'),.:;?\]_~*&]+/g, (run) => {
    if (run[0] === '$') return run;
    if (/\w/.test(run)) return run.length < LONGEST_WORD ? run : hideAll(run);
    return run.length < LONGEST_PUNCTUATION ? run : hideAll(run);
});

const FENCE = /^((?:[ \t]*(?:[-+*]|\d{1,9}[.)]|>)(?=[ \t>]))*)([ \t]*)(`{3,}(?=[^`]*$)|~{3,}|\${2,}(?=[^$]*$))/;
const NEXT_MARKER = /[ \t]*(?:[-+*](?=[ \t]|$)|\d{1,9}[.)](?=[ \t]|$)|>)/y;
const RULE = /^[ \t]*([-*_])(?:[ \t]*\1){2,}[ \t]*$/;
const ITEM = /^[ \t>]*(?:[-+*]|\d{1,9}[.)])[ \t]/;
/** Ends the paragraph before it. A number other than 1 only does so within a list. */
const STARTS = /^[ \t>]*(?:[-+*][ \t]+\S|1[.)][ \t]+\S|#{1,6}[ \t])/;
const BLANK = /^[ \t>]*$/;
const DELIMITER_ROW = /^[ \t>]*[|:-][ \t|:-]*$/;

function nestsTooDeep(line: string): boolean {
    NEXT_MARKER.lastIndex = 0;
    let depth = 0;
    while (depth <= DEEPEST && NEXT_MARKER.test(line)) depth += 1;
    return depth > DEEPEST;
}

/** *line* with its first mark escaped, so it starts no list, quote or table. */
const asText = (line: string) => line.replace(/^([ \t]*)(\d*)/, '$1$2\\');

const isDelimiterRow = (line: string) => line.includes('|') && line.includes('-') && DELIMITER_ROW.test(line);
const cellsIn = (row: string) => row.split('|').length - 1;

/** *text*, the same string unless some of it would hold the window. Parse it with `remarkShowHidden`. */
export function untangle(text: string): string {
    const lines = text.split('\n');
    let changed = false;
    let left = ANSWER_LIMIT;
    let missing = 0;
    let fence = '';
    let contained = false;
    let listed = false;
    let start = 0;
    let table = -1;
    let columns = 0;

    const endParagraph = (end: number) => {
        if (end > start) {
            const paragraph = lines.slice(start, end).join('\n');
            const cost = pairingCost(paragraph);
            if (cost > PARAGRAPH_LIMIT || cost > left) {
                lines.splice(start, end - start, ...hide(paragraph).split('\n'));
                changed = true;
            } else {
                left -= cost;
                for (let i = start; i < end; i++) {
                    if (lines[i].length < LONGEST_PUNCTUATION) continue;
                    const line = hideInLongRuns(lines[i]);
                    changed ||= line !== lines[i];
                    lines[i] = line;
                }
            }
        }
        start = end;
    };

    for (let i = 0; i < lines.length; i++) {
        const line = lines[i];
        if (fence) {
            const bare = line.replace(/^[ \t>]+/, '').trimEnd();
            const closes = bare.startsWith(fence) && bare === fence[0].repeat(bare.length);
            // Code in a list or a quote also ends with it.
            const leaves = contained && /^[^\s>]/.test(line);
            if (closes || leaves) fence = '';
            start = leaves && !closes ? i : i + 1;
            if (closes || !leaves) continue;
        }
        const [, container, indent, opens] = FENCE.exec(line) ?? [];
        // Four spaces in make it plain text, unless they are a list item's.
        if (opens && (indent.length < 4 || listed)) {
            endParagraph(i);
            fence = opens;
            contained = container !== '' || (listed && indent !== '');
            start = i + 1;
            table = -1;
            continue;
        }
        if (BLANK.test(line) || RULE.test(line)) {
            endParagraph(i);
            start = i + 1;
            table = -1;
            continue;
        }
        if (nestsTooDeep(line) && (listed || !/^(?: {4}|\t)/.test(line))) {
            endParagraph(i);
            lines[i] = asText(line);
            changed = true;
            continue;
        }
        const item = ITEM.test(line);
        if (table >= 0) {
            // Each row pairs its marks alone, and is filled out to the header's width.
            endParagraph(i);
            missing += Math.max(0, columns - cellsIn(line) - 1);
            if (missing > MISSING_CELLS) {
                lines[table] = asText(lines[table]);
                changed = true;
                start = table;
                table = -1;
            }
        } else if (i > start && isDelimiterRow(line)) {
            endParagraph(i);
            start = i + 1;
            table = i;
            columns = cellsIn(line);
        } else if (STARTS.test(line) || (item && listed)) endParagraph(i);
        // Text that follows a quote or an item unmarked belongs to it, and each line is matched against all before it.
        if (table < 0 && i - start >= MOST_LAZY_LINES && /^[^\s>]/.test(line) && (ITEM.test(lines[start]) || lines[start].trimStart().startsWith('>'))) {
            endParagraph(i);
            lines[i] = `\n${line}`;
            changed = true;
        }
        if (item) listed = true;
        else if (/^\S/.test(line) && i === start) listed = false;
    }
    if (!fence) endParagraph(lines.length);
    return changed ? lines.join('\n') : text;
}
