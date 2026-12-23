// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { remarkDocumentBreaks, remarkSoftBreaks } from '../remarkSoftBreaks';

type Node = { type: string; value?: string; children?: Node[]; position?: { start: { column: number } } };

const text = (value: string): Node => ({ type: 'text', value });
const para = (...children: Node[]): Node => ({ type: 'paragraph', children });
const doc = (...children: Node[]): Node => ({ type: 'root', children });

/** A paragraph as the reader sees it: `|` where a line break is drawn. */
function shown(p: Node): string {
    return (p.children ?? []).map((c) => (c.type === 'break' ? '|' : c.children ? shown(c) : c.value ?? '')).join('');
}

const WRAPPED = [
    'The Maple Street Community Garden will convert the vacant lot at 412 Maple Street',
    '(approximately 0.4 acres) into a shared growing space for local residents. The',
    'garden will provide individual plots, a communal herb and pollinator bed, and a',
    'small tool shed.',
].join('\n');

describe('remarkDocumentBreaks', () => {
    it('joins lines that were wrapped at the margin', () => {
        const tree = doc(para(text(WRAPPED)));
        remarkDocumentBreaks()(tree);
        expect(shown(tree.children![0])).toBe(WRAPPED.replace(/\n/g, ' '));
    });

    it('keeps one line per label in a block of short lines, in the same file', () => {
        const labels = '**Project:** Maple Street\n**Prepared for:** the board\n**Date:** 30 November';
        const tree = doc(para(text(labels)), para(text(WRAPPED)));
        remarkDocumentBreaks()(tree);
        expect(shown(tree.children![0])).toBe(labels.replace(/\n/g, '|'));
        expect(shown(tree.children![1])).not.toContain('|');
    });

    it('leaves a file with no wrapped prose as the chat shows it', () => {
        const poem = 'Roses are red\nViolets are blue';
        const tree = doc(para(text(poem)));
        remarkDocumentBreaks()(tree);
        expect(shown(tree.children![0])).toBe('Roses are red|Violets are blue');
    });

    it('ignores a line nobody wrapped when working out the margin', () => {
        const tree = doc(para(text('x'.repeat(400))), para(text('12 Harbor Road\nSpringfield')), para(text(WRAPPED)));
        remarkDocumentBreaks()(tree);
        expect(shown(tree.children![1])).toBe('12 Harbor Road|Springfield');
        expect(shown(tree.children![2])).not.toContain('|');
    });

    it('joins a whole wrapped paragraph, even a line that stopped a word early', () => {
        const tree = doc(para(text(`${'a'.repeat(75)} word\n${'b'.repeat(62)}\nend of it`)));
        remarkDocumentBreaks()(tree);
        expect(shown(tree.children![0])).not.toContain('|');
    });

    it('is not misled by a long line that was never wrapped, or by one that ran over', () => {
        const over = para(text(`${'y'.repeat(99)}\nend`));
        const tree = doc(para(text('x'.repeat(110))), over, ...Array.from({ length: 12 }, () => para(text(WRAPPED))));
        remarkDocumentBreaks()(tree);
        for (const p of tree.children!.slice(2)) expect(shown(p)).not.toContain('|');
    });

    it('counts a line through its bold and code, and joins inside them', () => {
        const tree = doc(para(
            text('The garden will provide individual plots, a communal '),
            { type: 'strong', children: [text('herb and pollinator bed, and a\nsmall tool shed')] },
            text(', turning an unused, overgrown parcel into a productive and social\ncommunity asset.'),
        ));
        remarkDocumentBreaks()(tree);
        expect(shown(tree.children![0])).not.toContain('|');
        expect(shown(tree.children![0])).toContain('and a small tool shed');
    });
});

describe('remarkDocumentBreaks, in a bullet or a quote', () => {
    // 74 characters, then a 5-letter word: wrapped at 80 only once the "- " in front is counted.
    const bullet = `${'Review the volunteer schedule and confirm every shift before the next crew'.padEnd(74, 's')}\nmeets today`;
    const at = (column: number, ...children: Node[]): Node => ({ type: 'paragraph', children, position: { start: { column } } });
    const margin = () => at(1, text(`${'m'.repeat(80)}\nend`));

    it('counts the marker in front of the line', () => {
        expect(bullet.split('\n')[0]).toHaveLength(74);
        const tree = doc(margin(), { type: 'list', children: [{ type: 'listItem', children: [at(3, text(bullet))] }] });
        remarkDocumentBreaks()(tree);
        expect(shown(tree.children![1].children![0].children![0])).not.toContain('|');
    });

    it('keeps the break when the same line starts at the margin', () => {
        const tree = doc(margin(), at(1, text(bullet)));
        remarkDocumentBreaks()(tree);
        expect(shown(tree.children![1])).toContain('|');
    });

    it('takes the wrap width from a file whose longest lines are bullets', () => {
        const tree = doc({ type: 'list', children: [{ type: 'listItem', children: [at(3, text(`${'b'.repeat(53)} word\nnext line`))] }] });
        remarkDocumentBreaks()(tree);
        expect(shown(tree.children![0].children![0].children![0])).not.toContain('|');
    });

    it('measures a very large file without running out of arguments', () => {
        const tree: Node = { type: 'root', children: Array.from({ length: 150_000 }, () => para(text('one\ntwo'))) };
        expect(() => remarkDocumentBreaks()(tree)).not.toThrow();
    });
});

describe('remarkSoftBreaks', () => {
    it('still breaks at every newline in a chat reply', () => {
        const tree = doc(para(text(WRAPPED)));
        remarkSoftBreaks()(tree);
        expect(shown(tree.children![0]).split('|')).toHaveLength(4);
    });
});
