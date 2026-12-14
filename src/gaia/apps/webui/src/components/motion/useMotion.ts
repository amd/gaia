// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useMemo, useSyncExternalStore } from 'react';
import { DURATION, enterFor, exitFor, type MotionSpec, type PresenceKind } from './spec';

const QUERY = '(prefers-reduced-motion: reduce)';

function subscribe(onChange: () => void): () => void {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return () => {};
    const list = window.matchMedia(QUERY);
    list.addEventListener?.('change', onChange);
    return () => list.removeEventListener?.('change', onChange);
}

function snapshot(): boolean {
    return typeof window !== 'undefined' && typeof window.matchMedia === 'function' && !!window.matchMedia(QUERY).matches;
}

/** The OS reduced-motion setting, live. */
export function useReducedMotion(): boolean {
    return useSyncExternalStore(subscribe, snapshot, () => false);
}

export interface Motion {
    reduced: boolean;
    duration: typeof DURATION;
    enter: (kind: PresenceKind) => MotionSpec;
    exit: (kind: PresenceKind) => MotionSpec;
}

/** The app's motion timing with reduced motion applied: under it every enter and exit is a short opacity-only fade. */
export function useMotion(): Motion {
    const reduced = useReducedMotion();
    return useMemo(
        () => ({ reduced, duration: DURATION, enter: (kind) => enterFor(kind, reduced), exit: (kind) => exitFor(kind, reduced) }),
        [reduced],
    );
}
