// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useRef, useState, type KeyboardEvent, type MouseEvent, type PointerEvent } from 'react';
import { durationMs, prefersReducedMotion } from '../utils/motion';

/** Move one starter into the gap, preserving the order of its neighbors. */
export function moveStarter<T>(items: readonly T[], from: number, to: number): T[] {
    const next = items.slice();
    const [item] = next.splice(from, 1);
    next.splice(to, 0, item);
    return next;
}

interface Drag {
    id: number;
    start: number;
    step: number;
    from: number;
    to: number;
    moved: boolean;
}

export function useCardOrder(count = 3) {
    const [slots, setSlots] = useState([0, 1, 2]);
    // Keep the unused positions for the next hand. A drag or Alt+Arrow
    // can only target a slot that's actually present on the screen.
    const order = slots.filter((i) => i < count);
    const setOrder = (shown: number[]) => setSlots([...shown, ...slots.filter((i) => i >= count)]);
    const drag = useRef<Drag | null>(null);
    const suppressClick = useRef(false);

    function start(e: PointerEvent<HTMLElement>, from: number) {
        suppressClick.current = false;
        if (e.button !== 0 || !e.isPrimary || drag.current) return;
        const button = e.currentTarget;
        const row = button.parentElement!;
        if (row.children.length < 2) return;
        const step = (row.children[1] as HTMLElement).offsetLeft - (row.children[0] as HTMLElement).offsetLeft;
        if (!step || row.clientWidth < 480) return;
        const target = (e.target as HTMLElement).closest('button') ?? button;
        if (target.hasAttribute('data-no-drag')) return;
        target.setPointerCapture(e.pointerId);
        button.style.setProperty('--grip', String((e.clientX - button.getBoundingClientRect().left) / button.offsetWidth - .5));
        drag.current = { id: e.pointerId, start: e.clientX, step, from, to: from, moved: false };
    }

    function move(e: PointerEvent<HTMLElement>) {
        const held = drag.current;
        if (!held || held.id !== e.pointerId) return;
        const dx = e.clientX - held.start;
        if (!held.moved && Math.abs(dx) < 5) return;
        held.moved = true;
        const button = e.currentTarget;
        const pos = held.from + dx / held.step;
        const bounded = Math.max(0, Math.min(order.length - 1, pos));
        const over = (pos - bounded) * held.step;
        const x = (bounded - held.from) * held.step + 24 * Math.tanh(over / 24);
        button.classList.add('is-held');
        button.style.translate = `${x}px -8px`;
        if (held.to === Math.round(bounded)) return;
        held.to = Math.round(bounded);
        const preview = moveStarter(order, held.from, held.to);
        Array.from(button.parentElement!.children).forEach((node, index) => {
            if (node !== button) (node as HTMLElement).style.translate = `${(preview.indexOf(order[index]) - index) * held.step}px`;
        });
    }

    function release(e: PointerEvent<HTMLElement>, cancelled = false) {
        const held = drag.current;
        if (!held || held.id !== e.pointerId) return;
        drag.current = null;
        if (!held.moved) return;
        suppressClick.current = true;
        const button = e.currentTarget;
        const remaining = parseFloat(button.style.translate) - (cancelled ? 0 : (held.to - held.from) * held.step);
        button.classList.remove('is-held');
        for (const node of Array.from(button.parentElement!.children)) {
            const item = node as HTMLElement;
            // The DOM takes over the preview order at release, including tab order.
            if (!cancelled) item.style.transition = 'none';
            item.style.translate = '';
        }
        if (!cancelled) setOrder(moveStarter(order, held.from, held.to));
        const row = button.parentElement!;
        requestAnimationFrame(() => {
            for (const node of Array.from(row.children)) (node as HTMLElement).style.transition = '';
        });
        if (!cancelled && !prefersReducedMotion() && button.animate) {
            button.animate([{ translate: `${remaining}px -8px` }, { translate: '0 0' }],
                { duration: durationMs('--duration'), easing: getComputedStyle(button).getPropertyValue('--ease-spring').trim() });
        }
    }

    function cardEvents(index: number) {
        return {
            onPointerDown: (e: PointerEvent<HTMLElement>) => start(e, index),
            onPointerMove: move,
            onPointerUp: (e: PointerEvent<HTMLElement>) => release(e),
            onLostPointerCapture: (e: PointerEvent<HTMLElement>) => release(e, true),
            onPointerCancel: (e: PointerEvent<HTMLElement>) => release(e, true),
            onKeyDown: (e: KeyboardEvent<HTMLElement>) => {
                if (!e.altKey || !['ArrowLeft', 'ArrowRight'].includes(e.key)) return;
                e.preventDefault();
                const rtl = getComputedStyle(e.currentTarget).direction === 'rtl';
                const to = index + ((e.key === 'ArrowRight') !== rtl ? 1 : -1);
                if (to >= 0 && to < order.length) setOrder(moveStarter(order, index, to));
            },
            onClickCapture: (e: MouseEvent<HTMLElement>) => {
                if (suppressClick.current && e.detail) e.stopPropagation();
                suppressClick.current = false;
            },
        };
    }
    return { order, cardEvents, reset: () => setSlots([0, 1, 2]) };
}
