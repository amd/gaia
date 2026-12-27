// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { Theme } from './theme';

/** The default look (index.css), a palette from palettes.css, or the user's own colors. */
export type PaletteId =
    | 'default' | 'brass' | 'stone' | 'marble' | 'glacier' | 'forest' | 'sage' | 'basalt' | 'gold' | 'dusk' | 'custom';

export interface PaletteInfo {
    id: PaletteId;
    name: string;
    /** Canvas and accent in light, accent in dark: enough to recognize it in a picker. */
    swatch: [string, string, string];
}

export const PALETTES: PaletteInfo[] = [
    { id: 'default', name: 'Slate', swatch: ['#F2F1EE', '#0E7A75', '#7FD3CC'] },
    { id: 'brass', name: 'Slate and brass', swatch: ['#F2F1EE', '#A58552', '#D9B77C'] },
    { id: 'stone', name: 'Stone and ink', swatch: ['#FAFAF9', '#2B2B29', '#E4E4E0'] },
    { id: 'marble', name: 'Blue marble', swatch: ['#F8FAFC', '#1F5FA8', '#5B9BE6'] },
    { id: 'glacier', name: 'Glacier', swatch: ['#F7FAFA', '#2C6E78', '#5FB4BF'] },
    { id: 'forest', name: 'Forest floor', swatch: ['#F8F9F7', '#3A6B48', '#7DBA8C'] },
    { id: 'sage', name: 'Sage and mist', swatch: ['#F9F9F7', '#5E7A63', '#9BB5A0'] },
    { id: 'basalt', name: 'Basalt and lichen', swatch: ['#F8F8F6', '#6B7A2E', '#B4C36A'] },
    { id: 'gold', name: 'Graphite and gold', swatch: ['#F7F7F8', '#D9A300', '#F2C230'] },
    { id: 'dusk', name: 'Dusk', swatch: ['#F9F9FB', '#4F5A9C', '#97A1E0'] },
];

export const PALETTE_IDS = new Set<string>([...PALETTES.map((p) => p.id), 'custom']);

/** Two colors the user picks; every other token is derived from them. */
export interface CustomColors {
    /** Buttons, links, focus and the active chat. */
    accent: string;
    /** The tint the grays lean toward. */
    base: string;
}

export const DEFAULT_CUSTOM: CustomColors = { accent: '#1F5FA8', base: '#6B7A8C' };

const HEX = /^#[0-9a-fA-F]{6}$/;
export const isHexColor = (v: unknown): v is string => typeof v === 'string' && HEX.test(v);

