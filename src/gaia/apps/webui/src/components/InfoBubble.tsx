// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { Info } from 'lucide-react';
import './InfoBubble.css';

const GAP = 8;
const EDGE = 8;

/** Where a bubble opens: beside the menu its trigger sits in, or under (else over) the trigger. */
export type BubblePlacement = 'side' | 'below';

interface BubbleOptions {
    id?: string;
    pinned?: boolean;
    onUnpin?: () => void;
    placement?: BubblePlacement;
}

/**
 * A hover/focus bubble owned by any trigger element. Spread `trigger` on the
 * element (it needs to be focusable) and render `bubble(content)` next to it.
 * Hover and keyboard focus open it, Escape closes it, a tap toggles it.
 */
export function useBubble<T extends HTMLElement>({ id: givenId, pinned = false, onUnpin, placement = 'side' }: BubbleOptions = {}) {
    const ownId = useId();
    const id = givenId ?? ownId;
    const anchor = useRef<T>(null);
    const box = useRef<HTMLDivElement>(null);
    const touch = useRef(false);
    const [shown, setShown] = useState(false);
    const open = shown || pinned;
    const [pos, setPos] = useState<{ left: number; top: number } | null>(null);

    useLayoutEffect(() => {
        if (!open) {
            setPos(null);
            return;
        }
        const a = anchor.current?.getBoundingClientRect();
        const b = box.current?.getBoundingClientRect();
        if (!a || !b) return;
        const vw = window.innerWidth;
        const vh = window.innerHeight;
        let left: number;
        let top: number;
        // Beside the menu the trigger sits in, so the bubble never covers the list it describes.
        const side = placement === 'side' ? (anchor.current?.closest('[role="dialog"]')?.getBoundingClientRect() ?? a) : null;
        if (side && side.right + GAP + b.width <= vw - EDGE) {
            left = side.right + GAP;
            top = a.top + a.height / 2 - b.height / 2;
        } else if (side && side.left - GAP - b.width >= EDGE) {
            left = side.left - GAP - b.width;
            top = a.top + a.height / 2 - b.height / 2;
        } else {
            // From the trigger's starting edge, under it when there is room, else over it.
            const rtl = anchor.current ? getComputedStyle(anchor.current).direction === 'rtl' : false;
            const start = placement === 'side' ? a.right - b.width : rtl ? a.right - b.width : a.left;
            left = Math.min(Math.max(EDGE, start), vw - EDGE - b.width);
            const below = a.bottom + GAP;
            top = placement === 'below'
                ? (below + b.height <= vh - EDGE ? below : a.top - GAP - b.height)
                : (a.top - GAP - b.height >= EDGE ? a.top - GAP - b.height : below);
        }
        top = Math.min(Math.max(EDGE, top), vh - EDGE - b.height);
        setPos({ left, top });
    }, [open, placement]);

    useEffect(() => {
        if (!open) return;
        // Placed once on open; a scroll would leave it beside the wrong row.
        const close = () => {
            setShown(false);
            onUnpin?.();
        };
        window.addEventListener('scroll', close, true);
        return () => window.removeEventListener('scroll', close, true);
    }, [open, onUnpin]);

    const trigger = {
        ref: anchor,
        'aria-describedby': open ? id : undefined,
        onMouseEnter: () => { if (!touch.current) setShown(true); },
        onMouseLeave: () => { if (!touch.current) setShown(false); },
        // A tap focuses first and clicks after; opening on both would close it again.
        onFocus: () => { if (!touch.current) setShown(true); },
        onBlur: () => { touch.current = false; setShown(false); },
        onPointerDown: (e: React.PointerEvent) => { touch.current = e.pointerType === 'touch'; },
        onClickCapture: () => { if (touch.current) setShown((v) => !v); },
        onKeyDown: (e: React.KeyboardEvent) => {
            if (e.key === 'Escape' && open) {
                e.stopPropagation();
                setShown(false);
            }
        },
    };

    const bubble = (content: ReactNode) => (open ? createPortal(
        <div
            ref={box}
            id={id}
            role="tooltip"
            className="info-bubble"
            style={pos ? { left: pos.left, top: pos.top } : { left: 0, top: 0, visibility: 'hidden' }}
        >
            {content}
        </div>,
        document.body,
    ) : null);

    return { open, trigger, bubble, close: () => setShown(false), toggle: () => setShown((v) => !v) };
}

/**
 * An info icon whose details open in a bubble on hover or keyboard focus.
 * The bubble renders on document.body so a scrolling popover can't clip it.
 * `pinned` opens it from outside (e.g. a list's keyboard focus); `onUnpin` hears it close on scroll.
 */
export function InfoBubble({ label, warning, children, id, pinned = false, onUnpin, tabIndex, placement }: {
    label: string;
    warning?: boolean;
    children: ReactNode;
    id?: string;
    pinned?: boolean;
    onUnpin?: () => void;
    tabIndex?: number;
    placement?: BubblePlacement;
}) {
    const { trigger, bubble, toggle } = useBubble<HTMLButtonElement>({ id, pinned, onUnpin, placement });
    return (
        <>
            <button
                {...trigger}
                type="button"
                className={`info-bubble-icon${warning ? ' is-warning' : ''}`}
                aria-label={label}
                tabIndex={tabIndex}
                onClickCapture={undefined}
                onClick={(e) => { e.stopPropagation(); toggle(); }}
            >
                <Info size={13} aria-hidden="true" />
            </button>
            {bubble(children)}
        </>
    );
}

/** Any element as a bubble's trigger: a focusable wrapper around *children*. */
export function Bubble({ content, children, className, label, placement = 'below', as: Tag = 'span' }: {
    content: ReactNode;
    children: ReactNode;
    className?: string;
    /** Accessible name when the children alone don't say what the bubble is about. */
    label?: string;
    placement?: BubblePlacement;
    as?: 'span' | 'div' | 'p';
}) {
    const { trigger, bubble } = useBubble<HTMLElement>({ placement });
    return (
        <>
            <Tag
                {...(trigger as unknown as Record<string, unknown>)}
                tabIndex={0}
                role={label ? 'group' : undefined}
                className={`bubble-trigger${className ? ` ${className}` : ''}`}
                aria-label={label}
            >
                {children}
            </Tag>
            {bubble(content)}
        </>
    );
}
