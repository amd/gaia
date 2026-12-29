// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useT } from '../../i18n/useT';
import { displayModelName } from '../../stores/modelStore';
import type { SetupConfirm } from '../../types';
import { ConfirmSheet } from './ConfirmSheet';
import { diskShortTitle, diskWarningText } from './diskSpace';

interface Props {
    model: string;
    detail: SetupConfirm;
    onConfirm: () => void;
    onCancel: () => void;
}

/** The server checked this model alone, even when more are waiting. */
export function DownloadConfirmation({ model, detail, onConfirm, onCancel }: Props) {
    const t = useT();
    return (
        <ConfirmSheet
            title={diskShortTitle(detail.need_gb, detail.free_gb, t)}
            confirmLabel={t('setup.confirm.downloadAnyway')}
            cancelLabel={t('setup.cancel')}
            onConfirm={onConfirm}
            onCancel={onCancel}
        >
            <p>{t('modelMenu.downloadConfirmNoSize', { name: displayModelName(model) })}</p>
            <p>{diskWarningText(detail, t)}</p>
        </ConfirmSheet>
    );
}
