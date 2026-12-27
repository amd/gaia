// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Formulas in an answer are drawn, not shown as LaTeX source (#7359), while
 * dollar amounts and code stay exactly as written.
 */

import { render } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { MessageBubble } from '../MessageBubble';
import { normalizeMathDelimiters } from '../../utils/mathDelimiters';
import type { Message } from '../../types';

vi.mock('../../services/api');

function renderAnswer(content: string) {
    const message: Message = { id: 1, session_id: 's', role: 'assistant', content, created_at: '', rag_sources: null };
    return render(<MessageBubble message={message} />);
}

const formulas = (c: HTMLElement) => Array.from(c.querySelectorAll('.md-math'));

describe('maths in an answer', () => {
    it('draws a display formula and an inline one', () => {
        const { container } = renderAnswer(
            'The ratio is\n\n$$R = \\frac{C_{\\text{row}}}{C_{\\text{col}}} \\approx \\frac{W}{w}$$\n\nso $R \\approx 12.5$ here.',
        );
        const shown = formulas(container);
        expect(shown).toHaveLength(2);
        expect(shown[0].classList.contains('md-math-display')).toBe(true);
        expect(shown[0].querySelector('math mfrac')).not.toBeNull();
        expect(shown[1].querySelector('math')).not.toBeNull();
        expect(container.textContent).not.toContain('\\frac');
        expect(container.textContent).not.toContain('$');
    });

    it('reads \\( \\) and \\[ \\] too', () => {
        const { container } = renderAnswer('Inline \\(x^2\\) and\n\n\\[\ny = mx + b\n\\]');
        expect(formulas(container)).toHaveLength(2);
    });

    it('leaves money alone', () => {
        const { container } = renderAnswer('It costs $5 and $10, or $3.50 each.');
        expect(formulas(container)).toHaveLength(0);
        expect(container.textContent).toContain('It costs $5 and $10, or $3.50 each.');
    });

    it('draws a one-letter variable but not the price beside it', () => {
        const { container } = renderAnswer('It costs $5, where $n$ is the sequence length.');
        expect(formulas(container)).toHaveLength(1);
        expect(container.textContent).toContain('It costs $5, where');
        expect(container.textContent).not.toContain('$n$');
    });

    it('leaves code alone', () => {
        const { container } = renderAnswer('Run `echo $HOME_{x}$` then\n\n```sh\nprice=$((a^b))\necho \\(x\\)\n```');
        expect(formulas(container)).toHaveLength(0);
        expect(container.querySelector('.code-block code')?.textContent).toBe('price=$((a^b))\necho \\(x\\)');
    });

    it('shows a formula that does not parse as its source, not nothing', () => {
        const { container } = renderAnswer('Broken: $$\\frac{1}{$$');
        expect(formulas(container)).toHaveLength(1);
        expect(container.textContent).toContain('\\frac{1}{');
    });

    it('draws two formulas written on one line as two', () => {
        const { container } = renderAnswer('$$a^2$$ and $$b^2$$');
        const shown = formulas(container);
        expect(shown).toHaveLength(2);
        expect(container.textContent).not.toContain('$$');
    });

    it('keeps a formula under a numbered step inside the list', () => {
        const { container } = renderAnswer('1. Compute:\n   $$x^2$$\n2. Next');
        expect(container.querySelectorAll('ol')).toHaveLength(1);
        expect(container.querySelectorAll('ol > li')).toHaveLength(2);
        expect(container.querySelector('ol > li .md-math')).not.toBeNull();
    });
});

describe('normalizeMathDelimiters', () => {
    it.each([
        ['$x$ alone', '$$x$$ alone'],
        ['where $n$ is the length', 'where $$n$$ is the length'],
        ['$5 and $x$', '$5 and $$x$$'],
        ['costs $a', 'costs $a'],
        ['$A$ and $B$', '$$A$$ and $$B$$'],
        ['$5$ stays', '$5$ stays'],
        ['$ab$ stays', '$ab$ stays'],
        ['so $a_1 + b$ holds', 'so $$a_1 + b$$ holds'],
        ['escaped \\$x^2$ stays', 'escaped \\$x^2$ stays'],
        ['\\[E = mc^2\\]', '$$\nE = mc^2\n$$'],
        ['   $$x^2$$', '   $$\n   x^2\n   $$'],
        ['   \\[', '   $$'],
        ['$$a$$ and $$b$$', '$$a$$ and $$b$$'],
        ['\\[a\\] and \\[b\\]', '$$a$$ and $$b$$'],
    ])('%s', (input, output) => {
        expect(normalizeMathDelimiters(input)).toBe(output);
    });
});
