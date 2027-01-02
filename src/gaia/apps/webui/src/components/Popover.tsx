// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { useEscapeLayer } from '../hooks/useEscapeToClose';
import './Popover.css';

interface PopoverProps {
    open: boolean;
    onClose: () => void;
    /** The button that toggles it; kept out of the outside-click check. */
    anchor: React.RefObject<HTMLElement | null>;
    label: string;
    placement?: 'above' | 'below';
    align?: 'start' | 'end';
    className?: string;
    children: ReactNode;
}

/** Anchor offset (6px) plus a margin so the panel never touches the window edge. */
const EDGE_GAP = 14;

/** The box of the nearest ancestor that clips what overflows it, or null when only the window does. */
function clippingBox(el: HTMLElement): DOMRect | null {
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
        if (getComputedStyle(p).overflowY !== 'visible') return p.getBoundingClientRect();
    }
    return null;
}

/** A fixed parent breaks out of any columns above it. */
function clippingColumns(el: HTMLElement): HTMLElement[] {
    const columns: HTMLElement[] = [];
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
        const style = getComputedStyle(p);
        if (style.overflowX && style.overflowX !== 'visible') columns.push(p);
        if (style.position === 'fixed') break;
    }
    return columns;
}

/** A small anchored panel that closes on Escape or an outside click, and returns focus. */
export function Popover({ open, onClose, anchor, label, placement = 'above', align = 'start', className, children }: PopoverProps) {
    const ref = useRef<HTMLDivElement>(null);
    const [side, setSide] = useState(placement);
    const [room, setRoom] = useState<number | null>(null);
    const [shift, setShift] = useState(0);
    const leave = useRef(onClose);
    useEffect(() => { leave.current = onClose; });

    // Flip when the preferred side can't hold the menu, and cap it to the room it has.
    useLayoutEffect(() => {
        const el = ref.current;
        if (!open || !el) return;
        const columns = clippingColumns(el);
        let placedAt: DOMRect | undefined;
        const place = () => {
            const a = anchor.current?.getBoundingClientRect();
            if (!a) return;
            placedAt = a;
            // Fit the chat before measuring: narrowing the menu can wrap rows and move its inline end.
            let from = 0;
            let to = window.innerWidth;
            for (const column of columns) {
                const box = column.getBoundingClientRect();
                from = Math.max(from, box.left);
                to = Math.min(to, box.right);
            }
            if (to <= from) return;
            const span = Math.max(0, Math.floor(to - from) - 2 * EDGE_GAP);
            el.style.setProperty('--popover-span', `${span}px`);
            // An ancestor that clips (the app's main column does) can end before the window does.
            const clip = clippingBox(el);
            const above = a.top - Math.max(0, clip?.top ?? 0) - EDGE_GAP;
            const below = Math.min(window.innerHeight, clip?.bottom ?? window.innerHeight) - a.bottom - EDGE_GAP;
            const preferred = placement === 'above' ? above : below;
            const other = placement === 'above' ? below : above;
            const flip = el.scrollHeight > preferred && other > preferred;
            setSide(flip ? (placement === 'above' ? 'below' : 'above') : placement);
            setRoom(Math.max(0, Math.floor(flip ? other : preferred)));
            // Slide sideways so a wide panel anchored near one edge stays in view.
            // Layout ignores the opening transform and any shift from the previous measurement.
            const parent = el.offsetParent;
            // The panel is position: absolute (Popover.css), so offsetParent is null only while it is closed or hidden.
            if (!parent) return;
            const naturalLeft = parent.getBoundingClientRect().left + parent.clientLeft - parent.scrollLeft + el.offsetLeft;
            // Keep the box inside the gutter; one too wide for it keeps its inline start.
            const width = el.offsetWidth;
            const rtl = getComputedStyle(el).direction === 'rtl';
            const left = width > span
                ? (rtl ? to - EDGE_GAP - width : from + EDGE_GAP)
                : Math.min(Math.max(naturalLeft, from + EDGE_GAP), to - EDGE_GAP - width);
            setShift(left - naturalLeft);
        };
        place();
        // Content arrives after open (e.g. the model list), so re-measure when it changes.
        const observer = new MutationObserver(place);
        observer.observe(el, { childList: true, subtree: true });
        // Sizes can change with no DOM edit (a font arriving), and the box it hangs from moves it.
        const sized = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(place);
        // Opening or dragging the browser pane can resize the chat without resizing the window or chip.
        for (const target of [el, anchor.current, el.offsetParent, ...columns]) {
            if (target) sized?.observe(target);
        }
        window.addEventListener('resize', place);
        // A growing message box or an arriving notice moves the anchor without resizing anything above.
        const start = anchor.current?.getBoundingClientRect();
        let seen = !!start && start.bottom > 0 && start.top < window.innerHeight;
        let frame = 0;
        const follow = () => {
            const box = anchor.current?.getBoundingClientRect();
            if (box && (box.left !== placedAt?.left || box.top !== placedAt?.top)) {
                place();
                // Its button has scrolled away, and the menu would follow it out of sight.
                const clip = clippingBox(el);
                const out = box.height > 0 && (box.bottom <= Math.max(0, clip?.top ?? 0)
                    || box.top >= Math.min(window.innerHeight, clip?.bottom ?? window.innerHeight));
                if (out && seen) {
                    if (el.contains(document.activeElement)) anchor.current?.focus({ preventScroll: true });
                    return leave.current();
                }
                seen ||= !out;
            }
            frame = requestAnimationFrame(follow);
        };
        frame = requestAnimationFrame(follow);
        return () => {
            cancelAnimationFrame(frame);
            observer.disconnect();
            sized?.disconnect();
            window.removeEventListener('resize', place);
        };
    }, [open, placement, anchor]);

    useEscapeLayer(open);
    useEffect(() => {
        if (!open) return;
        const first = ref.current?.querySelector<HTMLElement>('button:not(:disabled), input, [tabindex="0"]');
        // A tall popover opens at its top, even when its first button sits at the bottom.
        first?.focus({ preventScroll: true });
        const onDown = (e: MouseEvent) => {
            const t = e.target as Node;
            if (ref.current?.contains(t) || anchor.current?.contains(t)) return;
            onClose();
        };
        const onKey = (e: KeyboardEvent) => {
            if (e.key !== 'Escape') return;
            e.stopPropagation();
            e.preventDefault();
            onClose();
            anchor.current?.focus();
        };
        document.addEventListener('mousedown', onDown);
        document.addEventListener('keydown', onKey, true);
        return () => {
            document.removeEventListener('mousedown', onDown);
            document.removeEventListener('keydown', onKey, true);
        };
    }, [open, onClose, anchor]);

    if (!open) return null;
    return (
        <div
            ref={ref}
            className={`popover popover-${side} popover-${align}${className ? ` ${className}` : ''}`}
            style={{
                ...(room === null ? {} : { '--popover-room': `${room}px` }),
                // popoverIn animates transform, so keep placement on a separate property.
                ...(shift ? { translate: `${shift}px` } : {}),
            } as CSSProperties}
            role="dialog"
            aria-label={label}
        >
            {children}
        </div>
    );
}
