// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { UnsupportedCard } from './UnsupportedCard';
import { isOptionalString } from './primitiveShared';
import { DiffLines } from './DiffLines';
import { visibleName } from '../CalendarApproval';

interface DiffPayload {
    title?: string;
    /** File the diff is of; its name is the title when there is none. */
    path?: string;
    /** Short label next to the title, e.g. "Edited". */
    badge?: string;
    /** Shown instead of the body when there is no text diff to draw. */
    note?: string;
    unified: string;
}

function isDiffPayload(value: unknown): value is DiffPayload {
    if (!value || typeof value !== 'object') return false;
    const v = value as Record<string, unknown>;
    return isOptionalString(v.title)
        && isOptionalString(v.path)
        && isOptionalString(v.badge)
        && isOptionalString(v.note)
        && typeof v.unified === 'string';
}

/** *path* with a break opportunity after each separator, so it wraps between folders. */
function wrappablePath(path: string) {
    return path.split(/(?<=[\\/])/).map((part, i) => (
        <span key={i}>{part}<wbr /></span>
    ));
}

export function DiffCard({ data }: { data: unknown }) {
    if (!isDiffPayload(data)) {
        return <UnsupportedCard variant="invalid" render="diff" data={data} />;
    }
    const title = data.title ?? (data.path ? data.path.split(/[\\/]/).filter(Boolean).pop() : undefined);
    return (
        <div className="render-diff">
            {(title || data.badge) && (
                <div className="render-diff__title">
                    {data.badge && <span className="render-diff__badge">{data.badge}</span>}
                    {title && visibleName(title)}
                </div>
            )}
            {data.path && <div className="render-diff__path" dir="ltr">{wrappablePath(visibleName(data.path))}</div>}
            {data.note && <div className="render-diff__note">{data.note}</div>}
            {data.unified && (
                <div className="render-diff__body">
                    <DiffLines unified={data.unified} />
                </div>
            )}
        </div>
    );
}
