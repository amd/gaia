// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useT } from '../../i18n/useT';
import { CopyButton } from './CopyButton';

/** Raw detail for troubleshooting (a log, an error as reported), with a button that copies it. */
export function CopyPre({ text }: { text: string | null | undefined }) {
    const t = useT();
    const shown = text ?? '';
    return (
        <div className="dl-pre">
            <pre dir="ltr">{shown}</pre>
            {shown && <span className="dl-pre-copy"><CopyButton text={() => shown} label={t('setup.logs.copy')} /></span>}
        </div>
    );
}
