// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createRef } from 'react';
import { render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { NpuBackdrop, REST_AFTER_MS } from '../NpuBackdrop';
import type { TileActivity } from '../npuTiles';

function mockReducedMotion(reduce: boolean): void {
    Object.defineProperty(window, 'matchMedia', {
        configurable: true,
        value: (query: string) => ({
            matches: reduce && query === '(prefers-reduced-motion: reduce)',
            media: query,
            addEventListener: vi.fn(),
            removeEventListener: vi.fn(),
        }),
    });
}

function setHidden(hidden: boolean): void {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
    document.dispatchEvent(new Event('visibilitychange'));
}

const contentRef = createRef<HTMLDivElement>();
const composerRef = createRef<HTMLDivElement>();

function view(activity: TileActivity = 'idle', pulse = 0) {
    return (
        <main>
            <NpuBackdrop activity={activity} pulse={pulse} docked={false} contentRef={contentRef} composerRef={composerRef} />
            <div ref={contentRef}><div ref={composerRef}><textarea /></div></div>
        </main>
    );
}

let raf: ReturnType<typeof vi.spyOn>;
let cancel: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
    raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(() => 1);
    cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => undefined);
});

afterEach(() => {
    vi.restoreAllMocks();
    setHidden(false);
    Reflect.deleteProperty(window, 'matchMedia');
});

describe('NpuBackdrop', () => {
    it('sits behind the content as a decorative canvas screen readers skip', () => {
        mockReducedMotion(false);
        const { container } = render(view());
        const canvas = container.querySelector('canvas.npu-backdrop');
        expect(canvas).toHaveAttribute('aria-hidden', 'true');
        expect(canvas?.parentElement?.tagName).toBe('MAIN');
    });

    it('animates when motion is allowed and stops on unmount', () => {
        mockReducedMotion(false);
        const { unmount } = render(view());
        expect(raf).toHaveBeenCalled();
        unmount();
        expect(cancel).toHaveBeenCalled();
    });

    it('holds a still frame under reduced motion', () => {
        mockReducedMotion(true);
        render(view());
        expect(raf).not.toHaveBeenCalled();
    });

    it('pauses while the window is hidden and resumes when it comes back', () => {
        mockReducedMotion(false);
        render(view());
        raf.mockClear();
        setHidden(true);
        expect(cancel).toHaveBeenCalled();
        setHidden(false);
        expect(raf).toHaveBeenCalled();
    });

    it('keeps rendering through every state the new chat passes through', () => {
        mockReducedMotion(false);
        const { rerender } = render(view('idle'));
        for (const [activity, pulse] of [['loading', 1], ['download', 2], ['sending', 3], ['idle', 4]] as const) {
            rerender(view(activity, pulse));
        }
        expect(document.querySelector('canvas.npu-backdrop')).toBeInTheDocument();
    });

    describe('left untouched', () => {
        let now: number;
        let frame: FrameRequestCallback | null;

        /** Run the frames the backdrop asks for; returns how many it drew before it stopped asking. */
        function play(ms: number): number {
            let frames = 0;
            for (const end = now + ms; now < end; now += 1000 / 30) {
                const due = frame;
                if (!due) continue;
                frame = null;
                due(now);
                frames++;
            }
            return frames;
        }

        beforeEach(() => {
            mockReducedMotion(false);
            now = 1000;
            frame = null;
            vi.spyOn(performance, 'now').mockImplementation(() => now);
            raf.mockImplementation((cb: FrameRequestCallback) => { frame = cb; return 1; });
            cancel.mockImplementation(() => { frame = null; });
            const box = { left: 0, top: 0, right: 600, bottom: 300, x: 0, y: 0, width: 600, height: 300, toJSON: () => ({}) };
            vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(box);
        });

        it('stops asking for frames after a minute', () => {
            render(view());
            expect(play(REST_AFTER_MS - 1000)).toBeGreaterThan(1000);
            play(30_000);
            expect(frame).toBeNull();
            expect(play(60_000)).toBe(0);
        });

        it.each([
            ['the pointer moves', () => document.querySelector('main')!.dispatchEvent(new Event('pointermove'))],
            ['the window gets focus', () => window.dispatchEvent(new Event('focus'))],
            ['the window is shown again', () => setHidden(false)],
        ])('moves again when %s', (_, touch) => {
            render(view());
            play(REST_AFTER_MS + 30_000);
            expect(frame).toBeNull();
            touch();
            expect(play(10_000)).toBeGreaterThan(200);
        });

        it('moves again when the user types or a model starts loading', () => {
            const { rerender } = render(view());
            play(REST_AFTER_MS + 30_000);
            rerender(view('idle', 1));
            expect(play(10_000)).toBeGreaterThan(200);
            play(REST_AFTER_MS + 30_000);
            expect(frame).toBeNull();
            rerender(view('loading', 1));
            // A load shows it is under way for as long as it takes.
            expect(play(REST_AFTER_MS * 3)).toBeGreaterThan(5000);
        });
    });
});
