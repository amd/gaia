// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Split Markdown source into the blocks a reader sees (a heading, a paragraph,
 * a whole list, a table, a code block), each with its place in the source, so
 * the document pane can render them one by one and edit one in place while
 * every other byte of the file stays as it was.
 */

export interface SourceBlock {
    text: string;
    /** Offsets into the source: `source.slice(start, end) === text`. */
    start: number;
    end: number;
}

const FENCE = /^ {0,3}(`{3,}|~{3,})/;
const HEADING = /^ {0,3}#{1,6}(\s|$)/;
const BULLET = /^ {0,3}[-*+]\s/;
const NUMBERED = /^ {0,3}\d+[.)]\s/;
const INDENTED = /^(\t| {2,})\S/;
/** Link and footnote definitions resolve across blocks, which separate rendering would break. */
const DEFINITION = /^ {0,3}\[[^\]]+\]:\s/m;

/** Whether *source* can be shown block by block without changing how it renders. */
export function splitsCleanly(source: string): boolean {
    return !DEFINITION.test(source);
}

const listKind = (line: string) => (BULLET.test(line) ? 'bullet' : NUMBERED.test(line) ? 'numbered' : null);

export function splitBlocks(source: string): SourceBlock[] {
    const blocks: SourceBlock[] = [];
    let offset = 0;
    let open: { start: number; end: number; first: string } | null = null;
    let fence: { mark: string; size: number } | null = null;
    let gap = false;
    const close = () => {
        if (open) blocks.push({ text: source.slice(open.start, open.end), start: open.start, end: open.end });
        open = null;
    };
    for (const line of source.split('\n')) {
        const start = offset;
        const end = offset + line.length;
        offset = end + 1;
        if (fence) {
            const closing = FENCE.exec(line);
            if (open) open.end = end;
            if (closing && closing[1][0] === fence.mark && closing[1].length >= fence.size && line.trim() === closing[1]) fence = null;
            continue;
        }
        if (line.trim() === '') {
            gap = true;
            continue;
        }
        const last = blocks[blocks.length - 1];
        const current: { start: number; end: number; first: string } | null = open;
        if (gap && current) {
            // A blank line ends a block, unless what follows continues the list above it.
            const continues = listKind(current.first) !== null && (INDENTED.test(line) || listKind(line) === listKind(current.first));
            if (!continues) close();
        } else if (gap && !current && last && listKind(source.slice(last.start).split('\n', 1)[0]) !== null
            && (INDENTED.test(line) || listKind(line) === listKind(source.slice(last.start).split('\n', 1)[0]))) {
            open = { start: last.start, end: last.end, first: source.slice(last.start).split('\n', 1)[0] };
            blocks.pop();
        }
        gap = false;
        if (HEADING.test(line)) {
            close();
            blocks.push({ text: line, start, end });
            continue;
        }
        const opening = FENCE.exec(line);
        if (opening) {
            close();
            fence = { mark: opening[1][0], size: opening[1].length };
        }
        if (open) (open as { end: number }).end = end;
        else open = { start, end, first: line };
    }
    close();
    return blocks;
}
