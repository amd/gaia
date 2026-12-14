// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { Theme } from './theme';

/** The default look (index.css), a palette from palettes.css, or the user's own colors. */
export type PaletteId =
    | 'default' | 'stone' | 'marble' | 'glacier' | 'forest' | 'sage' | 'basalt' | 'gold' | 'dusk' | 'custom';

export interface PaletteInfo {
    id: PaletteId;
    /** Canvas and accent in light, accent in dark: enough to recognize it in a picker. */
    swatch: [string, string, string];
}

export const PALETTES: PaletteInfo[] = [
    { id: 'default', swatch: ['#FAF9F7', '#B08D57', '#D4B47E'] },
    { id: 'stone', swatch: ['#FAFAF9', '#2B2B29', '#E4E4E0'] },
    { id: 'marble', swatch: ['#F8FAFC', '#1F5FA8', '#5B9BE6'] },
    { id: 'glacier', swatch: ['#F7FAFA', '#2C6E78', '#5FB4BF'] },
    { id: 'forest', swatch: ['#F8F9F7', '#3A6B48', '#7DBA8C'] },
    { id: 'sage', swatch: ['#F9F9F7', '#5E7A63', '#9BB5A0'] },
    { id: 'basalt', swatch: ['#F8F8F6', '#6B7A2E', '#B4C36A'] },
    { id: 'gold', swatch: ['#F7F7F8', '#D9A300', '#F2C230'] },
    { id: 'dusk', swatch: ['#F9F9FB', '#4F5A9C', '#97A1E0'] },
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
function ensure(fg: string, bgs: string[], target: number, toward: string, step = 0.02): string {
    let out = fg;
    for (let t = step; Math.min(...bgs.map((b) => contrast(out, b))) < target && t <= 1; t += step) out = mix(fg, toward, t);
    return out;
}
const rgba = (h: string, a: number) => { const [r, g, b] = rgb(h); return `rgba(${r}, ${g}, ${b}, ${a})`; };

/** Status washes from index.css (success, warning, info, danger), as [color, alpha]. */
const STATUS_WASHES = {
    light: [['#296D32', 0.08], ['#845600', 0.08], ['#1A5DBA', 0.08], ['#B4292E', 0.08]],
    dark: [['#5CC96E', 0.14], ['#E5B567', 0.14], ['#6FB4FF', 0.14], ['#F2787C', 0.14]],
} as const;

/** The tokens palettes.css sets, derived from two colors with text held to 4.5:1. */
export function deriveCustomTokens(c: CustomColors, theme: Theme): Record<string, string> {
    const dark = theme === 'dark';
    const far = dark ? '#FFFFFF' : '#000000';
    const bg = dark ? mix('#151515', c.base, 0.1) : mix('#FAFAFA', c.base, 0.06);
    const side = dark ? mix('#111111', c.base, 0.1) : mix('#F1F1F1', c.base, 0.1);
    const text = dark ? mix('#ECECEC', c.base, 0.06) : mix('#1B1B1B', c.base, 0.12);
    const card = dark ? mix(bg, text, 0.06) : '#FFFFFF';
    const hover = mix(bg, text, dark ? 0.09 : 0.06);
    const active = mix(bg, text, dark ? 0.14 : 0.1);
    const tertiary = mix(bg, text, dark ? 0.11 : 0.07);
    const secondary = mix(bg, side, 0.5);
    const recessed = dark ? mix(bg, '#000000', 0.15) : mix(bg, side, 0.8);
    const surfaces = [bg, side, card, hover, secondary, tertiary, recessed, active];
    // A dark accent on a dark canvas, or a pale one on a light canvas, is lifted until it reads.
    const solid = ensure(c.accent, [bg], 3, far);
    // Notices and the selected row paint a wash over the canvas or a card.
    const washes = [bg, card].flatMap((under) =>
        [...STATUS_WASHES[dark ? 'dark' : 'light'], [solid, 0.16] as const].map(([w, a]) => mix(under, w, a)));
    const muted = ensure(
        ensure(dark ? mix('#A3A3A3', c.base, 0.12) : mix('#5E5E5E', c.base, 0.18), surfaces, 4.6, far),
        washes, 4.5, text, 0.005);
    const border = ensure(mix(bg, text, dark ? 0.24 : 0.26), [bg, card, side], 1.6, far);
    const borderControl = ensure(border, [bg, card], 3, text, 0.005);
    const accentText = ensure(solid, [bg, card, side], 4.6, far);
    const fill = mix(card, solid, dark ? 0.22 : 0.14);
    const fillHover = mix(card, solid, dark ? 0.3 : 0.22);
    return {
        '--bg-primary': bg, '--bg-secondary': secondary, '--bg-tertiary': tertiary,
        '--bg-sidebar': side, '--bg-input': card, '--bg-card': card, '--bg-hover': hover,
        '--bg-active': active, '--bg-user-msg': card, '--bg-recessed': recessed,
        '--text-primary': text, '--text-secondary': muted, '--text-muted': muted,
        '--border': border, '--border-light': border, '--border-recessed': border, '--border-control': borderControl,
        '--accent': accentText, '--accent-light': mix(solid, '#FFFFFF', 0.18), '--accent-solid': solid,
        '--accent-dim': rgba(solid, 0.16), '--accent-dim2': rgba(solid, 0.08),
        '--accent-selection': rgba(solid, 0.26), '--accent-ring': rgba(solid, 0.38),
        '--accent-fill': fill, '--accent-fill-text': ensure(accentText, [fill, fillHover], 4.6, far),
        '--accent-fill-hover': fillHover,
        '--tint-subtle': rgba(text, 0.03), '--tint-hover': rgba(text, dark ? 0.06 : 0.05),
        ...(dark ? { '--text-inverse': bg, '--switch-knob': text } : {}),
    };
}
