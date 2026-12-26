// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { loadAsync } from 'expo-font';

import { fontFiles } from '@/ui/theme/fonts';

/** Starts the downloads at app start so they overlap the saved-language read; useFonts in UIProvider reuses them and reports any failure. */
export function preloadFonts(): void {
    loadAsync(fontFiles).catch((err: unknown) => {
        console.error(`Preloading the UI fonts failed; the UI will retry: ${err instanceof Error ? err.message : String(err)}`);
    });
}
