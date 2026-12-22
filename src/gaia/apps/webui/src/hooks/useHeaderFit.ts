// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useLayoutEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';

/** How a chat's header gives way to its title: all shown, then no text labels, then the rest in a menu. */
export type HeaderFit = 'full' | 'icons' | 'menu';

const NEXT: Record<HeaderFit, HeaderFit | null> = { full: 'icons', icons: 'menu', menu: null };

/**
 * The fullest header that doesn't cut the title short. *content* is everything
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
        // On a phone the title has a row of its own, so moving a button would win it nothing.
        if (!el || !title || !next || getComputedStyle(el).flexWrap === 'wrap') return;
        if (title.scrollWidth > title.clientWidth + 1) setFit(next);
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
        const title = el.querySelector('.task-title');
        if (title) observer.observe(title);
        return () => observer.disconnect();
    }, []);
    return { header, fit };
}
