// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import { resolve } from 'path';

export default defineConfig({
    plugins: [react({ jsxImportSource: '@gaia/jsx' })],
    resolve: { alias: { '@gaia/jsx': resolve(__dirname, 'src/i18n/jsx') } },
    test: {
        environment: 'jsdom',
        globals: false,
        setupFiles: ['./src/test/setup.ts'],
        include: ['src/**/*.{test,spec}.{ts,tsx}'],
        css: true,
        // The transcript/polling suites render a full ChatView and step fake
        // timers; on a contended runner that overruns the 5s default and the
        // suite goes red on scheduling, not on behaviour.
        testTimeout: 30_000,
        hookTimeout: 30_000,
        // Off unless asked for (`vitest run --coverage`); CI turns it on for
        // main pushes, and util/coverage_areas.py reads the lcov report.
        coverage: {
            provider: 'v8',
            include: ['src/**/*.{ts,tsx}'],
            exclude: ['src/**/*.{test,spec}.{ts,tsx}', 'src/test/**', 'src/**/*.d.ts'],
            reporter: ['lcov', 'text-summary'],
            reportsDirectory: 'coverage',
        },
    },
    define: {
        __APP_VERSION__: JSON.stringify('0.0.0-test'),
    },
});
