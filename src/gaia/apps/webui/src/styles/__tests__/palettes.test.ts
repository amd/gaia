// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Every color palette (palettes.css) and every custom color pick stays readable:
 * text clears 4.5:1 on the surfaces it sits on, the accent reads as text on
 * the canvas and inside its own tinted buttons, and rules stay visible.
 */

import { describe, expect, it } from 'vitest';
import { PALETTES, contrast, deriveCustomTokens, type CustomColors } from '../../utils/palette';

const PALETTES_CSS = Object.values(
    import.meta.glob('/src/styles/palettes.css', { query: '?raw', import: 'default', eager: true }),
)[0] as string;
const INDEX_CSS = Object.values(
    import.meta.glob('/src/styles/index.css', { query: '?raw', import: 'default', eager: true }),
)[0] as string;

/** `{ --token: value }` declared inside the rule whose selector is exactly `selector`. */
function block(css: string, selector: string): Record<string, string> {
    const at = css.indexOf(`${selector} {`);
    if (at < 0) throw new Error(`palettes.css has no "${selector}" block`);
    const body = css.slice(css.indexOf('{', at) + 1, css.indexOf('}', at));
    return Object.fromEntries([...body.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]));
}

type Tokens = Record<string, string>;

function readabilityProblems(t: Tokens): string[] {
    const problems: string[] = [];
    const need = (fg: string, bg: string, floor: number) => {
        const ratio = contrast(t[fg], t[bg]);
        if (ratio < floor) problems.push(`${fg} on ${bg}: ${ratio.toFixed(2)} < ${floor}`);
    };
    const surfaces = ['--bg-primary', '--bg-secondary', '--bg-tertiary', '--bg-sidebar', '--bg-card', '--bg-hover', '--bg-active', '--bg-selected', '--bg-recessed'];
    for (const bg of surfaces) {
        need('--text-primary', bg, 4.5);
        need('--text-secondary', bg, 4.5);
        need('--text-muted', bg, 4.5);
    }
    for (const bg of ['--bg-primary', '--bg-card', '--bg-sidebar']) {
        need('--accent', bg, 4.5);
        // The edge of what you type in or press.
        need('--border-control', bg, 3);
    }
    need('--border', '--bg-primary', 1.5);
    need('--border-light', '--bg-card', 1.5);
    need('--border-recessed', '--bg-recessed', 1.5);
    need('--accent-fill-text', '--accent-fill', 4.5);
    need('--accent-fill-text', '--accent-fill-hover', 4.5);
    need('--accent-solid', '--bg-primary', 3);
    return problems;
}

/** The steps between ground, raised and selected, so no palette lets its layers run together. */
function layerProblems(t: Tokens, dark: boolean): string[] {
    const steps: [string, string, number][] = dark
        ? [['--bg-sidebar', '--bg-primary', 1.1], ['--bg-card', '--bg-primary', 1.24], ['--bg-hover', '--bg-card', 1.1], ['--bg-selected', '--bg-sidebar', 1.5]]
        : [['--bg-sidebar', '--bg-primary', 1.12], ['--bg-card', '--bg-primary', 1.12], ['--bg-hover', '--bg-card', 1.1], ['--bg-selected', '--bg-sidebar', 1.25]];
    return steps.map(([a, b, floor]) => ({ a, b, floor, ratio: contrast(t[a], t[b]) }))
        .filter(({ ratio, floor }) => ratio < floor)
        .map(({ a, b, floor, ratio }) => `${a} against ${b}: ${ratio.toFixed(2)} < ${floor}`);
}

const HUES = ['--hue-coral', '--hue-rose', '--hue-violet', '--hue-sky', '--hue-teal', '--hue-moss',
    '--accent-blue', '--accent-yellow', '--accent-green', '--danger'];

/** Status words are text, and the place icons sit beside them, so all of them clear the text floor. */
function hueProblems(t: Tokens, theme: 'light' | 'dark'): string[] {
    const base = block(INDEX_CSS, theme === 'dark' ? '[data-theme="dark"]' : ':root');
    return HUES.flatMap((hue) => ['--bg-sidebar', '--bg-primary', '--bg-card', '--bg-selected']
        .filter((bg) => contrast(base[hue], t[bg]) < 4.5)
        .map((bg) => `${hue} on ${bg}: ${contrast(base[hue], t[bg]).toFixed(2)}`));
}

