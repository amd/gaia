// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useT } from '../i18n/useT';

/** The last lines a running command printed, under its row. */
export function LiveOutput({ lines }: { lines?: string[] }) {
    const t = useT();
    if (!lines?.length) return null;
    return (
        <div className="flow-tool-live" role="group" aria-label={t('activity.liveOutput')}>
            {/* Output is left-to-right code, in an Arabic page too. */}
            <pre dir="ltr">
                {lines.map((line, i) => (
                    <div key={i} className="flow-tool-live-line">{line}</div>
                ))}
            </pre>
        </div>
    );
}
