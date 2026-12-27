// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { memo, useEffect, useRef } from 'react';
import { prefersReducedMotion } from '../utils/motion';
import { EYES_ANIMATIONS, EYES_CELL, EYES_CHANGES, EYES_COLUMNS, EYES_SHEET_HEIGHT, EYES_SHEET_WIDTH, EYES_VARIANTS } from './gaiaEyesSheet';
import './GaiaEyes.css';

/** What a pair of small eyes acts out. `sleepy` waits in line and never moves; `happy` plays once. */
export type StatusEyesAct = 'think' | 'read' | 'tool' | 'sleepy' | 'happy';

const SIZE = `${EYES_SHEET_WIDTH}px ${EYES_SHEET_HEIGHT}px`;

/** Eyes shut, with the little "z"s: how `sleepy` ends. */
const ASLEEP = EYES_ANIMATIONS.sleepy.start + EYES_ANIMATIONS.sleepy.frames - 1;

/**
 * GAIA's eyes, small, for a list: one pair for each chat or job at work. They are
 * not on GaiaEyes' stage, so any number show at once and none hides the eyes in the
 * chat. Each wakes only when its picture changes, and holds still while it is
 * scrolled out of view, the window is hidden, or motion is reduced.
 * Decoration: the word beside them says the status.
 */
export const StatusEyes = memo(function StatusEyes({ act, onDone }: { act: StatusEyesAct; onDone?: () => void }) {
    const ref = useRef<HTMLSpanElement>(null);
    const done = useRef(onDone);
    done.current = onDone;

    useEffect(() => {
        const el = ref.current;
        if (!el) return;
        const show = (cell: number) => {
            const position = `${-(cell % EYES_COLUMNS) * EYES_CELL}px ${-Math.floor(cell / EYES_COLUMNS) * EYES_CELL}px`;
            el.style.setProperty('-webkit-mask-position', position);
            el.style.setProperty('mask-position', position);
        };
        if (act === 'sleepy') {
            show(ASLEEP);
            return;
        }
        const names = EYES_VARIANTS[act];
        const first = EYES_ANIMATIONS[names[0]];
        if (prefersReducedMotion()) {
            show(first.start + first.pose);
            if (!first.loop) done.current?.();
            return;
        }

        let turn = Math.floor(Math.random() * names.length);
        let step = 0;
        let finished = false;
        let inView = true;
        let timer: number | undefined;
        const tick = () => {
            const name = names[turn];
            const { start, frames, fps, loop } = EYES_ANIMATIONS[name];
            const changes: readonly number[] = EYES_CHANGES[name];
            show(start + changes[step]);
            const until = changes[step + 1] ?? frames;
            timer = window.setTimeout(() => {
                step += 1;
                if (step < changes.length) {
                    tick();
                } else if (loop) {
                    // Each time round, the next variation.
                    turn = (turn + 1) % names.length;
                    step = 0;
                    tick();
                } else {
                    timer = undefined;
                    finished = true;
                    delete el.dataset.playing;
                    done.current?.();
                }
            }, ((until - changes[step]) * 1000) / fps);
        };

        const update = () => {
            const play = !finished && inView && document.visibilityState !== 'hidden';
            if (play && timer === undefined) {
                el.dataset.playing = '';
                tick();
            } else if (!play && timer !== undefined) {
                window.clearTimeout(timer);
                timer = undefined;
                delete el.dataset.playing;
            }
        };
        const observer = typeof IntersectionObserver === 'undefined' ? null : new IntersectionObserver((entries) => {
            inView = entries[entries.length - 1].isIntersecting;
            update();
        });
        observer?.observe(el);
        document.addEventListener('visibilitychange', update);
        show(first.start + first.pose);
        update();
        return () => {
            observer?.disconnect();
            document.removeEventListener('visibilitychange', update);
            window.clearTimeout(timer);
            delete el.dataset.playing;
        };
    }, [act]);

    return (
        <span
            ref={ref}
            className={`status-eyes is-${act}`}
            data-eyes={act}
            aria-hidden="true"
            style={{ WebkitMaskSize: SIZE, maskSize: SIZE }}
        />
    );
});
