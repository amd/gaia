// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useLayoutEffect, useRef, useState, type KeyboardEvent, type MouseEvent, type PointerEvent } from 'react';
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
    cards: HTMLElement[];
}

/** Keep the chosen order of surviving cards. A new result takes its
 * ranked slot and Undo puts a returning card back where it was placed. */
export function cardPositions(ids: string[], manual: string[]) {
    const kept = manual.map(id => ids.indexOf(id)).filter(i => i >= 0);
    let next = 0;
    return ids.map((_, i) => kept.includes(i) ? kept[next++] : i);
}

export function useCardOrder(ids: string[]) {
    // Only keep the last arrangement of up to three cards for this visit.
    const [manual, remember] = useState<string[]>([]);
    const order = cardPositions(ids, manual);
    const setOrder = (shown: number[]) => remember(shown.map(i => ids[i]));
    const drag = useRef<Drag | null>(null);
    const suppressClick = useRef(false);

    // Live results may replace, remove or reorder a card before pointerup.
    // Invalidate the preview before paint, even when the captured node went
    // away and will never receive lostpointercapture.
    useLayoutEffect(() => {
        const held = drag.current;
        if (!held) return;
        const row = held.cards[0].parentElement;
        if (!row?.isConnected || row.children.length !== held.cards.length ||
            held.cards.some((card, i) => row.children[i] !== card)) finish(held, false);
    });

    function start(e: PointerEvent<HTMLElement>, from: number) {
        if (e.button !== 0 || !e.isPrimary || drag.current) return;
        suppressClick.current = false;
        const button = e.currentTarget;
        const row = button.parentElement!;
        if (row.children.length < 2) return;
        const cards = Array.from(row.children) as HTMLElement[];
        const step = cards[1].offsetLeft - cards[0].offsetLeft;
        if (!step || row.clientWidth < 480) return;
        const target = (e.target as HTMLElement).closest('button') ?? button;
        if (target.hasAttribute('data-no-drag')) return;
        target.setPointerCapture(e.pointerId);
        button.style.setProperty('--grip', String((e.clientX - button.getBoundingClientRect().left) / button.offsetWidth - .5));
        drag.current = { id: e.pointerId, start: e.clientX, step, from, to: from, moved: false, cards };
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
        held.cards.forEach((node, index) => {
            if (node !== button) node.style.translate = `${(preview.indexOf(order[index]) - index) * held.step}px`;
        });
    }

    function finish(held: Drag, commit: boolean) {
        drag.current = null;
        suppressClick.current = !commit || held.moved;
        const button = held.cards[held.from];
        button.style.removeProperty('--grip');
        if (!held.moved) return;
        const remaining = parseFloat(button.style.translate) - (held.to - held.from) * held.step;
        button.classList.remove('is-held');
        // Clear every temporary target together. Animating them back on
        // cancellation can put a second card under the next pointerdown.
        for (const item of held.cards) {
            item.style.transition = 'none';
            item.style.translate = '';
        }
        requestAnimationFrame(() => {
            for (const item of held.cards) item.style.transition = '';
        });
        if (!commit) return;
        setOrder(moveStarter(order, held.from, held.to));
        if (!prefersReducedMotion() && button.animate) {
            button.animate([{ translate: `${remaining}px -8px` }, { translate: '0 0' }],
                { duration: durationMs('--duration'), easing: getComputedStyle(button).getPropertyValue('--ease-spring').trim() });
        }
    }

    function release(e: PointerEvent<HTMLElement>, cancelled = false) {
        const held = drag.current;
        if (!held || held.id !== e.pointerId) return;
        const sameLayout = held.cards[1].offsetLeft - held.cards[0].offsetLeft === held.step;
        finish(held, !cancelled && sameLayout && held.cards[held.from] === e.currentTarget);
    }

    function cardEvents(index: number) {
        return {
            onPointerDown: (e: PointerEvent<HTMLElement>) => start(e, index),
            onPointerMove: move,
            onPointerUp: (e: PointerEvent<HTMLElement>) => release(e),
            onLostPointerCapture: (e: PointerEvent<HTMLElement>) => release(e, true),
            onPointerCancel: (e: PointerEvent<HTMLElement>) => release(e, true),
            onKeyDown: (e: KeyboardEvent<HTMLElement>) => {
                if (e.key === 'Escape' && drag.current) {
                    e.preventDefault();
                    e.stopPropagation();
                    return finish(drag.current, false);
                }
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
    return { order, cardEvents, reset: () => remember([]) };
}
