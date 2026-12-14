// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Why the context panel has no figure, in words: shared by the Agent UI and the phone app. */

import { DEFAULT_LOCALE, isMessageKey, isolate } from '../i18n/registry';
import { tEn, type Translate } from '../i18n/translator';
import { localizeContextReason } from './liveStatus';

/** Why the context endpoint has no figure, as the backend sent it. */
export interface ContextUnavailable {
    reason: string;
    code?: string;
    detail?: string;
}

const MEASUREMENT_PREFIX = "GAIA couldn't measure this chat's context: "; // english: matched against the backend's text

/**
 * Reasons are keyed under `ctx.reason.<code>`. The matrix:
 *
 * - `measurement_failed`: translated framing with the agent's detail, or the
 *   plain could-not-measure note when there is no detail.
 * - `not_reported`, and any known code whose English still matches: translated.
 * - No code (an agent's own legacy text): as sent, apart from the native case.
 * - Unknown code, or a known code whose English no longer matches (version
 *   skew): the backend sentence as sent in English, kept left to right, and a
 *   neutral translated note in any other language. Never a failure claim for a
 *   reason that may only mean "not measured yet", and never untranslated
 *   framing presented as the translation.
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
    if (isMessageKey(key) && tEn(key) === reason) return t(key);
    return t.locale === DEFAULT_LOCALE && reason ? isolate(reason, 'ltr') : t('ctx.reason.no_figure_yet');
}
