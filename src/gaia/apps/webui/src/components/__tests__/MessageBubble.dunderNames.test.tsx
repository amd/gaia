// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Names like `__init__.py` in prose keep their underscores (remarkDunderNames).

import { describe, expect, it } from 'vitest';
import { render } from '@testing-library/react';
import { RenderedContent } from '../MessageBubble';

function md(content: string) {
    const { container } = render(<RenderedContent content={content} />);
    return container;
}

describe('underscore names in an answer', () => {
    it('keeps a path with __init__.py whole', () => {
        const c = md('Error in src/gaia/__init__.py at line 3');
        expect(c.textContent).toContain('src/gaia/__init__.py');
        expect(c.querySelector('strong')).toBeNull();
    });

    it('keeps a bare __init__.py and __main__.py', () => {
        const c = md('Edit __init__.py and __main__.py.');
        expect(c.textContent).toContain('__init__.py and __main__.py');
        expect(c.querySelector('strong')).toBeNull();
    });

    it('keeps a Windows path and a single-underscore name', () => {
        const c = md('See C:\\repo\\pkg\\__init__.py and a/_private_.txt');
        expect(c.textContent).toContain('\\pkg\\__init__.py');
        expect(c.textContent).toContain('a/_private_.txt');
        expect(c.querySelector('strong, em')).toBeNull();
    });

    it('still bolds and italicises ordinary emphasis', () => {
        const c = md('A __bold phrase__, **stars**, _italic_ and *more*.');
        expect([...c.querySelectorAll('strong')].map((n) => n.textContent)).toEqual(['bold phrase', 'stars']);
        expect([...c.querySelectorAll('em')].map((n) => n.textContent)).toEqual(['italic', 'more']);
    });

    it('still bolds a standalone __word__ with no path beside it', () => {
        const c = md('This is __important__ to know.');
        expect(c.querySelector('strong')?.textContent).toBe('important');
    });

    it('still renders ___bold italic___ without stray underscores', () => {
        const c = md('This is ___vital___ to know.');
        expect(c.querySelector('strong')).not.toBeNull();
        expect(c.querySelector('em')).not.toBeNull();
        expect(c.textContent).toBe('This is vital to know.');
    });

    it('leaves code spans alone', () => {
        const c = md('Run `python -m pkg.__main__` now.');
        expect(c.querySelector('code')?.textContent).toBe('python -m pkg.__main__');
    });
});