const PALETTE_IDS = PALETTES.map((p) => p.id).filter((id) => id !== 'default');

describe('built-in palettes', () => {
    it('defines a light and a dark block for every palette the picker offers', () => {
        for (const id of PALETTE_IDS) {
            expect(() => block(PALETTES_CSS, `:root[data-palette="${id}"]`), id).not.toThrow();
            expect(() => block(PALETTES_CSS, `:root[data-palette="${id}"][data-theme="dark"]`), id).not.toThrow();
        }
    });

    it.each(PALETTE_IDS.flatMap((id) => [[id, 'light'], [id, 'dark']]))('keeps %s readable in %s', (id, theme) => {
        const sel = theme === 'dark' ? `:root[data-palette="${id}"][data-theme="dark"]` : `:root[data-palette="${id}"]`;
        const tokens = block(PALETTES_CSS, sel);
        expect(readabilityProblems(tokens)).toEqual([]);
        expect(layerProblems(tokens, theme === 'dark')).toEqual([]);
        expect(hueProblems(tokens, theme as 'light' | 'dark')).toEqual([]);
    });

    it.each(['light', 'dark'] as const)('keeps the default look readable and layered in %s', (theme) => {
        const tokens = block(INDEX_CSS, theme === 'dark' ? '[data-theme="dark"]' : ':root');
        expect(readabilityProblems(tokens)).toEqual([]);
        expect(layerProblems(tokens, theme === 'dark')).toEqual([]);
        expect(hueProblems(tokens, theme)).toEqual([]);
    });

    it.each(['light', 'dark'] as const)('keeps gold and yellow out of the default look in %s', (theme) => {
        const tokens = block(INDEX_CSS, theme === 'dark' ? '[data-theme="dark"]' : ':root');
        const hue = (h: string) => {
            const [r, g, b] = [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
            const max = Math.max(r, g, b), d = max - Math.min(r, g, b);
            if (!d) return -1;
            const at = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
            return (at * 60 + 360) % 360;
        };
        const gold = ['--accent', '--accent-light', '--accent-solid', '--accent-fill', '--accent-fill-text', '--accent-yellow']
            .filter((t) => hue(tokens[t]) >= 28 && hue(tokens[t]) <= 70);
        expect(gold).toEqual([]);
    });

    it('re-tints only tokens index.css declares', () => {
        const declared = new Set([...INDEX_CSS.matchAll(/(--[\w-]+)\s*:/g)].map((m) => m[1]));
        const unknown = [...PALETTES_CSS.matchAll(/(--[\w-]+)\s*:/g)].map((m) => m[1]).filter((t) => !declared.has(t));
        expect([...new Set(unknown)]).toEqual([]);
    });
});

describe('custom colors', () => {
    // Deliberately awkward picks: near-white and near-black accents, saturated
    // primaries, and tints that fight the accent.
    const PICKS: CustomColors[] = [
        { accent: '#FFFFFF', base: '#000000' },
        { accent: '#000000', base: '#FFFFFF' },
        { accent: '#FF0000', base: '#00FF00' },
        { accent: '#FFFF00', base: '#0000FF' },
        { accent: '#1F5FA8', base: '#6B7A8C' },
        { accent: '#E91E63', base: '#795548' },
        { accent: '#00BCD4', base: '#FF9800' },
        { accent: '#808080', base: '#808080' },
    ];

    it.each(PICKS.flatMap((c) => [[c, 'light'], [c, 'dark']] as const))('stays readable for %o in %s', (colors, theme) => {
        const tokens = deriveCustomTokens(colors, theme);
        expect(readabilityProblems(tokens)).toEqual([]);
        expect(layerProblems(tokens, theme === 'dark')).toEqual([]);
        expect(hueProblems(tokens, theme)).toEqual([]);
    });
});
