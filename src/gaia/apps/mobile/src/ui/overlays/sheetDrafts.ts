// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useState } from 'react';

// Memory only: drafts are private and must never reach disk, so no persistence of any kind goes here.
const drafts = new Map<string, unknown>();

export const sheetDrafts = {
    get: <T,>(key: string): T | undefined => drafts.get(key) as T | undefined,
    set: (key: string, value: unknown) => void drafts.set(key, value),
    delete: (key: string) => void drafts.delete(key),
    has: (key: string) => drafts.has(key),
    reset: () => drafts.clear(),
};

/**
 * State for one field of a sheet's form that outlives the sheet closing (a blur-close unmounts its body).
 * Call `clear` on save, send and the user's own cancel, never on a blur-close. Never use it for a secret.
 */
export function useSheetDraft<T>(key: string, initial: T): [T, (next: T | ((prev: T) => T)) => void, () => void] {
    const [value, setValue] = useState<T>(() => (drafts.has(key) ? (drafts.get(key) as T) : initial));
    const set = useCallback(
        (next: T | ((prev: T) => T)) =>
            setValue((prev) => {
                const resolved = typeof next === 'function' ? (next as (p: T) => T)(prev) : next;
                drafts.set(key, resolved);
                return resolved;
            }),
        [key],
    );
    const clear = useCallback(() => {
        drafts.delete(key);
        setValue(initial);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [key]);
    return [value, set, clear];
}
