// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useLayoutEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';

/** How a chat's header gives way to its title: all shown, then no text labels, then the rest in a menu. */
export type HeaderFit = 'full' | 'icons' | 'menu';

const NEXT: Record<HeaderFit, HeaderFit | null> = { full: 'icons', icons: 'menu', menu: null };

function titleNeedsRoom(title: Element | null): boolean {
    if (!title) return false;
    const width = title.clientWidth;
    // Typing a longer name doesn't resize the input, so leave space from the first keystroke.
    return title.scrollWidth > width + 1 || (title instanceof HTMLInputElement && width > 0 && width < 120);
}

function spills(row: Element | null, box: Element, style: CSSStyleDeclaration): boolean {
    if (!row) return false;
    const inner = row.getBoundingClientRect();
    const outer = box.getBoundingClientRect();
    if (!outer.width || !inner.width) return false;
    // Native window controls occupy the header's padding.
    return inner.left < outer.left + (parseFloat(style.paddingLeft) || 0) - 1
        || inner.right > outer.right - (parseFloat(style.paddingRight) || 0) + 1;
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
        const next = NEXT[fit];
        if (!el || !next) return;
        const title = el.querySelector('.task-title > span, .title-edit');
        const style = getComputedStyle(el);
        // On a phone the title has a row of its own, so there only the buttons' own room counts.
        const tight = (style.flexWrap !== 'wrap' && titleNeedsRoom(title))
            || spills(el.querySelector('.task-header-right'), el, style);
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
        for (const part of Array.from(el.querySelectorAll('.task-header-left, .task-header-right'))) observer.observe(part);
        return () => observer.disconnect();
    }, []);
    return { header, fit };
}
