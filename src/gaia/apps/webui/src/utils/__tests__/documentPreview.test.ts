// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { previewBlocks } from '../documentPreview';

describe('previewBlocks', () => {
    it('reads headings, lists, tables and wrapped paragraphs without their marks', () => {
        const source = '---\ntitle: x\n---\n# The **plan**\n\nOne line\nwrapped here.\n\n## Next\n- first\n2. second\n\n| Day | High |\n| --- | ---: |\n| Mon | 06:12 |\n\n```py\nx = 1\n```\n';
        expect(previewBlocks(source, true)).toEqual([
            { kind: 'title', text: 'The plan' },
            { kind: 'text', text: 'One line wrapped here.' },
            { kind: 'heading', text: 'Next' },
            { kind: 'item', text: 'first' },
            { kind: 'item', text: 'second' },
            { kind: 'text', text: 'Day · High' },
            { kind: 'text', text: 'Mon · 06:12' },
            { kind: 'code', text: 'x = 1' },
        ]);
    });

    it('shows a text file as it is, marks included', () => {
        expect(previewBlocks('# not a heading\n\n* star', false)).toEqual([{ kind: 'text', text: '# not a heading' }, { kind: 'text', text: '* star' }]);
    });

    it('stops at what fits on the page', () => {
        expect(previewBlocks('- x\n'.repeat(500), true)).toHaveLength(14);
        expect(previewBlocks('y'.repeat(5000), true)[0].text).toHaveLength(280);
        expect(previewBlocks('', true)).toEqual([]);
    });
});
