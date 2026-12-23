// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { ApiError } from '../../services/api';
import { requestErrorParam } from '../../utils/requestErrors';
import type { Translate } from '../../i18n/useT';
import type { MessageKey } from '../../i18n/registry';

/** Why a file can't be shown or saved, by the backend's `status`. */
const REFUSALS: Record<string, MessageKey> = {
    not_in_chat: 'docPane.error.notInChat',
    gone: 'docPane.error.gone',
    too_large: 'docPane.error.tooLarge',
    not_text: 'docPane.error.notText',
    protected: 'docPane.error.protected',
    symlink: 'docPane.error.symlink',
    outside: 'docPane.error.outside',
    locked: 'docPane.error.locked',
    unreadable: 'docPane.error.unreadable',
    bad_path: 'docPane.error.badPath',
    save_failed: 'docPane.error.saveFailed',
    read_only_encoding: 'docPane.readOnly.encoding',
    read_only_hard_link: 'docPane.readOnly.hard_link',
    network: 'filePreview.error.network',
    folder: 'filePreview.error.folder',
    damaged: 'filePreview.error.damaged',
    password: 'filePreview.error.password',
};

export const reasonOf = (err: unknown): string | null => (err instanceof ApiError ? err.reason : null);

export function refusalText(t: Translate, err: unknown): string {
    const key = REFUSALS[reasonOf(err) ?? ''];
    return key ? t(key) : t('docPane.error.other', { error: requestErrorParam(err) });
}
