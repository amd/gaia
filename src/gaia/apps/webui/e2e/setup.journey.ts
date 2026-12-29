// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * First-run setup's screens, from an empty home. This layer is Chromium against
 * the UI the real backend serves: the Electron shell, its tray and installers
 * are test_installers_headless.yml's. See playwright.config.ts for how to run it.
 */

import { readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import {
    CHAT_MODEL, EMBEDDER, GAIACPP, UNTESTED_CHAT_MODEL, downloadToReady, expect, expectTestsPassed, oneOf, pastChecks, stepTitle, test,
    testToReady, type Lang, type Say,
} from './harness';
import type { Page } from '@playwright/test';
import { compose } from '../src/i18n/registry';

const ALL_MODELS = [CHAT_MODEL, EMBEDDER];
const start = (page: Page, say: Say) => page.getByRole('button', { name: say('setup.plan.start') });
const newChat = (page: Page, say: Say) => page.getByRole('main', { name: say('newChat.label') });

/** The app, set up already: the agent is installed and both models are on the fake. */
async function openSetUp(journey: import('./harness').Journey, open: () => Promise<void>, page: Page, say: Say): Promise<void> {
    journey.installAgent();
    await journey.startFake({ models: ALL_MODELS });
    await journey.startBackend();
    await open();
    await expect(newChat(page, say)).toBeVisible({ timeout: 2 * 60_000 });
}

test('checks stop on what they found, then download reaches Test and Ready, and a second launch skips setup', async ({ page, journey, say, shot, open }) => {
    await journey.startFake({ env: { FAKE_LEMONADE_PULL_SECONDS: '3' } });
    await journey.startBackend();
    // A held plan keeps the checks on screen long enough to read and photograph.
    let held = false;
    await page.route('**/api/setup/plan', async (route) => {
        if (!held) {
            held = true;
            await new Promise((done) => setTimeout(done, 2_000));
        }
        await route.continue();
    });
    await open();
    // Checking, or already checked: a fast PC can finish before the first look.
    const checkHeadings = [say('setup.check.heading'), say('setup.check.headingDone'), say('setup.check.headingGood')];
    await expect(stepTitle(page)).toHaveText(oneOf(checkHeadings), { timeout: 2 * 60_000 });
    await shot('checks');

    await pastChecks(page, say);
    await shot('plan');
    expect(journey.pulls(), 'nothing downloads before the user says so').toEqual([]);

    await downloadToReady(page, say, shot);
    await shot('ready');
    await expectTestsPassed(page, journey.url, ['server', 'chat', 'vision', 'embedding', 'agent']);
    expect(journey.pulls().map((r) => r.model).sort()).toEqual([...ALL_MODELS].sort());

    await page.getByRole('button', { name: say('setup.ready.start') }).click();
    await expect(newChat(page, say)).toBeVisible();

    await journey.stopBackend();
    await journey.startBackend();
    const pulled = journey.pulls().length;
    await open();
    await expect(newChat(page, say)).toBeVisible({ timeout: 2 * 60_000 });
    await expect(page.locator('main.setup')).toHaveCount(0);
    await shot('second-launch');
    expect(journey.pulls()).toHaveLength(pulled);
});

test('Customize labels recommended and untested chat models, and vision follows the selection', async ({ page, journey, say, shot, open }) => {
    await journey.startFake();
    await journey.startBackend();
    await open();
    await pastChecks(page, say);
    await page.getByRole('button', { name: say('setup.plan.customize') }).click();
    await expect(stepTitle(page)).toHaveText(say('setup.models.title'));

    const chat = page.locator('.mc-job').first();
    const row = (id: string) => chat.locator('li.mc-row', { has: page.locator(`[title="${id}"]`) });
    await expect(row(CHAT_MODEL).locator('.mc-pill')).toHaveText(say('setup.models.recommended'));
    await expect(row(CHAT_MODEL).locator('.mc-chip.is-verified')).toHaveCount(0);
    await expect(row(UNTESTED_CHAT_MODEL).locator('.mc-chip.is-untested')).toHaveText(say('setup.label.untested'));
    await expect(row(CHAT_MODEL).getByRole('radio')).toBeChecked();
    await expect(page.getByText(say('setup.job.nothingMore'))).toBeVisible();
    await shot('models');

    const more = chat.locator('details.mc-more');
    await expect(more).not.toHaveAttribute('open');
    await more.locator('summary').click();
    await row(UNTESTED_CHAT_MODEL).locator('label').click();
    await expect(row(UNTESTED_CHAT_MODEL).getByRole('radio')).toBeChecked();
    await expect(page.getByText(say('setup.job.untestedPicked'))).toBeVisible();
    await expect(page.getByText(say('setup.job.nothingMore'))).toHaveCount(0);
    const vision = page.locator('.mc-job').nth(1);
    await expect(vision.locator('li.mc-row', { has: page.locator(`[title="${CHAT_MODEL}"]`) }).getByRole('radio')).toBeChecked();
    await shot('models-changed');

    await page.getByRole('button', { name: say('setup.continue') }).click();
    await expect(stepTitle(page)).toHaveText(say('setup.download.title'));
    await testToReady(page, say, shot);

    await expectTestsPassed(page, journey.url, ['chat', 'vision', 'embedding', 'agent']);
    expect(journey.config().default_model).toBe(UNTESTED_CHAT_MODEL);
    const pulled = journey.pulls();
    expect(pulled.map((r) => r.model).sort()).toEqual([CHAT_MODEL, EMBEDDER, UNTESTED_CHAT_MODEL].sort());
    expect(pulled.find((r) => r.model === UNTESTED_CHAT_MODEL)?.body_keys).toEqual(expect.arrayContaining(['checkpoint', 'recipe']));
});

test('setup leaves an unreachable gateway out, and offers it as its own choice once the host answers', async ({ page, journey, say, shot, open }) => {
    const gatewayPort = await journey.closedPort();
    await journey.startFake();
    await journey.startBackend({ GAIA_GATEWAY_BASE_URL: `http://127.0.0.1:${gatewayPort}/Unified/v1` });
    const toPlan = async () => {
        await open();
        await pastChecks(page, say);
        await expect(page.getByRole('radio', { name: say('setup.plan.cloud') })).toBeVisible();
    };
    const gatewayCard = page.getByRole('radio', { name: say('setup.plan.gateway') });
    await toPlan();
    await expect(gatewayCard).toHaveCount(0);

    // Cloud is third-party providers only: the gateway is never one of them.
    await page.getByRole('radio', { name: say('setup.plan.cloud') }).check();
    await page.getByRole('button', { name: say('setup.continue') }).click();
    await expect(stepTitle(page)).toHaveText(say('setup.key.title'));
    await expect(page.getByRole('radio', { name: /Fireworks/ })).toBeVisible();
    await expect(page.getByRole('radio', { name: /AMD LLM Gateway/ })).toHaveCount(0);
    await shot('gateway-unreachable');

    // The gateway is checked as setup opens: once the host answers, the next visit offers its card.
    await journey.listen(gatewayPort);
    await toPlan();
    await expect(gatewayCard).toBeEnabled();
    await gatewayCard.check();
    await page.getByRole('button', { name: say('setup.continue') }).click();
    await expect(stepTitle(page)).toHaveText(say('setup.gateway.title'));
    // Its own step: no provider list to pick the gateway from a second time.
    await expect(page.getByRole('radio', { name: /Fireworks/ })).toHaveCount(0);
    await expect(page.getByRole('button', { name: say('setup.key.connect') })).toBeVisible();
    await shot('gateway-reachable');
});

for (const [name, kind] of [['a failed download', 'lemonade'], ['a full disk', 'disk_full']] as const) {
    test(`${name} recovers with Retry and finishes`, async ({ page, journey, say, shot, open }) => {
        await journey.startFake({ env: { FAKE_LEMONADE_PULL_FAIL: kind } });
        await journey.startBackend();
        await open();
        await pastChecks(page, say);
        await start(page, say).click();

        const failed = page.locator('.dl-row.is-failed');
        await expect(failed).toHaveCount(1, { timeout: 2 * 60_000 });
        const retry = failed.getByRole('button', { name: say('setup.progress.retry') });
        await expect(retry).toBeVisible({ timeout: 2 * 60_000 });
        await expect(failed.locator('.dl-error')).toBeVisible();
        await shot('failed');
        const status = await (await page.request.get(`${journey.url}/api/setup/status`)).json();
        expect(status.models.find((m: { state: string }) => m.state === 'failed').error_kind).toBe(kind);

        await retry.click();
        await page.getByRole('button', { name: say('setup.finish') }).click({ timeout: 60_000 });
        await testToReady(page, say, shot);
        await expectTestsPassed(page, journey.url, ['chat', 'embedding', 'agent']);
        await shot('recovered');
    });
}

test('a model server that will not start recovers with Try again', async ({ page, journey, say, shot, open }) => {
    const port = await journey.startBackendWithoutServer();
    await open();
    const alert = page.locator('.setup-error[role="alert"]');
    await expect(alert).toBeVisible({ timeout: 3 * 60_000 });
    // The title says what is wrong, not that checking goes on.
    await expect(stepTitle(page)).toHaveText(say('setup.check.headingNoAnswer'));
    await shot('server-down');

    await journey.startFake({ port });
    // Hard-coded English in the server-problem card today, so either wording counts.
    await page.getByRole('button', { name: 'Try again' }).or(page.getByRole('button', { name: say('setup.tryAgain') })).first().click();
    await pastChecks(page, say);
    await shot('server-back');
});

test('finishing setup without choosing a GPU size changes nothing', async ({ page, journey, say, shot, open }) => {
    await journey.startFake({ env: { FAKE_LEMONADE_GPU: 'igpu' } });
    await journey.startBackend();
    const gpuWrites: string[] = [];
    page.on('request', (r) => {
        if (r.method() !== 'GET' && r.url().includes('/api/gpu-memory')) gpuWrites.push(`${r.method()} ${r.url()}`);
    });
    await open();
    await pastChecks(page, say);
    await page.getByRole('button', { name: say('setup.plan.customize') }).click();
    await expect(stepTitle(page)).toHaveText(say('setup.models.title'));
    // GAIA offers GPU memory on Windows and Linux only, as an option on Customize.
    if (process.platform !== 'darwin') {
        await page.getByRole('button', { name: say('setup.found.changeMemory') }).click();
        await expect(stepTitle(page)).toHaveText(say('setup.gpu.title'));
        await shot('gpu-step');
        await page.getByRole('button', { name: say('gpu.skip') }).click();
    }
    await expect(stepTitle(page)).toHaveText(say('setup.models.title'));
    await page.getByRole('button', { name: say('setup.continue') }).click();
    await testToReady(page, say, shot);

    expect(gpuWrites, 'GPU memory requests that change something').toEqual([]);
    expect(journey.hasGaiaFile('gpu_memory.json'), 'a recorded GPU change').toBe(false);
    await expect(page.locator('.setup-summary-list').getByText(say('setup.ready.gpu'))).toHaveCount(0);
    await shot('ready');
});

// With both models and the native engine present, setup is intentionally
// reached from Settings. No missing compatibility package is needed.
async function runSetupAgain(page: Page, say: Say): Promise<void> {
    await expect(newChat(page, say)).toBeVisible({ timeout: 2 * 60_000 });
    await page.getByRole('button', { name: say('sidebar.settings') }).first().click();
    const settings = page.getByRole('dialog', { name: say('sidebar.settings') });
    await settings.getByRole('button', { name: say('settings.group.models'), exact: true }).click();
    await settings.locator('[data-link="settings.group.setupLink"]').click();
    await page.getByTestId('setup-run-again').click();
    await page.getByRole('button', { name: say('settings.setup.confirmYes') }).click();
}

test('Settings runs setup again', async ({ page, journey, say, shot, open }) => {
    await openSetUp(journey, open, page, say);
    await runSetupAgain(page, say);
    await pastChecks(page, say);
    await shot('run-again');
    await page.getByRole('button', { name: say('setup.plan.startNoDownload') }).click();
    await testToReady(page, say, shot);
    expect(journey.pulls(), 'everything was already on this PC').toEqual([]);
});

test('a native engine and downloaded models open chat without the Python launcher', async ({ page, journey, say, shot, open }) => {
    await journey.startFake({ models: ALL_MODELS });
    await journey.startBackend();
    await open();
    await expect(newChat(page, say)).toBeVisible({ timeout: 2 * 60_000 });
    await expect(page.locator('main.setup')).toHaveCount(0);
    expect(journey.hasCompatibilityLauncher()).toBe(false);
    expect(journey.pulls(), 'the models were already on the server').toEqual([]);
    await shot('native-only');
});

// #10110: a user's own Lemonade with Gemma on disk that won't load, and two models on
// Lemonade's Loom engine. Skipping Reading images must skip its test, and setup
// offers GAIA's tested Loom model but no other chat model on that engine.
test('Skip for now on Reading images skips its test, and an untested engine is not offered', async ({ page, journey, say, shot, open }) => {
    const LOOM = 'Qwen3-8B-Loom';
    const TESTED_LOOM = 'Qwen4-35B-A3B-Loom';
    await journey.startFake({ models: [...ALL_MODELS, UNTESTED_CHAT_MODEL, LOOM, TESTED_LOOM], env: { FAKE_LEMONADE_LOAD_FAIL: CHAT_MODEL } });
    await journey.startBackend();
    await open();
    await runSetupAgain(page, say);
    await pastChecks(page, say);
    await page.getByRole('button', { name: say('setup.plan.customize') }).click();
    await expect(stepTitle(page)).toHaveText(say('setup.models.title'));
    // Everything is on the server already, so the model list starts folded away.
    await page.getByRole('button', { name: say('setup.models.change') }).click();

    const chat = page.locator('.mc-job').first();
    const row = (id: string) => chat.locator('li.mc-row', { has: page.locator(`[title="${id}"]`) });
    const more = chat.locator('details.mc-more');
    if (await more.count()) await more.locator('summary').click();
    await row(UNTESTED_CHAT_MODEL).locator('label').click();
    await expect(row(UNTESTED_CHAT_MODEL).getByRole('radio')).toBeChecked();
    await shot('models-offered');
    await expect.soft(page.locator(`[title="${LOOM}"]`), 'a chat model on an engine GAIA has not tested').toHaveCount(0);
    const tested = row(TESTED_LOOM);
    await expect.soft(tested, 'the Loom model GAIA has tested').toHaveCount(1);
    await expect.soft(tested.locator('.mc-chip.is-untested-backend')).toHaveCount(0);

    const vision = page.locator('.mc-job').nth(1);
    await vision.getByRole('radio', { name: say('setup.job.skipVision') }).check();
    await shot('vision-skipped');

    await page.getByRole('button', { name: say('setup.continue') }).click();
    await testToReady(page, say, shot);
    await shot('ready-without-vision');
    await expectTestsPassed(page, journey.url, ['chat', 'embedding', 'agent']);
    const status = (await (await page.request.get(`${journey.url}/api/setup/status`)).json()) as { tests: Array<{ job: string }> };
    expect(status.tests.map((t) => t.job), 'a skipped job is not tested').not.toContain('vision');
    expect(journey.config().default_model).toBe(UNTESTED_CHAT_MODEL);
});

// #10328: with Experimental backends turned on in Customize, an untested Loom model
// is offered with an Untested backend tag, and setup runs its Test on it.
test('Experimental backends offers a Loom model tagged Untested backend, and setup tests it', async ({ page, journey, say, shot, open }) => {
    const LOOM = 'Qwen3-8B-Loom';
    await journey.startFake({ models: [...ALL_MODELS, LOOM] });
    await journey.startBackend();
    await open();
    await runSetupAgain(page, say);
    await pastChecks(page, say);
    await page.getByRole('button', { name: say('setup.plan.customize') }).click();
    await expect(stepTitle(page)).toHaveText(say('setup.models.title'));
    await page.getByRole('button', { name: say('setup.models.change') }).click();
    const chat = page.getByRole('region', { name: say('setup.job.chat'), exact: true });
    await expect(chat).toBeVisible();
    await expect(page.locator(`[title="${LOOM}"]`), 'off: no model on an untested backend').toHaveCount(0);

    // The input is drawn as a track; a person clicks the row's label.
    await chat.locator('label.setting-row', { hasText: say('settings.server.experimental') }).click();
    const sheet = page.getByRole('alertdialog');
    await expect(sheet).toContainText(say('settings.server.experimentalConfirmBody'));
    await shot('experimental-confirm');
    await sheet.getByRole('button', { name: say('settings.server.experimentalConfirm') }).click();
    await expect(chat.getByRole('switch', { name: say('settings.server.experimental') })).toBeChecked();

    const more = chat.locator('details.mc-more');
    if (await more.count() && !(await more.getAttribute('open'))) await more.locator('summary').click();
    const row = chat.locator('li.mc-row', { has: page.locator(`[title="${LOOM}"]`) });
    await expect(row.locator('.mc-chip.is-untested-backend')).toHaveText(say('setup.label.untestedBackend'));
    await row.locator('label').click();
    await expect(row.getByRole('radio')).toBeChecked();
    await shot('untested-backend-offered');

    await page.getByRole('button', { name: say('setup.continue') }).click();
    await testToReady(page, say, shot);
    await expectTestsPassed(page, journey.url, ['chat', 'embedding', 'agent']);
    expect(journey.config().default_model).toBe(LOOM);
    expect(journey.config().experimental_backends).toBe(true);
});

// #10112: an image model already on the user's server is offered, and setup saves it.
test('an image model already on the server can create images instead of downloading SDXL-Turbo', async ({ page, journey, say, shot, open }) => {
    const NOISE = 'TheNoise-Flux-Schnell';
    await journey.startFake({ models: [...ALL_MODELS, UNTESTED_CHAT_MODEL, NOISE] });
    await journey.startBackend();
    await open();
    await runSetupAgain(page, say);
    await pastChecks(page, say);
    await page.getByRole('button', { name: say('setup.plan.customize') }).click();
    await expect(stepTitle(page)).toHaveText(say('setup.models.title'));
    await page.getByRole('button', { name: say('setup.models.change') }).click();

    // A compact chat model can't create images, so pick a full one first.
    const chat = page.locator('.mc-job').first();
    const more = chat.locator('details.mc-more');
    if (await more.count()) await more.locator('summary').click();
    await chat.locator('li.mc-row', { has: page.locator(`[title="${UNTESTED_CHAT_MODEL}"]`) }).locator('label').click();

    const images = page.getByRole('region', { name: say('setup.job.images') });
    await expect(images.getByText(say('setup.job.imagesOnServer'))).toBeVisible();
    const mine = images.locator('li.mc-row', { has: page.locator(`[title="${NOISE}"]`) });
    await expect(mine).not.toContainText(say('setup.label.untested'));
    await mine.getByRole('radio').check();
    await shot('image-model-on-server');

    await page.getByRole('button', { name: say('setup.continue') }).click();
    await testToReady(page, say, shot);
    expect(journey.config().image_model, 'the image model setup saves').toBe(NOISE);
    expect(journey.pulls().map((r) => r.model), 'nothing to download for images').not.toContain('SDXL-Turbo');
});

// #10107 and #10106: the user's Lemonade on another PC, one with two GPUs on llama.cpp's
// Vulkan backend. A load naming Vulkan0 crashes llama-server there, as on the reporter's.
test('a Lemonade Server on another PC with two GPUs sets up and answers a first chat', async ({ page, journey, say, shot, open }) => {
    await journey.startFake({
        remote: true,
        // The model setup recommends for this hardware is on that PC already.
        models: [...ALL_MODELS, 'Qwen3.5-4B-GGUF'],
        env: { FAKE_LEMONADE_GPU: 'igpu+dgpu', FAKE_LEMONADE_LLAMACPP_BACKEND: 'vulkan' },
    });
    expect(journey.lemonadeUrl, 'the fake must be reached as another PC').not.toContain('127.0.0.1');
    // A runner's own RAM would pick Light mode, which swaps in a text-only twin of the chat model.
    await journey.startBackend({ GAIA_HARNESS_RAM_GB: '64' });
    await open();
    await runSetupAgain(page, say);
    await pastChecks(page, say);
    await shot('remote-plan');
    // That PC isn't this one: no "on this PC", and no promise the chats stay here.
    const card = page.getByRole('region', { name: say('setup.plan.label') });
    await expect.soft(card.getByText(say('setup.plan.why.private'))).toHaveCount(0);
    await expect.soft(card.getByText(say('setup.plan.why.privateRemote'))).toBeVisible();
    await expect.soft(card.getByText(say('setup.plan.recommendedRemote'))).toBeVisible();
    await page.getByRole('button', { name: say('setup.plan.startNoDownload') }).click();
    await testToReady(page, say, shot);
    await shot('remote-ready');
    await expectTestsPassed(page, journey.url, ['server', 'chat', 'embedding', 'agent']);
    expect(journey.pulls(), 'the models were already on that PC').toEqual([]);
    // Setup checks the chat model before the native engine sends a test turn.
    const chatLoads = journey.requests().filter((r) => r.path.endsWith('/load') && r.model === 'Qwen3.5-4B-GGUF');
    expect(chatLoads.filter((r) => r.status >= 500).map((r) => r.llamacpp_args ?? ''), 'chat model loads the server refused').toEqual([]);

    await page.getByRole('button', { name: say('setup.ready.start') }).click();
    await newChat(page, say).getByRole('textbox').fill('Hello');
    await page.keyboard.press('Enter');
    await expect(page.getByText('Hello from the fake model server').first()).toBeVisible({ timeout: 2 * 60_000 });
    await shot('remote-first-chat');
});

// #10219, #10220, #10221, #10222: the reporter's Lemonade, on a port setup doesn't look at,
// behind an API key and an admin key that alone may send GAIA's llama.cpp flags.
test('a Lemonade on another port with an admin key: setup connects, asks for that key, and Settings shows its window and image reader', async ({ page, journey, say, shot, open }) => {
    const users = await journey.startUsersServer({ apiKey: 'users-key', adminKey: 'admin-key', models: ALL_MODELS });
    await journey.startFake({ own: true });
    await journey.startBackend({ GAIA_HARNESS_RAM_GB: '64' });
    await open();
    await expect(page.getByRole('region', { name: say('setup.found.title') })).toBeVisible({ timeout: 2 * 60_000 });

    // GAIA stops only a real lemond of its own on a switch, never this fake: stop it here.
    await journey.stopFake();
    await page.getByRole('button', { name: say('setup.offer.otherServer') }).click();
    const form = page.locator('#setup-other-server');
    await form.locator('input[type=text]').fill(users);
    await form.locator('input[type=password]').fill('users-key');
    await shot('other-server');
    await form.getByRole('button', { name: say('setup.offer.connect') }).click();
    await expect(form).toHaveCount(0, { timeout: 60_000 });

    await pastChecks(page, say);
    await page.getByRole('button', { name: say('setup.plan.startNoDownload') }).click();
    // The server can refuse the key before the title is read; then it says so.
    await expect(stepTitle(page)).toHaveText(oneOf([say('setup.test.title'), say('setup.test.titleFailed')]), { timeout: 5 * 60_000 });
    const adminKey = page.locator('.setup-failure input[type=password]');
    await expect(adminKey).toBeVisible({ timeout: 5 * 60_000 });
    await expect(page.getByText(/corrupted/i)).toHaveCount(0);
    await shot('admin-key-asked');
    await adminKey.fill('admin-key');
    await adminKey.press('Enter');
    // The key is checked and saved, then the tests run again.
    await expect(page.locator('.setup-failure')).toHaveCount(0, { timeout: 2 * 60_000 });
    await testToReady(page, say, shot);
    const loads = journey.usersServerRequests().filter((r) => r.path.endsWith('/load'));
    expect(loads.filter((r) => r.status === 403).length, 'loads refused before the admin key').toBeGreaterThan(0);
    expect(loads.filter((r) => r.status === 200 && r.auth === 'admin').length, 'loads with the admin key').toBeGreaterThan(0);
    expect(journey.pulls(), "nothing downloaded to GAIA's own server").toEqual([]);

    // The user loads the chat model at 1M in Lemonade; GAIA doesn't reload a server it doesn't own.
    const loaded = await fetch(`${users}/api/v1/load`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: 'Bearer admin-key' },
        body: JSON.stringify({ model_name: CHAT_MODEL, ctx_size: 1048576 }),
    });
    expect(loaded.ok, 'load at 1M').toBe(true);
    await page.getByRole('button', { name: say('setup.ready.start') }).click();
    const settings = page.getByRole('dialog', { name: say('sidebar.settings') });
    await page.getByRole('button', { name: say('sidebar.settings') }).first().click();
    await settings.getByRole('button', { name: say('settings.group.models'), exact: true }).click();
    const ctx = settings.locator('#ctx-size');
    await ctx.scrollIntoViewIfNeeded();
    await expect(ctx.locator('option').first()).toContainText('1M');
    await shot('context-1m');

    await settings.locator('[data-link="setup.job.vision"]').click();
    const reader = settings.locator('#vision-model');
    await expect(reader).toBeVisible();
    await expect(reader.locator('option').first()).not.toBeEmpty();
    await shot('vision-choice');
});

