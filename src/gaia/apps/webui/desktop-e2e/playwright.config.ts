// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * The desktop app itself: this checkout's main.cjs in a real Electron, with
 * this checkout's backend, in an empty home. Nothing in the app is mocked;
 * main-hooks.cjs records what would leave the app (links, native dialogs).
 *
 *   npm run test:desktop      (Linux without a display: under xvfb-run -a)
 *
 * Environment:
 *   GAIA_DESKTOP_E2E_GAIA        the gaia program to run (default: gaia on PATH)
 *   GAIA_DESKTOP_E2E_PYTHONPATH  checkout's src, when gaia is installed elsewhere
 *   GAIA_DESKTOP_E2E_SCREENS     where window screenshots go (default: test-results/screens)
 */

import { defineConfig } from '@playwright/test';

export default defineConfig({
    testDir: '.',
    testMatch: '*.desktop.ts',
    outputDir: 'test-results/output',
    timeout: 8 * 60_000,
    expect: { timeout: 60_000 },
    // A retry would hide exactly what this suite exists to find.
    retries: 0,
    forbidOnly: !!process.env.CI,
    // Each test owns a real window; side by side they fight over focus.
    workers: 1,
    reporter: [['list']],
});
