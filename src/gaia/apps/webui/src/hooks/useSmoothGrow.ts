// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, type RefObject } from 'react';
import { durationMs, prefersReducedMotion } from '../utils/motion';

/** How far a running growth still has to go, in pixels. */
function remaining(run: { by: number; animation: Animation } | null): number {
    if (!run) return 0;
    return run.by * (1 - (run.animation.effect?.getComputedTiming().progress ?? 1));
}

/**
 * Eases the message box between heights. Layout takes the new height at once, so
 * the text box measures itself as before and nothing waits; only what is painted
 * catches up: the box's surface (its ::before), its text and the row under it.
 *
 * `share` is how much of a change its top edge takes: all of it for a box fixed
 * at the bottom, half for one centred on the page. `around` holds a centred
 * box's neighbours, which move with its edges.
 */
export function useSmoothGrow(boxRef: RefObject<HTMLElement | null>, share: number, around?: RefObject<HTMLElement | null>): void {
    useEffect(() => {
        const box = boxRef.current;
        if (!box || typeof ResizeObserver === 'undefined' || typeof box.animate !== 'function') return;
        const field = box.querySelector<HTMLElement>('.composer-field');
        let height: number | null = null;
        let width = 0;
        let fieldHeight = 0;
        let run: { by: number; animation: Animation } | null = null;
        let running: Animation[] = [];

        const observer = new ResizeObserver(() => {
            // Read just after layout, so neither forces one.
            const next = { height: box.offsetHeight, width: box.offsetWidth, field: field?.offsetHeight ?? 0 };
            const grew = height === null || next.width !== width ? 0 : next.height - height;
            const fieldGrew = next.field - fieldHeight;
            ({ height, width, field: fieldHeight } = next);
            if (!grew || prefersReducedMotion()) return;
            const by = grew + remaining(run);
            running.forEach((a) => a.cancel());
            const root = getComputedStyle(document.documentElement);
            const timing = { duration: durationMs(by > 0 ? '--duration-fast' : '--duration'), easing: root.getPropertyValue('--ease').trim(), fill: 'backwards' as const };
            const top = by * share;
            const bottom = by - top;
            const slide = (el: Element | null | undefined, y: number) => {
                if (el && y) running.push(el.animate([{ transform: `translateY(${y}px)` }, { transform: 'none' }], timing));
            };
            const animation = box.animate(
                [{ insetBlockStart: `${top}px`, insetBlockEnd: `${bottom}px` }, { insetBlockStart: '0px', insetBlockEnd: '0px' }],
                { ...timing, pseudoElement: '::before' },
            );
            running = [animation];
            run = { by, animation };
            if (by > 0 && fieldGrew > 0) for (const el of field?.children ?? []) slide(el, top);
            slide(box.lastElementChild, -bottom);
            slide(box.nextElementSibling, -bottom);
            const wrap = around?.current && [...around.current.children].find((el) => el.contains(box));
            if (wrap) {
                for (let el = wrap.previousElementSibling; el; el = el.previousElementSibling) slide(el, top);
                for (let el = wrap.nextElementSibling; el; el = el.nextElementSibling) slide(el, -bottom);
            }
        });
        observer.observe(box);
        return () => {
            observer.disconnect();
            running.forEach((a) => a.cancel());
        };
    }, [boxRef, share, around]);
}
