// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * Interaction-speed bench for the Agent UI: real clicks and keystrokes on the
 * production build, every /api call answered in the page, CPU throttled.
 *
 *   npm run perf                       # prints a table, writes visual/perf-results/<label>.json
 *   PERF_LABEL=after npm run perf
 *   PERF_DIST=<dir> PERF_LABEL=before npx playwright test -c visual/perf.playwright.config.ts   # bench another build
 *
 * A local tool: its timings depend on the machine. The tests tagged @gate compare
 * two runs on one machine instead, and gate pull requests:
 *
 *   npm run perf:gate
 */

import { defineConfig } from '@playwright/test';

const PORT = Number(process.env.GAIA_VISUAL_PORT ?? 5316);
// Bench a build kept elsewhere (say, main's) against this one without rebuilding.
const outDir = process.env.PERF_DIST ? ` --outDir "${process.env.PERF_DIST}"` : '';

export default defineConfig({
    testDir: '.',
    testMatch: '*.bench.ts',
    outputDir: 'test-results',
    workers: 1,
    fullyParallel: false,
    timeout: 240_000,
    reporter: [['list']],
    use: {
        baseURL: `http://127.0.0.1:${PORT}`,
        viewport: { width: 1440, height: 900 },
        deviceScaleFactor: 1,
        colorScheme: 'light',
        launchOptions: { executablePath: process.env.GAIA_VISUAL_CHROMIUM || undefined },
    },
    webServer: {
        command: `npx vite preview --config visual/preview.config.ts --port ${PORT} --strictPort --host 127.0.0.1${outDir}`,
        cwd: '..',
        url: `http://127.0.0.1:${PORT}`,
        reuseExistingServer: false,
        timeout: 60_000,
    },
});
