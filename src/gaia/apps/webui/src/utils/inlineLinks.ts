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

    const matches = new Int32Array(prose.length).fill(-1);
    const stack: number[] = [];
    for (let k = 0; k < prose.length; k++) {
        if (prose[k] === '[') {
            stack.push(k);
        } else if (prose[k] === ']' && stack.length) {
            matches[stack.pop()!] = k;
        }
    }

    const out: string[] = [];
    let i = 0;
    let closeParen = -1;
    let noParen = false;

    while (i < prose.length) {
        if (prose[i] !== '[') {
            out.push(prose[i]);
            i++;
            continue;
        }
        const closeBracket = matches[i];
        if (closeBracket < 0 || prose[closeBracket + 1] !== '(') {
            out.push('[');
            i++;
            continue;
        }
        const label = prose.slice(i + 1, closeBracket);
        const targetStart = closeBracket + 2;
        if (closeParen < targetStart && !noParen) {
            closeParen = prose.indexOf(')', targetStart);
            if (closeParen < 0) noParen = true;
        }
        if (noParen || closeParen < targetStart) {
            out.push('[');
            i++;
            continue;
        }
        const target = prose.slice(targetStart, closeParen);
        const image = out.length > 0 && out[out.length - 1] === '!';
        if (!image && label.length === 0 && !allowEmptyLink) {
            out.push('[');
            i++;
            continue;
        }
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
