import { defineConfig } from '@playwright/test';
export default defineConfig({
    testDir: '.', testMatch: 'zz-combined.shots.ts', outputDir: 'test-results/zz', fullyParallel: true, timeout: 60_000,
    reporter: [['list']],
    use: { baseURL: process.env.SHOT_URL, deviceScaleFactor: 1, launchOptions: { executablePath: process.env.GAIA_VISUAL_CHROMIUM } },
});
