// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createElement, useRef, useState, type ReactNode } from 'react';
import { Presence } from './Presence';
import type { PresenceKind } from './spec';

export interface AnimatedRowsProps<T> {
    items: readonly T[];
    getKey: (item: T) => string | number;
    /** The row's content; called with the last item a row had while it leaves. */
    render: (item: T) => ReactNode;
    /** The container's tag: `ul` for `li` rows. */
    as?: 'div' | 'ul';
    className?: string;
    rowAs?: 'div' | 'li';
    rowClassName?: (item: T) => string | undefined;
    kind?: PresenceKind;
    /** Extra props for the container, e.g. aria attributes. */
    containerProps?: Record<string, unknown>;
}

/** Rows removed from `prev` stay at their place among `next` until they finish leaving. */
export function mergeKeys(prev: string[], next: string[]): string[] {
    const out = [...next];
    const nextSet = new Set(next);
    let anchor = -1;
    for (const key of prev) {
        if (nextSet.has(key)) {
            anchor = out.indexOf(key);
        } else {
            if (!out.includes(key)) out.splice(anchor + 1, 0, key);
            anchor = out.indexOf(key);
        }
    }
    return out;
}

/** A list whose rows fade in when added and out when removed, collapsing so the rows below slide up. Renders nothing once empty. */
export function AnimatedRows<T>({
    items, getKey, render, as = 'div', className, rowAs = 'div', rowClassName, kind = 'height', containerProps,
}: AnimatedRowsProps<T>) {
    const keys = items.map((item) => String(getKey(item)));
    const [rows, setRows] = useState(keys);
    const lastItems = useRef(new Map<string, T>());
    for (const item of items) lastItems.current.set(String(getKey(item)), item);
    const merged = mergeKeys(rows, keys);
    if (merged.length !== rows.length || merged.some((k, i) => k !== rows[i])) setRows(merged);
    const present = new Set(keys);
    if (rows.length === 0) return null;
    return createElement(
        as,
        { className, ...containerProps },
        rows.map((key) => {
            const item = lastItems.current.get(key) as T;
            return (
                <Presence
                    key={key}
                    as={rowAs}
                    kind={kind}
                    show={present.has(key)}
                    className={rowClassName?.(item)}
                    onExited={() => {
                        lastItems.current.delete(key);
                        setRows((r) => r.filter((k) => k !== key));
                    }}
                >
                    {render(item)}
                </Presence>
            );
        }),
    );
}
