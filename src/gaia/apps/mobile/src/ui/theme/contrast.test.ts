// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { contrast, DEFAULT_CUSTOM } from '@webui/utils/palette.core';

import { palettes, type ColorRole } from '../tokens/generated';
import { themeColors, type AppearancePaletteId, type Scheme } from './appearance';

// WCAG AA: 4.5 for body text, 3 for large text and UI.
const BODY = 4.5;
const UI = 3;

// The pairs the phone paints: text tones on the surfaces they sit on, and the fill roles with their labels.
const PAIRS: [ColorRole, ColorRole, number][] = [
    ['textPrimary', 'bgPrimary', BODY],
    ['textPrimary', 'bgCard', BODY],
    ['textPrimary', 'bgSidebar', BODY],
    ['textPrimary', 'bgUserMsg', BODY],
    ['textSecondary', 'bgPrimary', BODY],
    ['textSecondary', 'bgCard', BODY],
    ['textMuted', 'bgPrimary', BODY],
    ['textMuted', 'bgSidebar', BODY],
    ['accentFillText', 'accentFill', BODY],
    ['accent', 'bgPrimary', BODY],
    ['danger', 'bgPrimary', BODY],
    ['accentGreen', 'bgPrimary', BODY],
    ['accentYellow', 'bgPrimary', BODY],
    ['textCode', 'bgCode', BODY],
    ['textCodeDim', 'bgCode', UI],
    ['borderControl', 'bgPrimary', UI],
];

const palettesToCheck: AppearancePaletteId[] = ['default', 'custom', ...(Object.keys(palettes) as AppearancePaletteId[])];

describe('phone color pairs meet WCAG AA', () => {
    for (const palette of palettesToCheck) {
        for (const scheme of ['light', 'dark'] as Scheme[]) {
            it(`${palette} ${scheme}`, () => {
                const roles = themeColors(scheme, palette, DEFAULT_CUSTOM);
                const low = PAIRS.map(([fg, bg, min]) => ({ fg, bg, min, ratio: contrast(roles[fg], roles[bg]) })).filter((p) => p.ratio < p.min);
                expect(low).toEqual([]);
            });
        }
    }
});
