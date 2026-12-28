// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The start of a document as a few plain blocks, for the small page on its card. Text only: nothing in it is ever run or drawn as markup. */

import { plainPreview } from './plainPreview';

export interface PreviewBlock {
    kind: 'title' | 'heading' | 'item' | 'code' | 'text';
    text: string;
}

/** More than this never fits on the page. */
const MAX_BLOCKS = 14;
const MAX_CHARS = 280;

const FRONT_MATTER = /^---\n[\s\S]*?\n---(?:\n|$)/;
const TABLE_RULE = /^\s*\|?[\s:|-]*-[\s:|-]*\|?\s*$/;

export function previewBlocks(source: string, markdown: boolean): PreviewBlock[] {
    const blocks: PreviewBlock[] = [];
    const add = (kind: PreviewBlock['kind'], text: string) => {
        if (text.trim()) blocks.push({ kind, text: text.slice(0, MAX_CHARS) });
    };
    if (!markdown) {
        for (const line of source.split('\n')) {
            add('text', line);
            if (blocks.length >= MAX_BLOCKS) break;
        }
        return blocks;
    }
    let paragraph: string[] = [];
    let fenced = false;
    const flush = () => {
        add('text', plainPreview(paragraph.join('\n')));
        paragraph = [];
    };
    for (const line of source.replace(FRONT_MATTER, '').split('\n')) {
        if (blocks.length >= MAX_BLOCKS) break;
        if (/^\s*(```|~~~)/.test(line)) {
            flush();
            fenced = !fenced;
            continue;
        }
        if (fenced) {
            add('code', line);
            continue;
        }
        const heading = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line);
        const item = /^\s*(?:[-*+]|\d+[.)])\s+(.*)$/.exec(line);
        if (heading) {
            flush();
            add(heading[1].length === 1 ? 'title' : 'heading', plainPreview(heading[2]));
        } else if (item) {
            flush();
            add('item', plainPreview(item[1]));
        } else if (!line.trim() || (line.includes('-') && TABLE_RULE.test(line))) {
            flush();
        } else if (/^\s*\|/.test(line)) {
            flush();
            add('text', plainPreview(line.split('|').map((cell) => cell.trim()).filter(Boolean).join('  ·  ')));
        } else {
            paragraph.push(line);
        }
    }
    if (blocks.length < MAX_BLOCKS) flush();
    return blocks;
}
