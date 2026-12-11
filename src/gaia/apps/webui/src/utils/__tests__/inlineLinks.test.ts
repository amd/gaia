// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { stripInlineLinks } from '../inlineLinks';

describe('stripInlineLinks', () => {
    it('keeps link text and target by default and keeps image alt text', () => {
        expect(stripInlineLinks('See [docs](https://x.test/a) and ![chart](p.png).')).toBe(
            'See docs (https://x.test/a) and chart.',
        );
    });

    it('can keep only labels and drop images', () => {
        expect(stripInlineLinks('[docs](https://x.test/a) and ![chart](p.png)', { link: 'label', image: 'drop' })).toBe(
            'docs and ',
        );
    });

    it('treats an empty label as a link only when asked', () => {
        expect(stripInlineLinks('[](target)')).toBe('[](target)');
        expect(stripInlineLinks('[](target)', { allowEmptyLink: true })).toBe(' (target)');
        expect(stripInlineLinks('[](target)', { allowEmptyLink: true, link: 'label' })).toBe('');
    });

    it('leaves malformed links alone and resolves a nested one to its inner link', () => {
        expect(stripInlineLinks('See [docs](https://x.test/a')).toBe('See [docs](https://x.test/a');
        expect(stripInlineLinks('[a [b](u)')).toBe('[a b (u)');
        expect(stripInlineLinks('[a [b](x) c](y')).toBe('[a b (x) c](y');
        expect(stripInlineLinks('[](u [b](v))')).toBe('[](u b (v))');
    });

    it('keeps a label whose brackets balance', () => {
        expect(stripInlineLinks('[report[1].pdf](u)', { link: 'label' })).toBe('report[1].pdf');
        expect(stripInlineLinks('[[a]](u)', { link: 'label' })).toBe('[a]');
    });

    it('does not treat a link after a bang-labeled link as an image', () => {
        expect(stripInlineLinks('[!](u)[x](v)')).toBe('! (u)x (v)');
        expect(stripInlineLinks('[!](u)[x](v)', { link: 'label' })).toBe('!x');
        expect(stripInlineLinks('[!]()[x](v)')).toBe('!x (v)');
        expect(stripInlineLinks('![!](u)[x](v)', { image: 'drop', link: 'label' })).toBe('x');
        expect(stripInlineLinks('[!](u)![x](v)', { image: 'drop', link: 'label' })).toBe('!');
        expect(stripInlineLinks('!![x](v)')).toBe('!x');
        expect(stripInlineLinks('!![x](v)', { image: 'drop' })).toBe('!');
    });

    it('scans bracket-heavy text in linear time', () => {
        const brackets = '['.repeat(100_000);
        const started = performance.now();
        expect(stripInlineLinks(brackets)).toBe(brackets);
        expect(stripInlineLinks('[]('.repeat(33_000))).toBe('[]('.repeat(33_000));
        expect(performance.now() - started).toBeLessThan(1000);
    });

    it('strips many images in linear time', () => {
        const images = '![a](b)'.repeat(12_000);
        const started = performance.now();
        expect(stripInlineLinks(images)).toBe('a'.repeat(12_000));
        expect(performance.now() - started).toBeLessThan(1000);
    });
});
