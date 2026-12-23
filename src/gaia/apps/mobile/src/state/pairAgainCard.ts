// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect } from 'react';
import { create } from 'zustand';

interface PairAgainCardState {
    /** A Pair-again card (unreachable or another device) is on screen and already explains the problem. */
    shown: boolean;
    set(shown: boolean): void;
}

export const usePairAgainCardStore = create<PairAgainCardState>((set) => ({ shown: false, set: (shown) => set({ shown }) }));

/** Marks a Pair-again card as on screen while `shown` and mounted, so the app-wide banner steps aside. */
export function usePairAgainCardShown(shown: boolean): void {
    useEffect(() => {
        if (!shown) return undefined;
        usePairAgainCardStore.getState().set(true);
        return () => usePairAgainCardStore.getState().set(false);
    }, [shown]);
}
