// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Merge two edits of one text, line by line. The document pane uses it when
 * GAIA changes a document the user is typing in: edits to different lines
 * both stand, and edits to the same lines are left for the user to settle.
 */

/** Lines replaced in the base text: `[start, end)` gives way to `lines`. */
interface Hunk {
    start: number;
    end: number;
    lines: string[];
}

/** Past this many cells the comparison is not worth freezing the page for. */
const MAX_CELLS = 4_000_000;

/** What *edited* changed in *base*, or null when the texts are too large to compare. */
function hunks(base: string[], edited: string[]): Hunk[] | null {
    let head = 0;
    while (head < base.length && head < edited.length && base[head] === edited[head]) head++;
    let tail = 0;
    while (tail < base.length - head && tail < edited.length - head && base[base.length - 1 - tail] === edited[edited.length - 1 - tail]) tail++;
    const a = base.slice(head, base.length - tail);
    const b = edited.slice(head, edited.length - tail);
    if (a.length === 0 && b.length === 0) return [];
    if (a.length * b.length > MAX_CELLS) return null;

    // Longest common subsequence, by length of the suffixes from each position.
    const width = b.length + 1;
    const lcs = new Uint32Array((a.length + 1) * width);
    for (let i = a.length - 1; i >= 0; i--) {
        for (let j = b.length - 1; j >= 0; j--) {
            lcs[i * width + j] = a[i] === b[j] ? lcs[(i + 1) * width + j + 1] + 1 : Math.max(lcs[(i + 1) * width + j], lcs[i * width + j + 1]);
        }
    }
    const out: Hunk[] = [];
    let i = 0;
    let j = 0;
    let open: Hunk | null = null;
    const change = (): Hunk => (open ??= { start: head + i, end: head + i, lines: [] });
    while (i < a.length || j < b.length) {
        if (i < a.length && j < b.length && a[i] === b[j]) {
            if (open) out.push(open);
            open = null;
            i++;
            j++;
        } else if (j < b.length && (i === a.length || lcs[i * width + j + 1] >= lcs[(i + 1) * width + j])) {
            change().lines.push(b[j++]);
        } else {
            const hunk = change();
            i++;
            hunk.end = head + i;
        }
    }
    if (open) out.push(open);
    return out;
}

const same = (x: Hunk, y: Hunk) => x.start === y.start && x.end === y.end && x.lines.length === y.lines.length && x.lines.every((l, k) => l === y.lines[k]);

const inserts = (h: Hunk) => h.start === h.end;

/** Two changes to the same lines, or two insertions at the same place. New lines beside a changed line are no clash. */
const collide = (x: Hunk, y: Hunk) => (x.start < y.end && y.start < x.end) || (inserts(x) && inserts(y) && x.start === y.start);

export interface Merged {
    text: string;
    /** Where a position in *mine* lands in the merged text. */
    locate: (offset: number) => number;
}

/**
 * *mine* and *theirs* both started from *base*. Returns the text with both
 * sets of changes, or null when they touch the same lines.
 */
export function mergeText(base: string, mine: string, theirs: string): Merged | null {
    if (mine === base) return { text: theirs, locate: (o) => Math.min(o, theirs.length) };
    if (theirs === base || theirs === mine) return { text: mine, locate: (o) => o };
    const baseLines = base.split('\n');
    const mineLines = mine.split('\n');
    const ours = hunks(baseLines, mineLines);
    const others = hunks(baseLines, theirs.split('\n'));
    if (ours === null || others === null) return null;
    for (const x of ours) {
        for (const y of others) {
            if (collide(x, y) && !same(x, y)) return null;
        }
    }
    const all = [...ours.map((h) => ({ h, mine: true })), ...others.filter((y) => !ours.some((x) => same(x, y))).map((h) => ({ h, mine: false }))]
        .sort((p, q) => p.h.start - q.h.start || p.h.end - q.h.end);

    const merged: string[] = [];
    /** For each line of *mine*, its line in the merged text. */
    const lineOf: number[] = [];
    let at = 0;
    const keep = (until: number) => {
        for (; at < until; at++) {
            lineOf.push(merged.length);
            merged.push(baseLines[at]);
        }
    };
    for (const { h, mine: isMine } of all) {
        keep(h.start);
        for (const line of h.lines) {
            if (isMine) lineOf.push(merged.length);
            merged.push(line);
        }
        at = h.end;
    }
    keep(baseLines.length);

    const text = merged.join('\n');
    const mergedStarts: number[] = [];
    let offset = 0;
    for (const line of merged) {
        mergedStarts.push(offset);
        offset += line.length + 1;
    }
    return {
        text,
        locate: (position) => {
            let line = 0;
            let start = 0;
            while (line < mineLines.length - 1 && start + mineLines[line].length < position) start += mineLines[line++].length + 1;
            const target = lineOf[line];
            return target === undefined ? text.length : Math.min(mergedStarts[target] + (position - start), text.length);
        },
    };
}