type RGB = [number, number, number];
const rgb = (h: string): RGB => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16)) as RGB;
const hex = (c: RGB) => '#' + c.map((v) => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, '0')).join('').toUpperCase();
/** `t` of `b` mixed into `a`. */
export const mix = (a: string, b: string, t: number) => { const x = rgb(a), y = rgb(b); return hex([0, 1, 2].map((i) => x[i] + (y[i] - x[i]) * t) as RGB); };
const channel = (v: number) => { const s = v / 255; return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4; };
const luminance = (h: string) => { const [r, g, b] = rgb(h).map(channel); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
export function contrast(a: string, b: string): number {
    const [hi, lo] = [luminance(a), luminance(b)].sort((p, q) => q - p);
    return (hi + 0.05) / (lo + 0.05);
}
/** Move `fg` toward `toward` until it clears `target` against every background. */
function ensure(fg: string, bgs: string[], target: number, toward: string): string {
    let out = fg;
    for (let t = 0.02; Math.min(...bgs.map((b) => contrast(out, b))) < target && t <= 1; t += 0.02) out = mix(fg, toward, t);
    return out;
}
const rgba = (h: string, a: number) => { const [r, g, b] = rgb(h); return `rgba(${r}, ${g}, ${b}, ${a})`; };

/** The mix of `base` toward `toward` that sits `ratio`:1 from `base`. */
function step(base: string, ratio: number, toward: string): string {
    let lo = 0, hi = 1;
    for (let i = 0; i < 40; i++) {
        const mid = (lo + hi) / 2;
        if (contrast(base, mix(base, toward, mid)) < ratio) lo = mid; else hi = mid;
    }
    return mix(base, toward, hi);
}

/** The luminance a dark page is lifted to, so black leaves room for a darker sidebar. */
const DARK_PAGE_LUM = 0.0135;

/**
 * The tokens palettes.css sets, derived from two colors: the same three layers
 * (ground, raised, selected) as scripts/gen_palettes.py, with text held to 4.5:1.
 */
export function deriveCustomTokens(c: CustomColors, theme: Theme): Record<string, string> {
    const dark = theme === 'dark';
    const far = dark ? '#FFFFFF' : '#000000';
    const text = dark ? mix('#ECECEC', c.base, 0.06) : mix('#1B1B1B', c.base, 0.12);
    const tint = dark ? text : mix('#5E5E5E', c.base, 0.18);
    // As dark as every other palette's page, whichever tint was picked: from black toward it.
    const bg = !dark ? step('#FFFFFF', 1.13, tint) : step('#000000', (DARK_PAGE_LUM + 0.05) / 0.05, mix('#555555', c.base, 0.3));
    const side = dark ? step(bg, 1.13, '#000000') : step(bg, 1.13, tint);
    const card = dark ? step(bg, 1.25, text) : '#FFFFFF';
    const [secondary, tertiary, hover, active] = (dark ? [1.12, 1.34, 1.42, 1.56] : [1.05, 1.1, 1.08, 1.18]).map((r) => step(bg, r, tint));
    const selected = dark ? active : '#FFFFFF';
    const recessed = step(bg, 1.06, dark ? '#000000' : tint);
    const surfaces = [bg, side, card, hover, secondary, tertiary, recessed, active, selected];
    const muted = ensure(dark ? mix('#A3A3A3', c.base, 0.12) : mix('#5E5E5E', c.base, 0.18), surfaces, 4.6, far);
    const border = ensure(step(dark ? bg : side, dark ? 1.55 : 1.35, text), [bg], 1.52, far);
    const control = ensure(mix(bg, text, 0.4), [bg, card, side], 3.05, far);
    // A dark accent on a dark canvas, or a pale one on a light canvas, is lifted until it reads.
    const solid = ensure(c.accent, [bg], 3, far);
    const accentText = ensure(solid, [bg, card, side, selected], 4.6, far);
    const fill = mix(card, solid, dark ? 0.22 : 0.14);
    const fillHover = mix(card, solid, dark ? 0.3 : 0.22);
    return {
        '--bg-primary': bg, '--bg-secondary': secondary, '--bg-tertiary': tertiary,
        '--bg-sidebar': side, '--bg-input': card, '--bg-card': card, '--bg-hover': hover,
        '--bg-active': active, '--bg-selected': selected, '--bg-user-msg': card, '--bg-recessed': recessed,
        '--text-primary': text, '--text-secondary': muted, '--text-muted': muted,
        '--border': border, '--border-light': step(card, 1.55, text), '--border-recessed': step(recessed, 1.55, text),
        '--border-control': control,
        '--accent': accentText, '--accent-light': mix(solid, '#FFFFFF', 0.18), '--accent-solid': solid,
        '--accent-dim': rgba(solid, 0.16), '--accent-dim2': rgba(solid, 0.08),
        '--accent-selection': rgba(solid, 0.26), '--accent-ring': rgba(solid, 0.38),
        '--accent-fill': fill, '--accent-fill-text': ensure(accentText, [fill, fillHover], 4.6, far),
        '--accent-fill-hover': fillHover,
        '--tint-subtle': rgba(text, 0.03), '--tint-hover': rgba(text, dark ? 0.07 : 0.05),
        ...(dark ? { '--text-inverse': bg, '--switch-knob': text } : {}),
    };
}
