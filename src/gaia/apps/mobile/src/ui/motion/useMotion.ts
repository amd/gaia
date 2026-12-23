// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useMemo } from 'react';
import { useReducedMotion } from 'react-native-reanimated';
import { motion } from '../tokens/generated';
import { enterFor, exitFor, moveFor, type MotionSpec, type PresenceKind } from './spec';

export interface Motion {
    /** The OS Reduce Motion setting. */
    reduced: boolean;
    /** The token durations in ms: `fast` for exits and Reduce Motion, `standard` for enters, `slow` for large moves. */
    duration: { fast: number; standard: number; slow: number };
    easing: typeof motion.easing.standard;
    enter: (kind: PresenceKind) => MotionSpec;
    exit: (kind: PresenceKind) => MotionSpec;
    /** How rows move aside; null under Reduce Motion. */
    move: MotionSpec | null;
}

/** The app's motion timing, with Reduce Motion applied: under it every enter and exit is a short opacity-only fade. */
export function useMotion(): Motion {
    const reduced = useReducedMotion();
    return useMemo(
        () => ({
            reduced,
            duration: { fast: motion.duration.Fast, standard: motion.duration.standard, slow: motion.duration.Slow },
            easing: motion.easing.standard,
            enter: (kind) => enterFor(kind, reduced),
            exit: (kind) => exitFor(kind, reduced),
            move: moveFor(reduced),
        }),
        [reduced],
    );
}
