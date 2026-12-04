// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { ApiError } from '../services/api';
import type { MessageKey } from '../i18n/registry';
import type { Translate } from '../i18n/useT';
import { isNetworkError, requestErrorText } from './requestErrors';

const SAVE_ERRORS: Record<string, MessageKey> = {
    features_chat_busy: 'features.error.chatBusy',
    features_setup_busy: 'features.error.setupBusy',
    features_restart_failed: 'features.error.restartFailed',
    features_invalid: 'features.error.failed',
};

/** A refused Features change in the UI's words, never the server's sentence. */
export function harnessSaveErrorText(err: unknown, t: Translate): string {
    if (err instanceof ApiError) return t(SAVE_ERRORS[err.reason ?? ''] ?? 'features.error.failed');
    return isNetworkError(err) ? requestErrorText(err, t) : t('features.error.failed');
}
