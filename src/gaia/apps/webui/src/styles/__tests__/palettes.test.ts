// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Every color palette (palettes.css) and every custom color pick stays readable:
 * text clears 4.5:1 on the surfaces it sits on, the accent reads as text on
 * the canvas and inside its own tinted buttons, and rules stay visible.
 */

import { describe, expect, it } from 'vitest';
import {
    PALETTES,
    applyPalette,
    contrast,
    deriveCustomThemeTokens,
    deriveCustomTokens,
    resolveCustomThemeVariant,
    type CustomColors,
} from '../../utils/palette';
import type { CustomTheme } from '../../types';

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
    const surfaces = ['--bg-primary', '--bg-secondary', '--bg-tertiary', '--bg-sidebar', '--bg-card', '--bg-hover', '--bg-active', '--bg-recessed'];
    for (const bg of surfaces) {
        need('--text-primary', bg, 4.5);
        need('--text-secondary', bg, 4.5);
        need('--text-muted', bg, 4.5);
    }
    for (const bg of ['--bg-primary', '--bg-card', '--bg-sidebar']) {
        need('--accent', bg, 4.5);
        need('--border', bg, 1.5);
    }
    need('--accent-fill-text', '--accent-fill', 4.5);
    need('--accent-fill-text', '--accent-fill-hover', 4.5);
    need('--accent-solid', '--bg-primary', 3);
    return problems;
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
        expect(readabilityProblems(block(PALETTES_CSS, sel))).toEqual([]);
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
        expect(readabilityProblems(deriveCustomTokens(colors, theme))).toEqual([]);
    });
});

describe('custom theme bundles', () => {
    const HOSTILE_THEMES: CustomTheme[] = [
        {
            id: 'low-contrast-dark',
            label: 'Low Contrast Dark',
            mode: 'dark',
            seeds: { background: '#111111', foreground: '#222222', primary: '#181818', border: '#131313' },
            swatch: ['#111111', '#181818', '#222222'],
            wallpapers: {},
            warnings: [],
        },
        {
            id: 'bright-light',
            label: 'Bright Light',
            mode: 'light',
            seeds: { background: '#FFFFFF', foreground: '#EEEEEE', primary: '#FFFF00', border: '#FEFEFE' },
            swatch: ['#FFFFFF', '#FFFF00', '#EEEEEE'],
            wallpapers: {},
            warnings: [],
        },
        {
            id: 'with-extras',
            label: 'With Extras',
            mode: 'dark',
            seeds: {
                background: '#0F172A',
                foreground: '#E2E8F0',
                primary: '#38BDF8',
                codeBackground: '#020617',
                codeForeground: '#F8FAFC',
                success: '#4ADE80',
                warning: '#FACC15',
                error: '#F87171',
            },
            swatch: ['#0F172A', '#38BDF8', '#E2E8F0'],
            wallpapers: {},
            warnings: [],
        },
    ];

    it.each(HOSTILE_THEMES.flatMap((t) => [[t, 'light'], [t, 'dark']] as const))(
        'keeps $id readable in %s',
        (themeDef, mode) => {
            expect(readabilityProblems(deriveCustomThemeTokens(themeDef, mode))).toEqual([]);
        },
    );

    it('resolves a paired light/dark sibling sharing the same label', () => {
        const dark: CustomTheme = {
            id: 'oregon-dark',
            label: 'Oregon',
            mode: 'dark',
            seeds: { background: '#102018', primary: '#58B37C' },
            swatch: ['#102018', '#58B37C', '#ECF3EE'],
            wallpapers: {},
            warnings: [],
        };
        const light: CustomTheme = {
            id: 'oregon-light',
            label: 'Oregon',
            mode: 'light',
            seeds: { background: '#F4F8F5', primary: '#2D6A4F' },
            swatch: ['#F4F8F5', '#2D6A4F', '#14261C'],
            wallpapers: {},
            warnings: [],
        };
        expect(resolveCustomThemeVariant([dark, light], 'oregon-dark', 'light')?.id).toBe('oregon-light');
        expect(resolveCustomThemeVariant([dark, light], 'oregon-light', 'dark')?.id).toBe('oregon-dark');
        expect(resolveCustomThemeVariant([dark], 'oregon-dark', 'light')?.id).toBe('oregon-dark');
    });

    it('clears extra inline tokens when reverting to default', () => {
        const withExtras = HOSTILE_THEMES[2];
        applyPalette('theme:with-extras', { accent: '#1F5FA8', base: '#6B7A8C' }, 'dark', withExtras);
        expect(document.documentElement.dataset.palette).toBe('theme:with-extras');
        expect(document.documentElement.style.getPropertyValue('--bg-code')).toBe('#020617');

        applyPalette('default', { accent: '#1F5FA8', base: '#6B7A8C' }, 'dark');
        expect(document.documentElement.dataset.palette).toBeUndefined();
        expect(document.documentElement.style.getPropertyValue('--bg-code')).toBe('');
        expect(document.documentElement.style.getPropertyValue('--accent-solid')).toBe('');
    });
});
