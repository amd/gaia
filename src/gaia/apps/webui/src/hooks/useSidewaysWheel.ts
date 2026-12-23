// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, type RefObject } from 'react';

/** Lets a plain mouse wheel scroll *ref*, a row that runs sideways and shows no scrollbar. */
export function useSidewaysWheel(ref: RefObject<HTMLElement | null>, present: boolean): void {
    useEffect(() => {
        const row = ref.current;
        if (!row) return undefined;
        const onWheel = (e: WheelEvent) => {
            if (e.ctrlKey || e.shiftKey || Math.abs(e.deltaY) <= Math.abs(e.deltaX)) return;
            const before = row.scrollLeft;
            const step = e.deltaMode === WheelEvent.DOM_DELTA_LINE ? e.deltaY * 16 : e.deltaY;
            row.scrollLeft += getComputedStyle(row).direction === 'rtl' ? -step : step;
            // At either end the wheel goes on to the page.
            if (row.scrollLeft !== before) e.preventDefault();
        };
        row.addEventListener('wheel', onWheel, { passive: false });
        return () => row.removeEventListener('wheel', onWheel);
    }, [ref, present]);
}
