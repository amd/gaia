// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Strip inline Markdown links and images in one linear pass. */

export interface InlineLinkOptions {
    /** Keep an image's alt text, or drop the image entirely. */
    image?: 'label' | 'drop';
    /** Keep only a link's label, or append its target in parentheses. */
    link?: 'label' | 'label-and-target';
    /** Treat `[](target)` as a link, as the preview does. */
    allowEmptyLink?: boolean;
}

/**
 * Strip inline links and images in one linear pass.
 *
 * The old patterns rescanned the rest of the prose from every `[`, so a
 * bracket-heavy answer could take seconds or minutes. This scan matches each
 * `[` to its `]` once, then looks for the `(target)` that follows, and
 * remembers a failed `)` search. Brackets balance, so `[report[1].pdf](u)`
 * keeps its whole label and `[a [b](u)` resolves to its inner link.
 */
export function stripInlineLinks(prose: string, options: InlineLinkOptions = {}): string {
    const imageMode = options.image ?? 'label';
    const linkMode = options.link ?? 'label-and-target';
    const allowEmptyLink = options.allowEmptyLink ?? false;

    if (!prose.includes('[') || !prose.includes('](') || !prose.includes(')')) {
        return prose;
    }

    const n = prose.length;
    const matches = new Int32Array(n).fill(-1);
    const stack: number[] = [];
    for (let k = 0; k < n; k++) {
        if (prose[k] === '[') {
            stack.push(k);
        } else if (prose[k] === ']' && stack.length) {
            matches[stack.pop()!] = k;
        }
    }

    const nextParen = new Int32Array(n).fill(-1);
    let lastParen = -1;
    for (let k = n - 1; k >= 0; k--) {
        if (prose[k] === ')') lastParen = k;
        nextParen[k] = lastParen;
    }

    const out: string[] = [];
    let i = 0;

    while (i < n) {
        if (prose[i] !== '[') {
            out.push(prose[i]);
            i++;
            continue;
        }
        const closeBracket = matches[i];
        if (closeBracket < 0 || closeBracket + 1 >= n || prose[closeBracket + 1] !== '(') {
            out.push('[');
            i++;
            continue;
        }
        // Only a literal `!` immediately before `[` in prose marks an image;
        // a `!` emitted as the previous link's label stays intact.
        const image = i > 0 && prose[i - 1] === '!';
        const emptyLabel = closeBracket === i + 1;
        if (!image && emptyLabel && !allowEmptyLink) {
            out.push('[');
            i++;
            continue;
        }
        const targetStart = closeBracket + 2;
        const closeParen = targetStart < n ? nextParen[targetStart] : -1;
        if (closeParen < 0) {
            out.push('[');
            i++;
            continue;
        }
        const label = prose.slice(i + 1, closeBracket);
        const target = prose.slice(targetStart, closeParen);
        if (image) {
            out.pop();
            out.push(imageMode === 'drop' ? '' : label);
        } else {
            out.push(linkMode === 'label' || label === target || target === ''
                ? label
                : `${label} (${target})`);
        }
        i = closeParen + 1;
    }
    return out.join('');
}
