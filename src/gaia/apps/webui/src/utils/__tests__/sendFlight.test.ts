// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flyIntoChat } from '../sendFlight';

const FROM = { left: 100, right: 700, top: 800, width: 600 } as DOMRect;
let reduced = false;
let flights: Array<{ el: Element; frames: Keyframe[]; timing: KeyframeAnimationOptions; animation: { currentTime?: number; onfinish?: () => void; oncancel?: () => void; cancel: () => void } }>;

function row(height = 40): HTMLElement {
    document.body.innerHTML = '<div id="row"><div class="msg msg-user"><div class="msg-inner" id="b">Hello</div></div></div>';
    const bubble = document.getElementById('b')!;
    bubble.getBoundingClientRect = () => ({ left: 500, right: 700, top: 300, width: 200, height }) as DOMRect;
    return document.getElementById('row')!;
}
const ghost = () => document.querySelector('.send-flight');
const copy = () => ghost()!.firstElementChild as HTMLElement;
const moveTo = (top: number) => {
    document.getElementById('b')!.getBoundingClientRect = () => ({ left: 500, right: 700, top, width: 200, height: 40 }) as DOMRect;
};
const showCopyAt = (left: number, top: number) => { copy().getBoundingClientRect = () => ({ left, top }) as DOMRect; };
let frames: FrameRequestCallback[] = [];
const nextFrame = () => frames.shift()!(0);

beforeEach(() => {
    reduced = false;
    flights = [];
    frames = [];
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => frames.push(cb));
    const root = document.documentElement.style;
    root.setProperty('--duration-slow', '320ms');
    root.setProperty('--ease', 'ease');
    vi.stubGlobal('matchMedia', () => ({ matches: reduced }));
    Element.prototype.animate = function animate(this: Element, frames: Keyframe[], timing: KeyframeAnimationOptions) {
        const animation: (typeof flights)[number]['animation'] = { cancel: () => animation.oncancel?.() };
        flights.push({ el: this, frames, timing, animation });
        return animation;
    } as never;
});
afterEach(() => {
    vi.unstubAllGlobals();
    delete (Element.prototype as Partial<Element>).animate;
    document.body.innerHTML = '';
    document.documentElement.removeAttribute('style');
});

describe('a sent message', () => {
    it('travels as a copy from the box to its place, then leaves only the real one', () => {
        flyIntoChat(FROM, row());
        expect(ghost()).toHaveTextContent('Hello');
        expect(ghost()).toHaveAttribute('aria-hidden', 'true');
        expect(document.querySelectorAll('#b')).toHaveLength(1);
        expect(copy().style.transform).toBe('translate(-400px, 500px)');
        showCopyAt(100, 800);
        nextFrame();
        const flight = flights.find((f) => f.el === copy())!;
        expect(flight.frames[0].transform).toBe('translate(-400px, 500px)');
        flight.animation.onfinish?.();
        expect(ghost()).toBeNull();
    });

    it('aims again from where the copy is when the chat scrolls, for the time that is left', () => {
        flyIntoChat(FROM, row());
        showCopyAt(100, 800);
        nextFrame();
        moveTo(450);
        showCopyAt(140, 760);
        flights.find((f) => f.el === copy())!.animation.currentTime = 20;
        nextFrame();
        const aims = flights.filter((f) => f.el === copy());
        expect(aims).toHaveLength(2);
        expect(aims[1].frames[0].transform).toBe('translate(-360px, 310px)');
        expect(aims[1].timing.duration).toBe(300);
        expect((ghost() as HTMLElement).style.top).toBe('450px');
        moveTo(446);
        nextFrame();
        expect((ghost() as HTMLElement).style.top).toBe('446px');
        expect(flights.filter((f) => f.el === copy())).toHaveLength(2);
    });

    it.each([320, 320.01, 1000])('lands when the chat shifts at %d ms before finish dispatch', (elapsed) => {
        flyIntoChat(FROM, row());
        showCopyAt(100, 800);
        nextFrame();
        const flight = flights.find((f) => f.el === copy())!;
        const release = vi.spyOn(flights[0].animation, 'cancel');
        flight.animation.currentTime = elapsed;
        moveTo(480);
        nextFrame();
        expect(flights).toHaveLength(2);
        expect(ghost()).toBeNull();
        expect(release).toHaveBeenCalledOnce();
        expect(frames).toHaveLength(0);
    });

    it('spends the original time budget across repeated changes in aim', () => {
        flyIntoChat(FROM, row());
        showCopyAt(100, 800);
        nextFrame();
        flights[1].animation.currentTime = 200;
        moveTo(480);
        nextFrame();
        flights[2].animation.currentTime = 90;
        moveTo(420);
        nextFrame();
        expect(flights[3].timing.duration).toBe(30);
        flights[3].animation.currentTime = 40;
        moveTo(440);
        nextFrame();
        expect(ghost()).toBeNull();
        expect(flights).toHaveLength(4);
    });

    it('leaves when the message does', () => {
        const chat = row();
        flyIntoChat(FROM, chat);
        chat.remove();
        nextFrame();
        expect(ghost()).toBeNull();
    });

    it('can be ended part way, for the next message', () => {
        const end = flyIntoChat(FROM, row());
        end();
        expect(ghost()).toBeNull();
    });

    it('just appears when it is very tall, or motion is reduced', () => {
        flyIntoChat(FROM, row(window.innerHeight));
        expect(ghost()).toBeNull();
        reduced = true;
        flyIntoChat(FROM, row());
        expect(ghost()).toBeNull();
        expect(flights).toEqual([]);
    });
});
