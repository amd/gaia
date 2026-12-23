// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useLayoutEffect, useRef } from 'react';
import { useFollowScroll } from '../hooks/useFollowScroll';
import { useT } from '../i18n/useT';

/** A capped, scrollable run of steps; a live one sticks to its newest row until the user scrolls up. */
export function StepsWindow({ rows, follow, label, children }: { rows: number; follow: boolean; label: string; children: React.ReactNode }) {
    const scrollRef = useRef<HTMLDivElement>(null);
    const followRef = useRef(follow);
    // An edge fades only while rows sit past it, so the first and newest rows are never dimmed.
    const markFade = useCallback(() => {
        const el = scrollRef.current;
        if (!el) return;
        el.classList.toggle('scrolled', el.scrollTop > 0);
        el.classList.toggle('more', el.scrollHeight - el.scrollTop - el.clientHeight > 1);
    }, []);
    const { userScrolling, listProps } = useFollowScroll(scrollRef, followRef, markFade);
    useLayoutEffect(() => {
        const el = scrollRef.current;
        if (el && follow && followRef.current && !userScrolling()) el.scrollTop = el.scrollHeight;
        markFade();
    }, [rows, follow, userScrolling, markFade]);
    return (
        // Focusable so the keyboard can scroll it.
        <div ref={scrollRef} className="flow-steps-rows flow-steps-window" role="region" aria-label={label} tabIndex={0} {...listProps}>
            {children}
        </div>
    );
}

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
