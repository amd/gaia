// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * A remark plugin that turns each newline inside running text into a line
 * break. CommonMark reads a single newline as a space, which joins a poem, an
 * address or "one item per line" output into one paragraph. Hard breaks
 * (two trailing spaces) are already `break` nodes and are left alone; code
 * keeps its own newlines because its text lives in `value`, not in children.
 */

interface MdNode {
    type: string;
    value?: string;
    url?: string;
    children?: MdNode[];
    position?: { start: { column: number } };
}

function splitSoftBreaks(node: MdNode): void {
    if (!node.children) return;
    const out: MdNode[] = [];
    for (const child of node.children) {
        if (child.type === 'text' && child.value?.includes('\n')) {
            child.value.split('\n').forEach((part, i) => {
                if (i > 0) out.push({ type: 'break' });
                if (part) out.push({ type: 'text', value: part });
            });
        } else {
            splitSoftBreaks(child);
            out.push(child);
        }
    }
    node.children = out;
}

export function remarkSoftBreaks() {
    return (tree: MdNode) => {
        splitSoftBreaks(tree);
    };
}

/** Lines longer than this were never wrapped by hand, so they say nothing about the wrap width. */
const LONGEST_WRAPPED_LINE = 120;
/** Below this, the longest line is a poem or an address, not prose wrapped at a margin. */
const NARROWEST_WRAP = 60;

function paragraphs(node: MdNode, out: MdNode[] = []): MdNode[] {
    if (node.type === 'paragraph') out.push(node);
    else node.children?.forEach((child) => paragraphs(child, out));
    return out;
}

/** What Markdown writes around a span, which took up room when the line was wrapped. */
function marksOf(n: MdNode): [string, string] {
    if (n.type === 'emphasis') return ['*', '*'];
    if (n.type === 'strong') return ['**', '**'];
    if (n.type === 'link') return ['[', `](${n.url ?? ''})`];
    return ['', ''];
}

/** A paragraph's lines about as the file has them, split where its text has a newline. */
function linesOf(node: MdNode): string[] {
    let plain = '';
    const walk = (n: MdNode) => {
        if (n.type === 'text') plain += n.value ?? '';
        else if (n.type === 'inlineCode') plain += `\`${(n.value ?? '').replace(/\n/g, ' ')}\``;
        else {
            const [before, after] = marksOf(n);
            plain += before;
            n.children?.forEach(walk);
            plain += after;
        }
    };
    walk(node);
    return plain.split('\n').map((line) => line.trim());
}

function joinWrapped(node: MdNode, wrapped: boolean[], seen: { n: number }): void {
    if (!node.children) return;
    const out: MdNode[] = [];
    for (const child of node.children) {
        if (child.type === 'text' && child.value?.includes('\n')) {
            let text = '';
            child.value.split('\n').forEach((part, i) => {
                if (i > 0) {
                    if (wrapped[seen.n++]) {
                        text += ' ';
                    } else {
                        if (text) out.push({ type: 'text', value: text });
                        out.push({ type: 'break' });
                        text = '';
                    }
                }
                text += part;
            });
            if (text) out.push({ type: 'text', value: text });
        } else {
            joinWrapped(child, wrapped, seen);
            out.push(child);
        }
    }
    node.children = out;
}

/**
 * `remarkSoftBreaks` for a file: a line that stopped only because the next
 * word did not fit the file's wrap width joins the next one, as Markdown means
 * it to. Every other newline stays a line break, so a block of "Label: value"
 * lines still reads one per line.
 */
export function remarkDocumentBreaks() {
    return (tree: MdNode) => {
        // A bullet's or a quote's lines sit after its marker in the file, which the text leaves out.
        const all = paragraphs(tree).map((p) => ({ p, lines: linesOf(p), indent: (p.position?.start.column ?? 1) - 1 }));
        // Only a line with another after it was wrapped, and a few of those run past the margin.
        const lengths = all
            .flatMap(({ lines, indent }) => lines.slice(0, -1).map((l) => indent + l.length))
            .filter((n) => n >= NARROWEST_WRAP && n <= LONGEST_WRAPPED_LINE)
            .sort((a, b) => a - b);
        const width = lengths[Math.floor(lengths.length * 0.9)] ?? 0;
        for (const { p, lines, indent } of all) {
            const wrapped = lines.slice(0, -1).map((line, i) => (
                width > 0 && indent + line.length + 1 + lines[i + 1].split(/\s/, 1)[0].length > width
            ));
            // One wrapped line among lines all long enough to be prose: the rest were wrapped too, a word early.
            const prose = wrapped.includes(true) && lines.slice(0, -1).every((line) => indent + line.length >= NARROWEST_WRAP);
            joinWrapped(p, prose ? wrapped.map(() => true) : wrapped, { n: 0 });
        }
    };
}
