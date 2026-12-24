// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { durationMs, prefersReducedMotion } from './motion';

/** A message taller than this share of the window just appears: moving that much text reads as a jolt. */
const TALLEST = 0.4;

/** A shift this small is followed without starting the rest of the flight over. */
const SLACK_PX = 8;

/**
 * Carries a sent message from the message box (`from`) to its place in the chat.
 * A copy travels above the page while the real one is held invisible by an
 * animation of the same length, so it always comes back even if the copy doesn't
 * land. Returns a function that ends it at once.
 */
export function flyIntoChat(from: DOMRect, row: Element): () => void {
    const bubble = row.querySelector<HTMLElement>('.msg-user .msg-inner');
    if (!bubble || typeof bubble.animate !== 'function' || prefersReducedMotion()) return () => {};
    const to = bubble.getBoundingClientRect();
    if (!to.width || !from.width || to.height > window.innerHeight * TALLEST) return () => {};

    const ghost = document.createElement('div');
    ghost.className = 'msg msg-user send-flight';
    ghost.setAttribute('aria-hidden', 'true');
    ghost.inert = true;
    Object.assign(ghost.style, { left: `${to.left}px`, top: `${to.top}px`, width: `${to.width}px`, height: `${to.height}px` });
    const copy = bubble.cloneNode(true) as HTMLElement;
    [copy, ...copy.querySelectorAll('[id]')].forEach((el) => el.removeAttribute('id'));
    ghost.append(copy);
    document.body.append(ghost);

    const root = getComputedStyle(document.documentElement);
    const timing = { duration: durationMs('--duration-slow'), easing: root.getPropertyValue('--ease').trim(), fill: 'backwards' as const };
    // Longer than the flight, which ends it: the message shows even if the copy never lands.
    const held = bubble.animate([{ opacity: 0 }, { opacity: 0 }], timing.duration * 3);
    const dx = root.direction === 'rtl' ? from.right - to.right : from.left - to.left;
    copy.style.transform = `translate(${dx}px, ${from.top - to.top}px)`;

    let flight: Animation | null = null;
    let duration = timing.duration;
    let aim = to;
    let frame = 0;
    const land = () => {
        cancelAnimationFrame(frame);
        held.cancel();
        ghost.remove();
    };
    // The chat scrolls and settles just after a send, so when the message moves, aim again from where the copy is.
    // The flight itself is an animation: it stays smooth while the page renders the new turn.
    const follow = () => {
        if (!bubble.isConnected) return land();
        const now = bubble.getBoundingClientRect();
        const moved = Math.abs(now.left - aim.left) + Math.abs(now.top - aim.top) > SLACK_PX;
        const at = !flight || moved ? copy.getBoundingClientRect() : null;
        ghost.style.left = `${now.left}px`;
        ghost.style.top = `${now.top}px`;
        if (at) {
            aim = now;
            // A scroll can move the target after the animation's end but before
            // the finish event. Each new aim gets only the time still unspent.
            if (flight) {
                duration -= Number(flight.currentTime ?? 0);
                flight.onfinish = null;
                flight.cancel();
            }
            if (duration <= 0) return land();
            copy.style.transform = '';
            flight = copy.animate([{ transform: `translate(${at.left - now.left}px, ${at.top - now.top}px)` }, { transform: 'none' }], { ...timing, duration });
            flight.onfinish = land;
        }
        frame = requestAnimationFrame(follow);
    };
    frame = requestAnimationFrame(follow);
    return () => {
        flight?.cancel();
        land();
    };
}
