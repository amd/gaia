// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { splitBlocks, splitsCleanly } from '../markdownBlocks';

const texts = (source: string) => splitBlocks(source).map((b) => b.text);

describe('splitBlocks', () => {
    it('gives each heading, paragraph, list and table its own block', () => {
        const source = '# Plan\nIntro line.\n\n## Saturday\n\n- one\n- two\n\n| a | b |\n| - | - |\n| 1 | 2 |\n\nLast.\n';
        expect(texts(source)).toEqual(['# Plan', 'Intro line.', '## Saturday', '- one\n- two', '| a | b |\n| - | - |\n| 1 | 2 |', 'Last.']);
    });

    it('points every block back at its exact place in the source', () => {
        const source = '\n\n# Plan\r\n\nText with  spaces\n\n\n- a\n\n- b\n   \nend';
        for (const block of splitBlocks(source)) expect(source.slice(block.start, block.end)).toBe(block.text);
    });

    it('keeps a list together across blank lines and nested items', () => {
        expect(texts('- one\n\n- two\n  - nested\n\n    more of two\n\nAfter.')).toEqual(['- one\n\n- two\n  - nested\n\n    more of two', 'After.']);
        expect(texts('1. one\n\n2. two\n\n- other')).toEqual(['1. one\n\n2. two', '- other']);
    });

    it('keeps a fenced code block whole, blank lines, headings and all', () => {
        expect(texts('Before\n\n```py\n# not a heading\n\nprint(1)\n```\n\nAfter')).toEqual(['Before', '```py\n# not a heading\n\nprint(1)\n```', 'After']);
        expect(texts('~~~~\n```\n~~~\n~~~~\nx')).toEqual(['~~~~\n```\n~~~\n~~~~\nx']);
    });

    it('does not take indented text after a paragraph for a new block of its own', () => {
        expect(texts('Para\n\n    code')).toEqual(['Para', '    code']);
    });

    it('handles an empty or blank document', () => {
        expect(texts('')).toEqual([]);
        expect(texts('\n  \n')).toEqual([]);
    });
});

describe('splitsCleanly', () => {
    it('refuses documents whose links or footnotes are defined elsewhere in the file', () => {
        expect(splitsCleanly('See [the plan][p].\n\n[p]: https://example.com')).toBe(false);
        expect(splitsCleanly('Note[^1]\n\n[^1]: The note.')).toBe(false);
        expect(splitsCleanly('# Plan\n\n[inline](https://example.com) and a [bracket]: not at line start')).toBe(true);
    });
});