// rc5 (#10307, #10308): a PC with no Lemonade, whose user runs Lemonade on a Strix
// Halo and reaches it on a port forwarded to this PC. Setup offered no address while
// no server answered, and then judged that server's NPU by this PC's driver.
test('a PC with no Lemonade connects to a server on another PC and is offered its NPU model', async ({ page, journey, say, shot, open }) => {
    const users = await journey.startUsersServer({ apiKey: 'users-key', models: ALL_MODELS, env: { FAKE_LEMONADE_NPU: '1' } });
    await journey.startBackendOnEmptyPc({ GAIA_HARNESS_RAM_GB: '64' });
    await open();
    const toggle = page.getByRole('button', { name: say('setup.offer.otherServer') });
    await expect(toggle).toBeVisible({ timeout: 3 * 60_000 });
    await toggle.click();
    const form = page.locator('#setup-other-server');
    await form.locator('input[type=text]').fill(users);
    await form.locator('input[type=password]').fill('users-key');
    await shot('no-lemonade-other-server');
    await form.getByRole('button', { name: say('setup.offer.connect') }).click();
    await expect(form).toHaveCount(0, { timeout: 60_000 });
    await pastChecks(page, say);

    const plan = (await (await page.request.get(`${journey.url}/api/setup/plan`, { headers: { 'x-gaia-ui': '1', 'x-gaia-client': 'agent-ui' } })).json()) as {
        lemonade: { mode: string };
        npu: { present: boolean; ready: boolean; problems: Array<{ title: string }> } | null;
        catalog: Array<{ id: string; fits?: boolean; fit_reason?: string | null }>;
    };
    expect(plan.lemonade.mode).toBe('external');
    expect(plan.npu, "the server's NPU").toMatchObject({ present: true, ready: true, problems: [] });
    const flm = plan.catalog.filter((m) => m.id.endsWith('-FLM'));
    expect(flm.length, 'NPU models offered').toBeGreaterThan(0);
    for (const m of flm) expect(m.fits, `${m.id}: ${m.fit_reason}`).not.toBe(false);
    expect(journey.pulls(), "nothing downloaded to GAIA's own server").toEqual([]);
});

