// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/** The user guide's screenshots, written to docs/images/agent-ui. Fixture data only. */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { expect, test, type Page } from '@playwright/test';

import { ANSWER_SESSION, NOW, mockApi, useLocale, useTheme } from './fixtures';
import { SETUP_SCENES, withSetup } from './setup-scenes';
import { withDocument, withFilePreviews } from './document-scenes';

const OUT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../../../docs/images/agent-ui');

let unhandled: string[] = [];

async function open(page: Page, hash = '', before?: (page: Page) => Promise<unknown>): Promise<void> {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.clock.setFixedTime(NOW);
    unhandled = await mockApi(page);
    // After the fixtures, so a scene's own answers win.
    await before?.(page);
    await useTheme(page, 'light');
    await page.goto(`/${hash}`);
    await page.evaluate(() => document.fonts.ready);
}

const shot = (page: Page, name: string) => page.screenshot({ path: path.join(OUT, `${name}.png`), animations: 'disabled', caret: 'hide' });

test.afterEach(() => {
    expect(unhandled, 'add a fixture to visual/fixtures.ts ROUTES for each call').toEqual([]);
});

test('new chat', async ({ page }) => {
    await open(page);
    await expect(page.getByPlaceholder('Ask GAIA anything')).toBeVisible();
    await shot(page, 'new-chat');
});

test('answer', async ({ page }) => {
    // The guide shows the session panel beside the answer.
    await page.addInitScript(() => window.localStorage.setItem('gaia.sessionPanel.open', '1'));
    await open(page, `#${ANSWER_SESSION}`);
    await expect(page.getByText('Action items from Aug 28')).toBeVisible();
    await shot(page, 'answer');
});

test('document pane', async ({ page }) => {
    await open(page, `#${ANSWER_SESSION}`, withDocument);
    await page.locator('.doc-card').click();
    await expect(page.locator('.document-pane').getByRole('heading', { name: 'Action items from Aug 28' })).toBeVisible();
    await shot(page, 'document-pane');
});

test('file preview', async ({ page }) => {
    await open(page, `#${ANSWER_SESSION}`, withFilePreviews);
    await page.locator('.md-table .file-name-link').first().click();
    await expect(page.locator('.document-pane .fv-picture')).toBeVisible();
    const pictures = page.locator('.fv-picture, .doc-stack .doc-page-picture');
    await expect.poll(() => pictures.evaluateAll((all) => all.every((img) => (img as HTMLImageElement).naturalWidth > 0))).toBe(true);
    await page.waitForTimeout(300); // decoded pictures reach the screen a frame or two later
    await shot(page, 'file-preview');
});

const RECIPE = {
    kind: 'guide', guideType: 'recipe', title: 'Banana bread', description: 'Moist, quick to mix, and forgiving.',
    notes: 'Keeps three days wrapped at room temperature.', servings: 8,
    items: ['2 cups flour', '3 ripe bananas', '1/2 cup sugar', '1 teaspoon baking soda', '1/2 cup melted butter', '1 egg'],
    steps: ['Mash the bananas, then stir in the butter, sugar and egg', 'Fold in the flour and baking soda', 'Bake 60 minutes at 350°F', 'Cool 10 minutes before slicing'],
};

async function withRecipe(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Give me a recipe for banana bread', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: 'Here you go. Change the servings and the amounts follow.', created_at: NOW.toISOString(), rag_sources: null,
                        agent_steps: [{ id: 1, type: 'tool', tool: 'guides/show_recipe', active: false, success: true, render: 'guide', data: RECIPE }],
                    },
                ],
                total: 2,
            },
        }),
    );
}

test('recipe card', async ({ page }) => {
    // Tall enough to hold the whole card, so the chat's sticky header never covers part of it.
    await page.setViewportSize({ width: 1100, height: 1700 });
    await open(page, `#${ANSWER_SESSION}`, withRecipe);
    const card = page.locator('.render-guide').first();
    await expect(card).toBeVisible();
    await card.screenshot({ path: path.join(OUT, 'recipe-card.png'), animations: 'disabled' });
});

test('documents', async ({ page }) => {
    await open(page);
    await page.getByRole('button', { name: 'Documents' }).click();
    await expect(page.getByText('q3-board.pdf')).toBeVisible();
    await shot(page, 'documents');
});

test('scheduled tasks', async ({ page }) => {
    await open(page);
    await page.getByRole('button', { name: 'Scheduled' }).click();
    await expect(page.getByText('Morning brief')).toBeVisible();
    await shot(page, 'scheduled-tasks');
});

test('settings', async ({ page }) => {
    await open(page);
    await page.getByRole('button', { name: 'Settings', exact: true }).click();
    await expect(page.getByRole('dialog')).toBeVisible();
    await shot(page, 'settings');
});

// Setup's screens, in the order a new user meets them.
const SETUP_SHOTS: Record<string, string> = {
    'check-found': 'setup-check',
    plan: 'setup-plan',
    'download-running': 'setup-download',
    'test-running': 'setup-test',
};

for (const scene of SETUP_SCENES.filter((s) => s.name in SETUP_SHOTS)) {
    test(`setup, ${scene.name}`, async ({ page }) => {
        // Tall enough that a setup screen shows whole, unscrolled.
        await page.setViewportSize({ width: 1100, height: 1000 });
        await page.emulateMedia({ reducedMotion: 'reduce' });
        await page.clock.setFixedTime(NOW);
        unhandled = await mockApi(page);
        await withSetup(page, scene.answers);
        await useTheme(page, 'light');
        await useLocale(page, 'en');
        await page.goto('/');
        await page.evaluate(() => document.fonts.ready);
        await scene.reach(page);
        await shot(page, SETUP_SHOTS[scene.name]);
    });
}

// A short look around the app for the guide's overview. Fixture data, like the stills.
test('tour video', async ({ browser }, info) => {
    test.setTimeout(120_000);
    const size = { width: 1100, height: 700 };
    const context = await browser.newContext({ viewport: size, colorScheme: 'light', baseURL: info.project.use.baseURL, recordVideo: { dir: info.outputPath('video'), size } });
    const page = await context.newPage();
    await page.clock.setFixedTime(NOW);
    unhandled = await mockApi(page);
    await useTheme(page, 'light');
    await page.goto('/');
    await page.evaluate(() => document.fonts.ready);
    const pause = (ms: number) => page.waitForTimeout(ms);
    const nav = page.locator('aside.sb');

    const box = page.getByPlaceholder('Ask GAIA anything');
    await expect(box).toBeVisible();
    await pause(1500);
    await box.pressSequentially('Summarize the Q3 board deck in 3 bullet points', { delay: 45 });
    await pause(1200);
    await box.fill('');

    await page.getByText('Rainier weather and Aug 28', { exact: false }).first().click();
    await expect(page.getByText('Action items from Aug 28')).toBeVisible();
    await pause(3500);

    await nav.getByRole('button', { name: 'Documents', exact: true }).click();
    await expect(page.getByText('q3-board.pdf')).toBeVisible();
    await pause(2500);
    await page.keyboard.press('Escape');

    await nav.getByRole('button', { name: 'Scheduled', exact: true }).click();
    await expect(page.getByText('Morning brief')).toBeVisible();
    await pause(2500);
    await page.keyboard.press('Escape');

    await page.getByRole('button', { name: 'Settings', exact: true }).click();
    await expect(page.getByRole('dialog')).toBeVisible();
    await pause(2500);
    await page.keyboard.press('Escape');
    await pause(800);

    const video = page.video();
    await context.close();
    fs.copyFileSync(await video!.path(), path.join(OUT, 'tour.webm'));
});
