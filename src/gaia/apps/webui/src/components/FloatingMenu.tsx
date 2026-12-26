// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import { useEscapeLayer } from '../hooks/useEscapeToClose';
import './Popover.css';

const EDGE_GAP = 8;

/** Where a menu opened at (x, y) goes so all of it stays in the window. */
export function useMenuPlacement(ref: RefObject<HTMLElement | null>, x: number, y: number): { left: number; top: number } {
    const [pos, setPos] = useState<{ left: number; top: number }>({ left: x, top: y });

    useLayoutEffect(() => {
        const el = ref.current;
        if (!el) return;
        const vw = window.innerWidth;
        const vh = window.innerHeight;
        const width = el.offsetWidth;
        const height = el.offsetHeight;
        const rtl = getComputedStyle(el).direction === 'rtl';

        const rawLeft = rtl
            ? (x - width >= EDGE_GAP ? x - width : x)
            : (x + width <= vw - EDGE_GAP ? x : x - width);
        const rawTop = y + height <= vh - EDGE_GAP ? y : y - height;

        const maxLeft = Math.max(EDGE_GAP, vw - width - EDGE_GAP);
        const maxTop = Math.max(EDGE_GAP, vh - height - EDGE_GAP);
        setPos({
            left: Math.min(Math.max(rawLeft, EDGE_GAP), maxLeft),
            top: Math.min(Math.max(rawTop, EDGE_GAP), maxTop),
        });
    }, [ref, x, y]);
    return pos;
}

interface FloatingMenuProps {
    x: number;
    y: number;
    label: string;
    /** Escape gives the focus back to it. */
    returnFocusTo: HTMLElement | null;
    onClose: () => void;
    children: ReactNode;
}

/** A menu over the page at a point, for places whose own box would clip it. Its items are `role="menuitem"`. */
export function FloatingMenu({ x, y, label, returnFocusTo, onClose, children }: FloatingMenuProps) {
    const menuRef = useRef<HTMLDivElement>(null);
    const pos = useMenuPlacement(menuRef, x, y);

    useEscapeLayer(true);

    useEffect(() => {
        const first = menuRef.current?.querySelector<HTMLElement>('[role="menuitem"]:not(:disabled)');
        first?.focus({ preventScroll: true });
    }, [x, y]);

    useEffect(() => {
        const onDown = (e: MouseEvent) => {
            if (menuRef.current?.contains(e.target as Node)) return;
            onClose();
        };
        const onScroll = (e: Event) => {
            if (menuRef.current?.contains(e.target as Node)) return;
            onClose();
        };
        const onKey = (e: KeyboardEvent) => {
            if (e.key === 'Escape') {
                e.stopPropagation();
                e.preventDefault();
                onClose();
                returnFocusTo?.focus();
                return;
            }
            if (e.key === 'Tab') {
                onClose();
                return;
            }
            const items = Array.from(
                menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled)') ?? [],
            );
            if (items.length === 0) return;
            const current = items.indexOf(document.activeElement as HTMLElement);
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                items[(current + 1) % items.length].focus();
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                items[(current - 1 + items.length) % items.length].focus();
            } else if (e.key === 'Home') {
                e.preventDefault();
                items[0].focus();
            } else if (e.key === 'End') {
                e.preventDefault();
                items[items.length - 1].focus();
            }
        };
        document.addEventListener('mousedown', onDown);
        document.addEventListener('keydown', onKey, true);
        document.addEventListener('scroll', onScroll, true);
        window.addEventListener('resize', onClose);
        window.addEventListener('blur', onClose);
        return () => {
            document.removeEventListener('mousedown', onDown);
            document.removeEventListener('keydown', onKey, true);
            document.removeEventListener('scroll', onScroll, true);
            window.removeEventListener('resize', onClose);
            window.removeEventListener('blur', onClose);
        };
    }, [onClose, returnFocusTo]);

    return createPortal(
        <div
            ref={menuRef}
            className="popover floating-menu"
            style={{ left: pos.left, top: pos.top }}
            role="menu"
            aria-label={label}
            onContextMenu={(e) => e.preventDefault()}
        >
            {children}
        </div>,
        document.body,
    );
}
