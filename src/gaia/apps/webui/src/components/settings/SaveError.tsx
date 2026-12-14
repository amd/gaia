// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { AlertCircle } from 'lucide-react';
import { useT } from '../../i18n/useT';

/** A setting that did not save, with the reason the backend gave. */
export function SaveError({ message }: { message: string }) {
    const t = useT();
    return (
        <div className="model-warning" role="alert">
            <AlertCircle size={14} />
            <div className="model-warning-content">
                <strong>{t('settings.advanced.saveFailed')}</strong>
                <p>{message}</p>
            </div>
        </div>
    );
}
