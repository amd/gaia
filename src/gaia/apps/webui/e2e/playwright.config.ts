// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * First-run setup, walked for real: this checkout's backend and `gaia init`
 * against a fake Lemonade, driven through the served UI in Chromium.
 *
 *   npx playwright test -c e2e/playwright.config.ts
 *
 * Nothing here is mocked in the browser, unlike visual/. Each test starts its
 * own backend and fake on free ports with an empty home (e2e/harness.ts), so
 * tests can run side by side. setup.journey.ts runs in English and Arabic;
 * server.journey.ts, whose limits don't depend on the language, in English.
 *
 * Environment:
 *   GAIA_E2E_PYTHON      Python with GAIA installed (default: python)
 *   GAIA_E2E_PYTHONPATH  checkout's src and hub agent, when GAIA is installed elsewhere
 *   GAIA_E2E_UI_DIST     built UI to serve (default: this checkout's dist)
 *   GAIA_E2E_BASE_URL    run only installed.journey.ts, against an app already running
 *   GAIA_E2E_HUB_MIRROR  a folder from installer/headless/hub_mirror.py, served as the
 *                        hub so no test downloads the assistant live (unset: the live hub)
 *   GAIA_E2E_HUB_PORT    the port it is served on (default 18731)
 *   GAIA_E2E_TIMEOUT_MINUTES  one test's limit (default 8)
 *   GAIA_E2E_STEP_MINUTES     one setup step's limit (default 5); a real model
 *                        download on real hardware needs far longer than the fake's
 *   GAIA_VISUAL_CHROMIUM a Chromium or Chrome binary, as in visual/
 */

import { defineConfig } from '@playwright/test';

import type { JourneyOptions } from './harness';
import { HUB_MIRROR, HUB_MIRROR_PORT } from './hub';

const installed = !!process.env.GAIA_E2E_BASE_URL;
const executablePath = process.env.GAIA_VISUAL_CHROMIUM || undefined;
const python = process.env.GAIA_E2E_PYTHON || 'python';

export default defineConfig<JourneyOptions>({
    testDir: '.',
    testMatch: installed ? 'installed.journey.ts' : ['setup.journey.ts', 'server.journey.ts'],
    outputDir: 'test-results/output',
    // A real model download takes far longer than the fake's: GAIA_E2E_TIMEOUT_MINUTES.
    timeout: Number(process.env.GAIA_E2E_TIMEOUT_MINUTES || 8) * 60_000,
    expect: { timeout: 30_000 },
    // A retry would hide exactly what this suite exists to find.
    retries: 0,
    forbidOnly: !!process.env.CI,
    fullyParallel: true,
    workers: process.env.CI ? 2 : 3,
    reporter: [['list'], ['html', { outputFolder: 'test-results/report', open: 'never' }]],
    use: {
        viewport: { width: 1280, height: 860 },
        deviceScaleFactor: 1,
        launchOptions: { executablePath },
        // Without these a missing element waits out the whole test.
        actionTimeout: 60_000,
        navigationTimeout: 60_000,
        screenshot: 'only-on-failure',
        trace: 'retain-on-failure',
    },
    webServer:
        HUB_MIRROR && !installed
            ? {
                  command: `"${python}" -m http.server ${HUB_MIRROR_PORT} --bind 127.0.0.1 --directory "${HUB_MIRROR}"`,
                  url: `http://127.0.0.1:${HUB_MIRROR_PORT}/index.json`,
                  reuseExistingServer: false,
                  // A busy macOS runner has taken over a minute to start it.
                  timeout: 240_000,
                  stdout: 'ignore',
              }
            : undefined,
    projects: [
        { name: 'en', use: { lang: 'en' } },
        { name: 'ar', use: { lang: 'ar' }, testIgnore: 'server.journey.ts' },
    ],
});
