// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Which account a browser window shows, asked before the app loads (#10108).
 * A raw fetch, not apiFetch: it runs before any store may read saved state,
 * and apiFetch pulls in stores.
 */

import { getApiBase } from '../utils/apiBase';

const LOOKUP_TIMEOUT_MS = 4000;

/** The id of the account this backend serves, or null without accounts or a backend. */
export async function lookupAccountId(): Promise<string | null> {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), LOOKUP_TIMEOUT_MS);
    try {
        const res = await fetch(`${getApiBase()}/accounts/me`, {
            headers: { 'x-gaia-ui': '1', 'x-gaia-client': 'agent-ui' },
            signal: ctrl.signal,
        });
        if (!res.ok) return null;
        const me = await res.json();
        return typeof me?.id === 'string' ? me.id : null;
    } catch (err) {
        // No backend yet, or one from before accounts: the app reports it.
        console.warn('[accounts] could not tell which account this window shows', err);
        return null;
    } finally {
        clearTimeout(timer);
    }
}