// The plan names the single native agent. Customize changes models only.
async function customizeModels(page: Page, say: Say, lang: Lang): Promise<void> {
    await pastChecks(page, say);
    const agent = compose(lang, (t) => t('setup.plan.agent', { name: t('setup.agent.gaiacpp') }));
    await expect(page.locator('.setup-agent-line')).toContainText(agent);
    await page.getByRole('button', { name: say('setup.plan.customize') }).click();
    await expect(stepTitle(page)).toHaveText(say('setup.models.title'));
    const chat = page.locator('.mc-job').first();
    await expect(chat.locator('li.mc-row', { has: page.locator(`[title="${CHAT_MODEL}"]`) }).getByRole('radio')).toBeChecked();
    await expect(page.getByRole('radio', { name: /gaiacpp|gaiapy/i })).toHaveCount(0);
    await expect(page.locator('.agent-choice')).toHaveCount(0);
}

// The gaiacpp the desktop app starts, through first-run setup. The model server is
// GAIA's own here: no address reaches the backend, so setup's test chat only passes
// if gaiacpp finds the server and its key the way an installed one must (#8854).
test.describe('setup with gaiacpp as the agent', () => {
    // CI names a gaiacpp; without one there is nothing real to test.
    test.skip(!GAIACPP && !process.env.CI, 'set GAIA_E2E_GAIACPP to a built gaiacpp');
    test.beforeEach(() => {
        expect(GAIACPP, 'GAIA_E2E_GAIACPP must name the gaiacpp these journeys run').not.toBe('');
    });

    test('desktop app control asks once per request and remembers Always in this chat', async ({ page, journey, say, shot, open }) => {
        const model = 'Qwen4-35B-A3B-GGUF';
        const state = join(journey.root, 'desktop.json');
        const launch = (query: string) => [{ name: 'pc_app', arguments: { operation: 'open', query } }];
        const inventory = [{ name: 'pc_app', arguments: { operation: 'find', query: 'Slack' } }];
        journey.installAgent();
        writeFileSync(join(journey.home, '.gaia', 'config.json'), JSON.stringify({
            ...journey.config(), default_model: model, harness_mode: 'full',
        }));
        const script = join(journey.root, 'turns.json');
        const requests = [
            { when: 'Open Notepad and Settings', tool_sequence: [...launch('Notepad'), ...launch('Settings')], then: 'First request complete.' },
            { when: 'Find Slack', tool_calls: inventory, then: 'Inventory complete.' },
            { when: 'Now open Slack', tool_calls: launch('Slack'), then: 'Last request complete.' },
        ];
        await journey.startFake({
            models: [...ALL_MODELS, model, 'Whisper-Large-v3-Turbo'], script,
            env: { FAKE_LEMONADE_TRANSCRIPT: requests[0].when },
        });
        await journey.startBackend({
            GAIA_COMPUTER_BACKEND: 'sim', GAIA_COMPUTER_SIM_LEVEL: 'off', GAIA_COMPUTER_SIM_STATE: state,
        });
        // A generated audio track exercises MediaRecorder and the real PCM
        // endpoint without listening to the person running the journey.
        await page.addInitScript(() => {
            navigator.mediaDevices.getUserMedia = async () => {
                const audio = new AudioContext();
                const tone = audio.createOscillator();
                const destination = audio.createMediaStreamDestination();
                tone.connect(destination);
                tone.start();
                await audio.resume();
                return destination.stream;
            };
        });
        await open();
        const composer = page.getByRole('textbox').last();
        const mic = page.getByRole('button', { name: say('composer.dictate') });
        await mic.click();
        const finish = page.getByRole('button', { name: say('composer.finishVoice') });
        await expect(finish).toBeVisible();
        // Record a clip above the dictation endpoint's 200 ms minimum.
        await page.waitForTimeout(650);
        await finish.click();
        await expect(composer).toHaveValue(requests[0].when);
        const card = page.getByRole('alertdialog');
        const send = async (turn: number) => {
            // The fake matches the first user message in the entire conversation.
            writeFileSync(script, JSON.stringify([requests[turn]]));
            // Submit the reviewed transcript directly for the first request.
            if (turn !== 0) await composer.fill(requests[turn].when);
            else await composer.focus();
            await page.keyboard.press('Enter');
        };
        const actions = () => JSON.parse(readFileSync(state, 'utf8')).events.map((event: string[]) => event[1]);
        await send(0);
        await expect(card).toContainText(say('prompt.desktopAccess'), { timeout: 60000 });
        await shot('desktop-permission');
        await card.getByRole('button', { name: say('prompt.allowOnce'), exact: true }).click();
        await expect(page.getByText('First request complete.').first()).toBeVisible();
        await expect(page.getByText(say('activity.openedPair', { first: 'Notepad', second: 'Settings' })).first()).toBeVisible();
        await expect(mic).toBeVisible();
        expect(actions()).toEqual(['app:notepad', 'app:settings']);
        await send(1);
        await card.getByRole('button', { name: /desktop app control/ }).click();
        await expect(page.getByText('Inventory complete.').first()).toBeVisible();
        await send(2);
        await expect(page.getByText('Last request complete.').first()).toBeVisible();
        expect(actions()).toEqual(['app:notepad', 'app:settings', 'app:slack']);
        expect(journey.agentExecutable()).toBe(realpathSync(GAIACPP));
        // A previous request has already settled by now. Merely finding and
        // opening apps should leave the transcript free of file undo warnings.
        await expect(page.locator('.turn-changes-warning')).toHaveCount(0);
        await shot('desktop-complete');
    });

    // Hardware-only journey. Never launch desktop applications in routine CI.
    if (process.env.GAIA_E2E_LIVE_CALCULATOR === '1') {
        test('live Windows Calculator exposes its Clear controls through chat', async ({ page, journey, say, shot, open }) => {
            expect(process.platform).toBe('win32');
            const model = 'Qwen4-35B-A3B-GGUF';
            const script = join(journey.root, 'calculator.json');
            const when = 'Open Calculator and locate Clear without pressing it.';
            journey.installAgent();
            writeFileSync(join(journey.home, '.gaia', 'config.json'), JSON.stringify({
                ...journey.config(), default_model: model, harness_mode: 'full',
            }));
            writeFileSync(script, JSON.stringify([{
                when, echo_results: true, then: 'Windows control results', tool_sequence: [
                    { name: 'pc_app', arguments: { operation: 'open', query: 'Calculator' } },
                    { name: 'pc_app', arguments: { operation: 'controls', app: 'Calculator', query: 'Clear' } },
                ],
            }]));
            await journey.startFake({ models: [...ALL_MODELS, model], script });
            await journey.startBackend({ GAIA_COMPUTER_BACKEND: 'windows' });
            await open();
            await newChat(page, say).getByRole('textbox').fill(when);
            await page.keyboard.press('Enter');
            const card = page.getByRole('alertdialog');
            await expect(card).toContainText(say('prompt.desktopAccess'));
            await card.getByRole('button', { name: say('prompt.allowOnce'), exact: true }).click();
            const result = page.getByText(/Windows control results.*Clear entry/i).first();
            await expect(result).toBeVisible();
            await expect(result).toContainText(/calculatorapp/i);
            expect(journey.agentExecutable()).toBe(realpathSync(GAIACPP));
            await shot('calculator-controls');
        });
    }

    test('Customize keeps gaiacpp, setup tests it, and the first chat answers', async ({ page, journey, lang, say, shot, open }) => {
        await journey.startFake({ own: true, env: { FAKE_LEMONADE_PULL_SECONDS: '1' } });
        await journey.startBackend();
        await open();
        await customizeModels(page, say, lang);
        await shot('agent-gaiacpp');
        await page.getByRole('button', { name: say('setup.continue') }).click();
        await testToReady(page, say, shot);
        await shot('ready-gaiacpp');
        await expectTestsPassed(page, journey.url, ['server', 'chat', 'embedding', 'agent']);
        // A fresh home needs no explicit override to run the native agent.
        expect(journey.config().flagship_agent ?? 'gaiacpp').toBe('gaiacpp');
        expect(journey.agentExecutable(), 'the program that answered setup\'s test chat').toBe(realpathSync(GAIACPP));

        const beforeChat = journey.requests().length;
        await page.getByRole('button', { name: say('setup.ready.start') }).click();
        await newChat(page, say).getByRole('textbox').fill('Hello');
        await page.keyboard.press('Enter');
        await expect(page.getByText('Hello from the fake model server').first()).toBeVisible({ timeout: 2 * 60_000 });
        expect(journey.hasCompatibilityLauncher()).toBe(false);
        await shot('first-chat-gaiacpp');
        expect(journey.agentExecutable()).toBe(realpathSync(GAIACPP));
        expect(journey.requests().slice(beforeChat)).toContainEqual(expect.objectContaining({
            method: 'POST', path: expect.stringMatching(/\/chat\/completions$/), status: 200, auth: 'ok',
        }));
        expect(journey.requests().filter((r) => r.auth !== 'ok'), 'requests without the key of GAIA\'s own server').toEqual([]);
    });

    test('a gaiacpp that cannot reach the model server fails the agent\'s row, with a reason', async ({ page, journey, lang, say, shot, open }) => {
        await journey.startFake({ own: true, env: { FAKE_LEMONADE_PULL_SECONDS: '1' } });
        // Only the native agent reads GAIA_BASE_URL. Keep setup's model checks on
        // GAIA's own server, but give the real sidecar an unreachable endpoint.
        const closed = await journey.closedPort();
        await journey.startBackend({ GAIA_BASE_URL: `http://127.0.0.1:${closed}/v1` });
        await open();
        await customizeModels(page, say, lang);
        await page.getByRole('button', { name: say('setup.continue') }).click();

        // The server and model must pass before setup can identify the agent as the cause.
        await expect(page.locator('.setup-failure[role="alert"]')).toBeVisible({ timeout: 5 * 60_000 });
        await shot('agent-failed-gaiacpp');
        await expect(page.locator('.setup-result.is-failed')).toHaveCount(1);
        await expect(page.locator('.setup-result.is-failed .setup-result-error')).not.toBeEmpty();
        const status = (await (await page.request.get(`${journey.url}/api/setup/status`)).json()) as {
            tests: Array<{ job: string; state: string; kind: string | null }>;
        };
        expect(status.tests.filter((t) => t.state === 'failed').map((t) => [t.job, t.kind])).toEqual([['agent', 'agent']]);
        expect(status.tests.filter((t) => t.state === 'passed').map((t) => t.job)).toEqual(expect.arrayContaining(['server', 'chat', 'embedding']));
        expect(journey.agentExecutable()).toBe(realpathSync(GAIACPP));
        await expect(page.getByRole('button', { name: say('setup.ready.start') })).toHaveCount(0);
    });
});

test('with no models, a chat asks to download one', async ({ page, journey, lang, say, shot, open }) => {
    await openSetUp(journey, open, page, say);
    await journey.deleteModel(CHAT_MODEL);
    await journey.deleteModel(EMBEDDER);
    await newChat(page, say).getByRole('textbox').fill('Hello');
    await page.keyboard.press('Enter');
    const dialog = lang === 'en' ? page.getByRole('dialog', { name: 'Download a model' }) : page.getByRole('dialog');
    await expect(dialog).toBeVisible();
    await shot('download-prompt');
    // Only the chat model: memory fetches its embedder by itself as the agent warms up.
    expect(journey.pulls().filter((r) => r.model === CHAT_MODEL), 'the chat model waits for an answer').toEqual([]);
});
