// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useLayoutEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';

/** How a chat's header gives way to its title: all shown, then no text labels, then the rest in a menu. */
export type HeaderFit = 'full' | 'icons' | 'menu';

const NEXT: Record<HeaderFit, HeaderFit | null> = { full: 'icons', icons: 'menu', menu: null };

function spills(row: Element | null, box: Element): boolean {
    if (!row) return false;
    const inner = row.getBoundingClientRect();
    const outer = box.getBoundingClientRect();
    return inner.left < outer.left - 1 || inner.right > outer.right + 1;
}

/** The chip's branch is cut for want of room, not for being longer than the chip ever gets. */
function squeezed(chip: Element | null): boolean {
    const branch = chip?.querySelector('.git-chip-branch');
    return !!chip && !!branch && branch.scrollWidth > branch.clientWidth + 1 && chip.clientWidth < parseFloat(getComputedStyle(chip).maxWidth) - 4;
}

/** The chip's parts need more than its room, so they would paint over the buttons beside it. */
function overflows(chip: Element | null): boolean {
    return !!chip && (chip.scrollWidth > chip.clientWidth + 1 || spills(chip, chip.parentElement ?? chip));
}

/** Whether *row* had to drop under *before* for want of room. */
function below(row: Element | null, before: Element | null): boolean {
    return !!row && !!before && row.getBoundingClientRect().top >= before.getBoundingClientRect().bottom;
}

/**
 * The fullest header that doesn't cut the title short or push a button out of the window. *content* is everything
 * else that changes its width, so a new title or language measures again.
 */
export function useHeaderFit(content: string) {
    const header = useRef<HTMLElement>(null);
    const [fit, setFit] = useState<HeaderFit>('full');
    const [measured, setMeasured] = useState(content);
    const [resized, setResized] = useState(0);
    if (measured !== content) {
        setMeasured(content);
        setFit('full');
    }
    // Steps down before the browser paints, so nothing flickers.
    useLayoutEffect(() => {
        const el = header.current;
        const title = el?.querySelector('.task-title > span');
        const next = NEXT[fit];
        if (!el || !title || !next) return;
        // On a phone the title has a row of its own, so there only the buttons' room counts, beside the git chip if there is one.
        const right = el.querySelector('.task-header-right');
        const chip = el.querySelector('.git-chip');
        const tight = getComputedStyle(el).flexWrap === 'wrap'
            ? spills(right, el) || below(right, chip)
            : title.scrollWidth > title.clientWidth + 1 || overflows(chip) || (fit === 'full' && squeezed(chip));
        if (tight) setFit(next);
    }, [fit, content, resized]);
    useLayoutEffect(() => {
        const el = header.current;
        if (!el || typeof ResizeObserver === 'undefined') return undefined;
        let width = el.clientWidth;
        const observer = new ResizeObserver(() => {
            const newWidth = el.clientWidth !== width;
            width = el.clientWidth;
            flushSync(() => {
                // Only a new width starts over: the title also changes size when a button joins the row.
                if (newWidth) setFit('full');
                setResized((n) => n + 1);
            });
        });
        observer.observe(el);
        // A button can join the row late, once the chat's messages arrive.
        for (const part of Array.from(el.querySelectorAll('.task-title, .task-header-right, .git-chip-slot'))) observer.observe(part);
        return () => observer.disconnect();
    }, []);
    return { header, fit };
}
