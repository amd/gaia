// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { isMessageKey } from '../i18n/registry';
import { tEn, type Translate } from '../i18n/useT';
import { localizeContextReason } from './liveStatus';

/** Why the context endpoint has no figure, as the backend sent it. */
export interface ContextUnavailable {
    reason: string;
    code?: string;
    detail?: string;
}

const MEASUREMENT_PREFIX = "GAIA couldn't measure this chat's context: ";

/**
 * Reasons are keyed under `ctx.reason.<code>`. A reason with no code is an agent's
 * own; one GAIA knows is translated, any other, or one whose English no longer
 * matches the backend's, falls back to the generic translated note rather than
 * showing the backend's framing in English.
 */
export function contextReason(t: Translate, { reason, code, detail }: ContextUnavailable): string {
    if (code === 'not_reported') return t('ctx.nativeUnavailable');
    if (code === 'measurement_failed') {
        const text = detail
            || (reason.startsWith(MEASUREMENT_PREFIX) ? reason.slice(MEASUREMENT_PREFIX.length) : reason);
        return text ? t('ctx.reason.measurement_failed', { detail: text }) : t('ctx.reason.unavailable');
    }
    if (!code) return localizeContextReason(t, reason);
    const key = `ctx.reason.${code}`;
    if (!isMessageKey(key) || tEn(key) !== reason) return t('ctx.reason.unavailable');
    return t(key);
}
