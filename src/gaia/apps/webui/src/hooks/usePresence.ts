// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Leaving without vanishing: an element (or list row) that goes away stays
 * mounted with `is-leaving` until its CSS exit animation ends. Without an
 * animation (reduced motion ends it at once, jsdom has none) it goes at once.
 */

import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';

function whenSettled(el: Element | null | undefined, done: () => void): () => void {
    const anims = typeof el?.getAnimations === 'function' ? el.getAnimations() : [];
    if (anims.length === 0) {
        done();
        return () => undefined;
    }
    let live = true;
    void Promise.all(anims.map((a) => a.finished.catch(() => undefined))).then(() => { if (live) done(); });
    return () => { live = false; };
}

/** One element: `mounted` stays true while it plays its exit. */
export function usePresence<T extends Element>(show: boolean): { mounted: boolean; leaving: boolean; ref: RefObject<T | null> } {
    const ref = useRef<T>(null);
    const [mounted, setMounted] = useState(show);
    const leaving = mounted && !show;
    useEffect(() => { if (show) setMounted(true); }, [show]);
    useLayoutEffect(() => {
        if (!leaving) return undefined;
        return whenSettled(ref.current, () => setMounted(false));
    }, [leaving]);
    return { mounted: mounted || show, leaving, ref };
}

export interface Present<T> {
    item: T;
    /** Turned up after the first render: plays its entrance. */
    entering: boolean;
    leaving: boolean;
}

/**
 * A list whose removed rows play their exit before going. Rows are found in
 * *container* by `data-key`; a row new since the first render is `entering`.
 */
export function usePresentList<T>(items: T[], keyOf: (item: T) => string, container: RefObject<HTMLElement | null>): Present<T>[] {
    const seen = useRef<Set<string> | null>(null);
    const [gone, setGone] = useState<Map<string, { item: T; index: number }>>(new Map());
    const prev = useRef<T[]>(items);
    const keys = new Set(items.map(keyOf));

    // Rows that just left, kept where they were.
    if (prev.current !== items) {
        const left = new Map(gone);
        let changed = false;
        prev.current.forEach((item, index) => {
            const k = keyOf(item);
            if (!keys.has(k) && !left.has(k)) { left.set(k, { item, index }); changed = true; }
        });
        for (const k of left.keys()) if (keys.has(k)) { left.delete(k); changed = true; }
        prev.current = items;
        if (changed) setGone(left);
    }

    const firstRender = seen.current === null;
    const known = seen.current ?? new Set(keys);
    const out: Present<T>[] = items.map((item) => ({ item, entering: !firstRender && !known.has(keyOf(item)), leaving: false }));
    for (const { item, index } of gone.values()) out.splice(Math.min(index, out.length), 0, { item, entering: false, leaving: true });

    useEffect(() => { seen.current = new Set([...(seen.current ?? []), ...keys]); });

    const goneKeys = [...gone.keys()].join('\n');
    useLayoutEffect(() => {
        if (!goneKeys) return undefined;
        const stops = goneKeys.split('\n').map((k) => {
            const el = container.current?.querySelector(`[data-key="${CSS.escape(k)}"]`);
            return whenSettled(el, () => setGone((g) => { const next = new Map(g); next.delete(k); return next; }));
        });
        return () => stops.forEach((s) => s());
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [goneKeys]);

    return out;
}

/** True after *value* has changed at least once since mount; `key` changes with it, to replay a one-shot animation. */
export function useChanged<V>(value: V): { changed: boolean; key: number } {
    const first = useRef(value);
    const count = useRef(0);
    const last = useRef(value);
    if (!Object.is(last.current, value)) {
        last.current = value;
        count.current += 1;
    }
    return { changed: !Object.is(first.current, value) || count.current > 0, key: count.current };
}
