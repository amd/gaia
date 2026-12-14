// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** How a thing arrives or leaves: faded, slid by a few pixels while fading, or its height grown or collapsed while fading. Same names as the phone's. */
export type PresenceKind = 'fade' | 'slideUp' | 'slideDown' | 'height';

/** The token durations in ms (--duration-fast, --duration, --duration-slow in styles/index.css; motion.test.ts pins them). */
export const DURATION = { fast: 120, standard: 200, slow: 320 } as const;

/** How long a removal stays undoable, in ms (--undo-hold in styles/index.css; motion.test.ts pins it). */
export const UNDO_HOLD = 5000;

/** The distance a slide covers, in pixels (--presence-offset in motion.css). */
export const SLIDE_OFFSET = 8;

/** Time added to the exit duration before an exit is forced to end when no animationend arrives. */
export const EXIT_MARGIN = 80;

export interface MotionSpec {
    /** The vertical distance in px the thing travels from (enter) or to (exit); 0 for none. */
    offset: number;
    /** Grows or collapses the height with the fade. */
    height: boolean;
    duration: number;
}

function shape(kind: PresenceKind): { offset: number; height: boolean } {
    switch (kind) {
        case 'slideUp':
            return { offset: SLIDE_OFFSET, height: false };
        case 'slideDown':
            return { offset: -SLIDE_OFFSET, height: false };
        case 'height':
            return { offset: 0, height: true };
        default:
            return { offset: 0, height: false };
    }
}

/** The enter animation: the standard duration, and under reduced motion a short opacity-only fade. */
export function enterFor(kind: PresenceKind, reduced: boolean): MotionSpec {
    if (reduced) return { offset: 0, height: false, duration: DURATION.fast };
    return { ...shape(kind), duration: DURATION.standard };
}

/** The exit animation: always the fast duration, since leaving should be quicker than arriving. */
export function exitFor(kind: PresenceKind, reduced: boolean): MotionSpec {
    return { ...(reduced ? shape('fade') : shape(kind)), duration: DURATION.fast };
}
