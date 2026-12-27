// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * Text is slim by default and weight marks what stands out, so weights are
 * named: a rule picks --fw-text, --fw-title or --fw-strong, never a number.
 */
import { describe, expect, it } from 'vitest';

const CSS = import.meta.glob('/src/**/*.css', { query: '?raw', import: 'default', eager: true }) as Record<string, string>;
const TSX = import.meta.glob('/src/components/**/*.tsx', { query: '?raw', import: 'default', eager: true }) as Record<string, string>;
const INDEX = CSS['/src/styles/index.css'];

const RULES = Object.entries(CSS).flatMap(([path, source]) =>
    [...source.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((m) => ({
        path,
        selector: m[1].trim().replace(/\s+/g, ' '),
        body: m[2],
    })),
);
/** Pictures of a slide or a page, which keep the weights of the file they show. */
const PICTURES = /\.(?:sd-|doc-page)/;

describe('text weight', () => {
    it('is named, never a number of 500 or more', () => {
        const heavy = RULES.filter(
            (r) => !r.selector.startsWith('@font-face') && !PICTURES.test(r.selector)
                && /(?:font-weight|\bfont):\s*(?:[5-9]\d\d|bold)/.test(r.body),
        ).map((r) => `${r.path}  ${r.selector}`);
        for (const [path, source] of Object.entries(TSX)) {
            if (!path.includes('__tests__') && /fontWeight:\s*['"]?(?:[5-9]\d\d|bold)/.test(source)) heavy.push(path);
        }
        expect(heavy, 'use --fw-text, or --fw-title for a heading or a live number').toEqual([]);
    });

    it('is regular for plain text, with two clear steps above it', () => {
        const root = /:root\s*\{([\s\S]*?)\n\}/.exec(INDEX)![1];
        const step = (name: string) => Number(new RegExp(`--fw-${name}:\\s*(\\d+)`).exec(root)?.[1]);
        expect([step('text'), step('title'), step('strong')]).toEqual([400, 500, 600]);
    });

    it.each([
        '.sb-nav-item', '.sb-row-title', '.settings-label', '.btn-primary, .btn-secondary, .btn-danger',
        '.mem-knowledge-table th', '.usage-table thead th', '.md-table th', '.doc-name', '.connector-tile-name',
    ])('%s is plain text', (selector) => {
        const weights = RULES.filter((r) => r.selector === selector)
            .flatMap((r) => [...r.body.matchAll(/font-weight:\s*([^;]+)/g)].map((m) => m[1]));
        expect(weights).toEqual(['var(--fw-text)']);
    });

    it.each([
        ['.sb-row.is-unread .sb-row-title', 'strong'],
        ['.sb-row.is-active .sb-row-title', 'title'],
        ['.settings-pane-title', 'title'],
        ['.task-title', 'title'],
        ['.usage-kpi-value', 'title'],
    ])('%s still stands out', (selector, step) => {
        const weights = RULES.filter((r) => r.selector === selector)
            .flatMap((r) => [...r.body.matchAll(/font-weight:\s*([^;]+)/g)].map((m) => m[1]));
        expect(weights).toEqual([`var(--fw-${step})`]);
    });
});
