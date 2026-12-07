// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * A remark plugin that keeps the leading spaces of each line in a top-level
 * paragraph. CommonMark drops them, which flattens code someone pasted without a
 * fence. The spaces sit in `.md-indent` spans, which keep their white space. Must run after
 * `remarkWindowsPaths` (it reads text positions) and before `remarkSoftBreaks`.
 */

interface MdNode {
    type: string;
    value?: string;
    data?: unknown;
    children?: MdNode[];
    position?: { start: { line: number; column: number } };
}

const leading = (line: string | undefined) => /^[ \t]*/.exec(line ?? '')![0];

// Spaces wrapped in a span inside a span: the HTML step trims the spaces of text right after a line break, or first in an element.
const indent = (spaces: string): MdNode => ({
    type: 'indent',
    data: { hName: 'span', hProperties: { className: ['md-indent'] }, hChildren: [{ type: 'element', tagName: 'span', properties: {}, children: [{ type: 'text', value: spaces }] }] },
});

function keepIndent(paragraph: MdNode, lines: string[]): void {
    const out: MdNode[] = [];
    let atLineStart = true;
    for (const child of paragraph.children ?? []) {
        const start = child.position?.start;
        const endsLine = child.type === 'break' || (child.type === 'text' && !!child.value?.endsWith('\n'));
        if (atLineStart && start && start.column > 1) {
            const lead = (lines[start.line - 1] ?? '').slice(0, start.column - 1);
            if (/^[ \t]+$/.test(lead)) out.push(indent(lead));
        }
        if (child.type === 'text' && child.value?.includes('\n') && start) {
            child.value.split('\n').forEach((part, i) => {
                if (i > 0) {
                    out.push({ type: 'break' });
                    const lead = leading(lines[start.line - 1 + i]);
                    if (lead && part) out.push(indent(lead));
                }
                if (part) out.push({ type: 'text', value: part });
            });
        } else {
            out.push(child);
        }
        atLineStart = endsLine;
    }
    paragraph.children = out;
}

export function remarkKeepIndent() {
    return (tree: MdNode, file: { value?: unknown }) => {
        if (typeof file.value !== 'string') return;
        const lines = file.value.split('\n');
        for (const node of tree.children ?? []) {
            if (node.type === 'paragraph' && node.position?.start.column === 1) keepIndent(node, lines);
        }
    };
}
