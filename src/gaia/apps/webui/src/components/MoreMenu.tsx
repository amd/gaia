// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useRef, useState, type ReactNode } from 'react';
import { MoreHorizontal } from 'lucide-react';
import { Popover } from './Popover';

/**
 * The "…" button for actions a narrow row has no room for; its menu names each in full.
 * Hidden rather than unmounted when not *shown*, so measuring the row again can't drop its focus.
 */
export function MoreMenu({ label, shown, children }: { label: string; shown: boolean; children: (close: () => void) => ReactNode }) {
    const anchor = useRef<HTMLButtonElement>(null);
    const [open, setOpen] = useState(false);
    const dismiss = useCallback(() => setOpen(false), []);
    return (
        <span className="more-menu" hidden={!shown}>
            <button
                ref={anchor}
                type="button"
                className="btn-icon-sm"
                onClick={() => setOpen((v) => !v)}
                aria-label={label}
                aria-expanded={open}
                title={label}
            >
                <MoreHorizontal size={15} aria-hidden="true" />
            </button>
            <Popover open={open && shown} onClose={dismiss} anchor={anchor} label={label} placement="below" align="end">
                {children(() => { dismiss(); anchor.current?.focus(); })}
            </Popover>
        </span>
    );
}
