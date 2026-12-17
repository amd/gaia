// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * The golden path through a running app, named in GAIA_E2E_BASE_URL.
 * test_installers_headless.yml runs it against a fake Lemonade;
 * test_agent_ui_setup_hw.yml runs it against a real one on a fresh Strix Halo.
 */

import { answers, downloadToReady, expect, expectTestsPassed, finished, installedTokenFile, pastChecks, sayer, send, signIn, STEP_TIMEOUT_MS, test } from './harness';

const BASE_URL = process.env.GAIA_E2E_BASE_URL as string;

test('the installed app sets itself up from an empty home, then answers a message', async ({ page, shot }) => {
    const say = sayer('en');
    await signIn(page, BASE_URL, installedTokenFile());
    await pastChecks(page, say, STEP_TIMEOUT_MS);
    await downloadToReady(page, say, shot);
    await shot('ready');
    await expectTestsPassed(page, BASE_URL, ['server', 'chat', 'vision', 'embedding', 'agent']);

    await page.getByRole('button', { name: say('setup.ready.start') }).click();
    await send(page, say, 'What is 17 plus 25? Answer with the number.');
    // A large model's first turn loads it and reads the whole prompt.
    await finished(page, say, 1, 10 * 60_000);
    await shot('answer');
    await expect(answers(page).first()).toContainText(process.env.GAIA_E2E_REAL_MODEL ? '42' : 'The install works.');
});
