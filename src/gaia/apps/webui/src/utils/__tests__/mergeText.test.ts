// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { mergeText } from '../mergeText';

const BASE = '# Plan\n\n## Saturday\n\n- Belém\n\n## Sunday\n\n- LX Factory\n';

describe('mergeText', () => {
    it('keeps both edits when they touch different lines', () => {
        const mine = BASE.replace('- Belém', '- Belém, early');
        const theirs = BASE.replace('- LX Factory', '- LX Factory\n- Sunset at Graça');
        expect(mergeText(BASE, mine, theirs)?.text).toBe('# Plan\n\n## Saturday\n\n- Belém, early\n\n## Sunday\n\n- LX Factory\n- Sunset at Graça\n');
    });

    it('takes the other side whole when one side changed nothing', () => {
        const theirs = BASE + '\n## Monday\n';
        expect(mergeText(BASE, BASE, theirs)?.text).toBe(theirs);
        expect(mergeText(BASE, theirs, BASE)?.text).toBe(theirs);
    });

    it('takes a change both sides made once', () => {
        const both = BASE.replace('# Plan', '# Lisbon plan');
        expect(mergeText(BASE, both, both)?.text).toBe(both);
        const mine = both.replace('- Belém', '- Belém, early');
        expect(mergeText(BASE, mine, both)?.text).toBe(mine);
    });

    it('refuses when both sides changed the same line', () => {
        expect(mergeText(BASE, BASE.replace('- Belém', '- Belém, early'), BASE.replace('- Belém', '- Sintra'))).toBeNull();
    });

    it('refuses when one side deleted a line the other changed', () => {
        expect(mergeText(BASE, BASE.replace('- Belém\n', ''), BASE.replace('- Belém', '- Belém, early'))).toBeNull();
    });

    it('refuses two different insertions at the same place', () => {
        expect(mergeText(BASE, BASE + 'mine\n', BASE + 'theirs\n')).toBeNull();
    });

    it('keeps lines added right above a line the other side changed', () => {
        expect(mergeText('# Plan\n\nSunday.\n', '# Plan\n\nSunday, late.\n', '# Plan\n\nSaturday.\n\nSunday.\n')?.text).toBe('# Plan\n\nSaturday.\n\nSunday, late.\n');
    });

    it('refuses lines added inside a block the other side rewrote', () => {
        expect(mergeText('a\nb\nc\nd\n', 'a\nX\nY\nd\n', 'a\nb\nnew\nc\nd\n')).toBeNull();
    });

    it('keeps additions at both ends', () => {
        expect(mergeText('b\n', 'a\nb\n', 'b\nc\n')?.text).toBe('a\nb\nc\n');
    });

    it('keeps a deletion on one side and an edit elsewhere on the other', () => {
        expect(mergeText('a\nb\nc\nd\n', 'a\nc\nd\n', 'a\nb\nc\nD\n')?.text).toBe('a\nc\nD\n');
    });

    it('says where the caret lands after text was added above it', () => {
        const mine = BASE.replace('- LX Factory', '- LX Factory, 10am');
        const theirs = BASE.replace('# Plan', '# Plan\n\nTwo days in Lisbon.');
        const merged = mergeText(BASE, mine, theirs);
        const caret = mine.indexOf('10am') + 4;
        expect(merged?.text.slice(0, merged.locate(caret)).endsWith('- LX Factory, 10am')).toBe(true);
    });

    it('leaves the caret alone when text was only added below it', () => {
        const mine = BASE.replace('# Plan', '# My plan');
        const theirs = BASE + '\n## Monday\n';
        expect(mergeText(BASE, mine, theirs)?.locate(4)).toBe(4);
    });

    it('gives up rather than freeze on texts too large to compare', () => {
        const big = (tag: string) => Array.from({ length: 3000 }, (_, i) => `${tag} ${i}`).join('\n');
        expect(mergeText(`start\n${big('a')}\nend`, `start\n${big('b')}\nend`, `start\n${big('c')}\nend`)).toBeNull();
    });
});
