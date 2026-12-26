// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useLayoutEffect, useRef } from 'react';
import { useFollowScroll } from '../hooks/useFollowScroll';

export function useRevealSteps(open: boolean) {
    const card = useRef<HTMLDivElement>(null);
    // Opening the live log can put its newest step behind the composer.
    // Only the disclosure changes open. A new stage may remount the log.
    useLayoutEffect(() => {
        const log = card.current?.querySelector<HTMLElement>('.flow-steps-window');
        const chat = log?.closest<HTMLElement>('.messages-scroll');
        if (!log || !chat || !open) return;
        const viewport = chat.getBoundingClientRect();
        const bottom = log.getBoundingClientRect().bottom;
        const top = (log.closest('.flow-group') ?? log).getBoundingClientRect().top;
        const shift = Math.min(bottom - viewport.bottom + 12, top - viewport.top);
        if (shift > 0) chat.scrollTop += shift;
    }, [open]);
    return card;
}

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
