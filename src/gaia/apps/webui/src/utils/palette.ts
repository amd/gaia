// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { CustomTheme } from '../types';
import type { Theme } from './theme';
import { syncTitleBar } from './theme';
import {
    CUSTOM_THEME_EXTRA_KEYS,
    DEFAULT_CUSTOM,
    deriveCustomThemeTokens,
    deriveCustomTokens,
    isCustomThemeSelection,
    type CustomColors,
    type PaletteId,
} from './palette.core';

export * from './palette.core';

const CUSTOM_KEYS = [
    ...new Set([
        ...Object.keys(deriveCustomTokens(DEFAULT_CUSTOM, 'dark')),
        ...CUSTOM_THEME_EXTRA_KEYS,
    ]),
];

/** Single writer for the palette, after the theme: custom colors and themes depend on light or dark. */
export function applyPalette(
    id: PaletteId,
    custom: CustomColors,
    theme: Theme,
    customTheme?: CustomTheme | null,
): void {
    const root = document.documentElement;
    for (const key of CUSTOM_KEYS) root.style.removeProperty(key);

    if (isCustomThemeSelection(id)) {
        if (customTheme) {
            root.dataset.palette = id;
            for (const [key, value] of Object.entries(deriveCustomThemeTokens(customTheme, theme))) {
                root.style.setProperty(key, value);
            }
        } else {
            delete root.dataset.palette;
        }
        syncTitleBar();
        return;
    }

    if (id === 'default') delete root.dataset.palette;
    else root.dataset.palette = id;
    if (id === 'custom') {
        for (const [key, value] of Object.entries(deriveCustomTokens(custom, theme))) root.style.setProperty(key, value);
    }
    syncTitleBar();
}
