// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { motion } from '../tokens/generated';

/** How a thing arrives or leaves: faded, slid by a few points while fading, or its height grown or collapsed while fading. */
export type PresenceKind = 'fade' | 'slideUp' | 'slideDown' | 'height';

export type Bezier = readonly [number, number, number, number];

/** What an enter or exit animation does; every one fades, and `offset` and `height` add movement. */
export interface MotionSpec {
    /** The vertical distance in points the thing travels from (enter) or to (exit); 0 for none. */
    offset: number;
    /** Grows or collapses the height with the fade. */
    height: boolean;
    duration: number;
    easing: Bezier;
}

/** The distance a slide covers, in points. */
export const SLIDE_OFFSET = 8;

const EASING: Bezier = [motion.easing.standard[0], motion.easing.standard[1], motion.easing.standard[2], motion.easing.standard[3]];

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

/** The enter animation: the standard duration, and under Reduce Motion a short cross-fade with no movement. */
export function enterFor(kind: PresenceKind, reduced: boolean): MotionSpec {
    if (reduced) return { offset: 0, height: false, duration: motion.duration.Fast, easing: EASING };
    return { ...shape(kind), duration: motion.duration.standard, easing: EASING };
}

/** The exit animation: always the fast duration, since leaving should be quicker than arriving. */
export function exitFor(kind: PresenceKind, reduced: boolean): MotionSpec {
    return { ...(reduced ? shape('fade') : shape(kind)), duration: motion.duration.Fast, easing: EASING };
}

/** The motion of a list's rows moving to close or open a gap: the standard duration, and none under Reduce Motion. */
export function moveFor(reduced: boolean): MotionSpec | null {
    return reduced ? null : { offset: 0, height: false, duration: motion.duration.standard, easing: EASING };
}
