// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { ApiError } from '../services/apiErrors';
import { ref, type Param } from '../i18n/registry';
import type { Translate } from '../i18n/translator';
import { diskFullRef } from './diskFull.core';

const NETWORK_ERROR_RE = /failed to fetch|networkerror|load failed/i;

/** The backend's refusal to add a document while Document search is off under Settings › Features. */
export const DOCUMENTS_OFF = 'features_documents_off';

/** fetch() could not reach GAIA at all: its process is gone or not listening. */
export function isNetworkError(err: unknown): boolean {
    return err instanceof TypeError && NETWORK_ERROR_RE.test(err.message);
}

/** Why a request failed, as an `{error}` param: never the browser's raw "Failed to fetch". */
export function requestErrorParam(err: unknown): Param {
    if (isNetworkError(err)) return ref('request.gaiaUnreachable');
    if (err instanceof ApiError) {
        // The shared backend also serves the CLI and TUI, where its command
        // remedy is correct. The Agent UI has its own Local only switch, so do
        // not reflect that CLI-only instruction back into this surface.
        if (/\blocal only is on\b/i.test(err.detail)) return ref('settings.privacy.localOnlyBlocked');
        if (err.reason === DOCUMENTS_OFF) return ref('docs.offInFeatures');
        return diskFullRef(err.detail) ?? (err.detail || err.message);
    }
    const text = err instanceof Error ? err.message : String(err);
    return diskFullRef(text) ?? text;
}

/** The same reason as a line of its own. */
export function requestErrorText(err: unknown, t: Translate): string {
    const reason = requestErrorParam(err);
    return typeof reason === 'object' ? t(reason.ref, reason.params) : String(reason);
}
