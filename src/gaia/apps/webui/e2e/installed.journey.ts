// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * The golden path through a running app, named in GAIA_E2E_BASE_URL.
 * test_installers_headless.yml runs it against a fake Lemonade;
 * test_agent_ui_setup_hw.yml runs it against a real one on a fresh Strix Halo.
 */

import { downloadToReady, expect, expectTestsPassed, installedTokenFile, pastChecks, sayer, signIn, STEP_TIMEOUT_MS, test } from './harness';

const BASE_URL = process.env.GAIA_E2E_BASE_URL as string;

test('the installed app sets itself up from an empty home', async ({ page, shot }) => {
    const say = sayer('en');
    await signIn(page, BASE_URL, installedTokenFile());
    await pastChecks(page, say, STEP_TIMEOUT_MS);
    await downloadToReady(page, say, shot);
    await shot('ready');
    await expectTestsPassed(page, BASE_URL, ['server', 'chat', 'vision', 'embedding', 'agent']);
});
