// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { Info } from 'lucide-react';
import { useEscapeToClose } from '../hooks/useEscapeToClose';
import './InfoBubble.css';

const GAP = 8;
const EDGE = 8;
/** Wider than this, a dialog is a page of its own and not a menu to open beside. */
const MENU_MAX = 480;

/**
 * An info icon whose details open in a bubble on hover or keyboard focus.
 * The bubble renders on document.body so a scrolling popover can't clip it.
 * `pinned` opens it from outside (e.g. a list's keyboard focus); `onUnpin` hears it close on scroll.
 */
export function InfoBubble({ label, warning, children, id: givenId, pinned = false, onUnpin, tabIndex }: {
    label: string;
    warning?: boolean;
    children: ReactNode;
    id?: string;
    pinned?: boolean;
    onUnpin?: () => void;
    tabIndex?: number;
}) {
    const ownId = useId();
    const id = givenId ?? ownId;
    const icon = useRef<HTMLButtonElement>(null);
    const bubble = useRef<HTMLDivElement>(null);
    const [hovered, setOpen] = useState(false);
    // A tap may click the button with or without focusing it.
    const [kept, keep] = useState(false);
    const own = hovered || kept;
    const open = own || pinned;
    const dismiss = () => {
        setOpen(false);
        keep(false);
    };
    useEscapeToClose(own, dismiss);
    const [pos, setPos] = useState<{ left: number; top: number } | null>(null);

    const place = () => {
        const a = icon.current?.getBoundingClientRect();
        const b = bubble.current?.getBoundingClientRect();
        if (!icon.current || !a || !b) return;
        // Beside the menu the icon sits in, so the bubble never covers the list it describes.
        const dialog = icon.current.closest('[role="dialog"]')?.getBoundingClientRect();
        const menu = dialog && dialog.width <= MENU_MAX ? dialog : undefined;
        const side = menu ?? a;
        const vw = window.innerWidth;
        const vh = window.innerHeight;
        const right = side.right + GAP + b.width <= vw - EDGE ? side.right + GAP : undefined;
        const before = side.left - GAP - b.width >= EDGE ? side.left - GAP - b.width : undefined;
        // Beside a heading, open away from its words.
        const rtl = !menu && getComputedStyle(icon.current).direction === 'rtl';
        const beside = rtl ? before ?? right : right ?? before;
        // No room beside it (a narrow window): above the icon, or below it.
        const left = beside ?? Math.min(Math.max(EDGE, a.right - b.width), vw - EDGE - b.width);
        const top = beside !== undefined ? a.top + a.height / 2 - b.height / 2
            : a.top - GAP - b.height >= EDGE ? a.top - GAP - b.height : a.bottom + GAP;
        setPos({ left, top: Math.min(Math.max(EDGE, top), vh - EDGE - b.height) });
    };
    useLayoutEffect(() => {
        if (!open) {
            setPos(null);
            return;
        }
        place();
        window.addEventListener('resize', place);
        return () => window.removeEventListener('resize', place);
    }, [open]);

    // A tap that never focused the button cannot produce a blur. Listen
    // in capture so another control can still handle its own interaction.
    useEffect(() => {
        if (!kept) return;
        const outside = (event: Event) => {
            if (event.target instanceof Node && !icon.current?.contains(event.target)) dismiss();
        };
        document.addEventListener('pointerdown', outside, true);
        document.addEventListener('focusin', outside, true);
        return () => {
            document.removeEventListener('pointerdown', outside, true);
            document.removeEventListener('focusin', outside, true);
        };
    }, [kept]);

    useEffect(() => {
        if (!open) return;
        const follow = () => {
            const a = icon.current?.getBoundingClientRect();
            const seen = a && document.elementFromPoint?.(a.left + a.width / 2, a.top + a.height / 2);
            // Tabbing to an icon can scroll it into view, so a scroll alone is no reason to close.
            if (!pinned && seen && icon.current?.contains(seen)) return place();
            dismiss();
            onUnpin?.();
        };
        window.addEventListener('scroll', follow, true);
        return () => window.removeEventListener('scroll', follow, true);
    }, [open, pinned, onUnpin]);

    return (
        <>
            <button
                ref={icon}
                type="button"
                className={`info-bubble-icon${warning ? ' is-warning' : ''}`}
                aria-label={label}
                tabIndex={tabIndex}
                aria-describedby={open ? id : undefined}
                onMouseEnter={() => setOpen(true)}
                onMouseLeave={() => setOpen(false)}
                onFocus={() => setOpen(true)}
                onBlur={dismiss}
                onClick={(e) => { e.stopPropagation(); if (kept) dismiss(); else keep(true); }}
                onKeyDown={(e) => {
                    if (e.key === 'Escape' && open) {
                        e.stopPropagation();
                        dismiss();
                    }
                }}
            >
                <Info size={13} aria-hidden="true" />
            </button>
            {open && createPortal(
                <div
                    ref={bubble}
                    id={id}
                    role="tooltip"
                    className="info-bubble"
                    style={pos ? { left: pos.left, top: pos.top } : { left: 0, top: 0, visibility: 'hidden' }}
                >
                    {children}
                </div>,
                document.body,
            )}
        </>
    );
}
