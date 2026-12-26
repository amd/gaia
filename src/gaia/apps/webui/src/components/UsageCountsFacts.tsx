// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useT } from '../i18n/useT';
import { USAGE_COUNT_FIELDS, type UsageCountPayload } from '../types/usageCounts';
import './UsageCounts.css';

const NEVER = ['neverId', 'neverContent', 'neverModels', 'neverPc'] as const;

/** One message exactly as GAIA sends it. */
export function UsagePayload({ title, payload }: { title: string; payload: UsageCountPayload }) {
    return (
        <div>
            <p className="usage-counts-heading">{title}</p>
            <code className="usage-counts-payload" dir="ltr">{JSON.stringify(payload)}</code>
        </div>
    );
}

/** Everything a usage count holds, key by key, and what it never holds. */
export function UsageCountsFacts() {
    const t = useT();
    return (
        <div className="usage-counts-facts">
            <div>
                <p className="usage-counts-heading">{t('usageCounts.sentTitle')}</p>
                <dl className="usage-counts-fields">
                    {USAGE_COUNT_FIELDS.map((field) => (
                        <div key={field}>
                            <dt><code dir="ltr">{field}</code></dt>
                            <dd>{t(`usageCounts.${field}`)}</dd>
                        </div>
                    ))}
                </dl>
            </div>
            <div>
                <p className="usage-counts-heading">{t('usageCounts.neverTitle')}</p>
                <ul className="usage-counts-never">
                    {NEVER.map((key) => <li key={key}>{t(`usageCounts.${key}`)}</li>)}
                </ul>
            </div>
            <p>{t('usageCounts.address')}</p>
        </div>
    );
}
