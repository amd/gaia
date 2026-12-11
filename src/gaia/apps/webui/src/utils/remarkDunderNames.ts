// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Remark plugin: keep the underscores of names like `__init__.py` in prose.
 *
 * CommonMark reads `src/gaia/__init__.py` as `src/gaia/` + bold `init` + `.py`.
 * A bold or italic run written with underscores, holding one identifier and
 * touching a path or file name (`/`, `\`, `.` right beside it, or a letter or
 * digit after it), is put back as the text it was written as. Emphasis with
 * spaces around it, and every `*` emphasis, still parses. Runs before
 * `remarkWindowsPaths`, which needs the path back in one text node.
 */

interface MdNode {
    type: string;
    value?: string;
    children?: MdNode[];
    position?: { start: { offset?: number }; end: { offset?: number } };
}

const DUNDER_RE = /^(_{1,2})[A-Za-z0-9]+\1$/;
// An escaped `\_` before, or one leftover `_` after, is the rest of a `\__name__` in a Windows path.
const PATH_BEFORE = /(?:[/\\.]|\\_)$/;
const PATH_AFTER = /^_?[.A-Za-z0-9/\\]/;

function asWritten(node: MdNode, source: string): string | null {
    if (node.type !== 'strong' && node.type !== 'emphasis') return null;
    const start = node.position?.start.offset;
    const end = node.position?.end.offset;
    if (start === undefined || end === undefined) return null;
    const raw = source.slice(start, end);
    if (!DUNDER_RE.test(raw)) return null;
    const before = source.slice(Math.max(0, start - 2), start);
    const after = source.slice(end, end + 2);
    return PATH_BEFORE.test(before) || PATH_AFTER.test(after) ? raw : null;
}

function restore(node: MdNode, source: string): void {
    if (!node.children) return;
    const out: MdNode[] = [];
    for (const child of node.children) {
        const raw = asWritten(child, source);
        const text: MdNode | null = raw !== null
            ? { type: 'text', value: raw, position: child.position }
            : child.type === 'text' ? child : null;
        const prev = out[out.length - 1];
        if (text && prev?.type === 'text') {
            // One text node, so later plugins see the path whole and its source span.
            const position = prev.position && text.position ? { start: prev.position.start, end: text.position.end } : undefined;
            out[out.length - 1] = { ...prev, value: (prev.value ?? '') + (text.value ?? ''), position };
            continue;
        }
        if (text) {
            out.push(text);
            continue;
        }
        restore(child, source);
        out.push(child);
    }
    node.children = out;
}

export default function remarkDunderNames() {
    return (tree: MdNode, file: { value?: unknown }) => {
        if (typeof file.value !== 'string') return;
        restore(tree, file.value);
    };
}
