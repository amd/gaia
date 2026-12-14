// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// What the user typed keeps its indentation; markdown in it renders as before.

import { describe, expect, it } from 'vitest';
import { render } from '@testing-library/react';
import { RenderedContent } from '../MessageBubble';

const CODE = 'Why does this crash?\n\ndef average(items):\n    total = 0\n    for item in items:\n        total += item\n\nprint(average([]))';

function shown(content: string, keepIndent = true) {
    return render(<RenderedContent content={content} keepIndent={keepIndent} />).container;
}

const lines = (c: HTMLElement) => [...c.querySelectorAll('p.md-p')].map((p) => p.innerHTML.split(/<br>\n?/).map((l) => l.replace(/<[^>]+>/g, '')));

describe('indentation in your own message', () => {
    it('keeps the leading spaces of each pasted line', () => {
        expect(lines(shown(CODE))[1]).toEqual([
            'def average(items):', '    total = 0', '    for item in items:', '        total += item',
        ]);
    });

    it('keeps spaces before inline markup that starts a line', () => {
        expect(lines(shown('a\n   **b**'))[0]).toEqual(['a', '   b']);
    });

    it('drops them when not asked to (an answer)', () => {
        expect(lines(shown(CODE, false))[1]).toEqual(['def average(items):', 'total = 0', 'for item in items:', 'total += item']);
    });

    it('still renders markdown in the message', () => {
        const c = shown('# Title\n\n**bold** and `code`\n\n- one\n- two\n\n```\n  fenced\n```');
        expect(c.querySelector('strong')?.textContent).toBe('bold');
        expect(c.querySelector('code')?.textContent).toBe('code');
        expect(c.querySelectorAll('li')).toHaveLength(2);
        expect(c.querySelector('pre')?.textContent).toContain('  fenced');
        expect(c.querySelectorAll('br')).toHaveLength(0);
    });
});
