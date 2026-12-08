// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Entry point. Before any store reads saved state, find the account this
 * window shows and keep its state apart from other accounts' (#10108); then
 * load the app.
 */

import { lookupAccountId } from './services/accountLookup';
import { accountFromPage, installAccountStorage } from './utils/accountStorage';
import { isInstallScreen } from './utils/engineInstall';

async function start(): Promise<void> {
    // The desktop app names the account; a browser asks the backend.
    const account = accountFromPage() ?? (isInstallScreen() ? null : await lookupAccountId());
    if (account) installAccountStorage(account);
    const { boot } = await import('./boot');
    boot();
}

void start();
