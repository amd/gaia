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
 * bracket-heavy answer could take seconds or minutes. A label ends at the
 * first `]` and may not contain another `[`, and a failed delimiter search is
 * remembered, so every character is visited once.
 */
export function stripInlineLinks(prose: string, options: InlineLinkOptions = {}): string {
    const imageMode = options.image ?? 'label';
    const linkMode = options.link ?? 'label-and-target';
    const allowEmptyLink = options.allowEmptyLink ?? false;

    let out: string[] = [];
    let i = 0;
    let closeBracket = -1;
    let closeParen = -1;
    let noBracket = false;
    let noParen = false;

    while (i < prose.length) {
        if (prose[i] !== '[') {
            out.push(prose[i]);
            i++;
            continue;
        }
        if (closeBracket < i + 1 && !noBracket) {
            closeBracket = prose.indexOf(']', i + 1);
            if (closeBracket < 0) noBracket = true;
        }
        if (noBracket || closeBracket < i + 1) {
            out.push(prose.slice(i));
            break;
        }
        const nextOpen = prose.indexOf('[', i + 1);
        if ((nextOpen !== -1 && nextOpen < closeBracket) || prose[closeBracket + 1] !== '(') {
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
