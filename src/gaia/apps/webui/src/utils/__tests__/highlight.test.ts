// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { HIGHLIGHT_CHARS, highlight, layOutJson } from '../highlight';

const marked = (text: string, path: string) => highlight(text, path).filter((t) => t.kind).map((t) => [t.kind, t.text]);

describe('highlight', () => {
    it.each([
        ['a.py', 'def f(x):  # doubles\n    return "a # b" * 2', [['keyword', 'def'], ['comment', '# doubles'], ['keyword', 'return'], ['string', '"a # b"'], ['number', '2']]],
        ['a.ts', 'const u = `http://${h}`; // go', [['keyword', 'const'], ['string', '`http://${h}`'], ['comment', '// go']]],
        ['a.sql', 'SELECT 1 -- one', [['keyword', 'SELECT'], ['number', '1'], ['comment', '-- one']]],
        ['a.html', '<!-- x --><p class="a">1</p>', [['comment', '<!-- x -->'], ['tag', '<p class="a">'], ['tag', '</p>']]],
        ['a.sh', 'echo a#b', [['keyword', 'echo']]],
        ['a.unknown', 'return 1', []],
    ])('marks %s', (path, text, expected) => {
        expect(marked(text, path)).toEqual(expected);
    });

    it.each(['"never closed', "'''open", '/* open', '\\', '`${', '<', '"\\'])('gives back every character of %s', (text) => {
        for (const path of ['a.py', 'a.ts', 'a.html', 'a.c']) expect(highlight(text, path).map((t) => t.text).join('')).toBe(text);
    });

    it('leaves a long file plain, and is quick on the longest it marks', () => {
        expect(highlight('x = 1\n'.repeat(HIGHLIGHT_CHARS), 'a.py')).toHaveLength(1);
        const began = performance.now();
        for (const piece of ['"\\', '/*', "'''", 'a', '<!', '1_']) highlight(piece.repeat(HIGHLIGHT_CHARS / piece.length), 'a.ts');
        expect(performance.now() - began).toBeLessThan(2000);
    });
});

describe('layOutJson', () => {
    it.each([10_000, 20_000])('leaves %i nested lists on their line instead of filling memory with indentation', (deep) => {
        const text = '['.repeat(deep) + ']'.repeat(deep);
        expect(layOutJson(text) === text).toBe(true);
    });

    it('lays one line out and keeps every value as written', () => {
        const text = '{"id":12345678901234567890,"n":1.0,"s":"a,{b}: \\"c\\"","e":[],"o":{ },"l":[1,true]}';
        const out = layOutJson(text);
        expect(out).toBe('{\n  "id": 12345678901234567890,\n  "n": 1.0,\n  "s": "a,{b}: \\"c\\"",\n  "e": [],\n  "o": {},\n  "l": [\n    1,\n    true\n  ]\n}');
        expect(JSON.parse(out)).toEqual(JSON.parse(text));
    });

    it.each(['{\n "a": 1\n}\n', '{"a":1', 'plain'])('leaves %s as it is', (text) => expect(layOutJson(text)).toBe(text));
});
