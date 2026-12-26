// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';

interface SaveFailedState {
    /** One retry per setting whose save failed; the banner shows while any is left. */
    retries: Record<string, () => Promise<void>>;
    fail(name: string, retry: () => Promise<void>): void;
    clear(name: string): void;
}

export const useSaveFailedStore = create<SaveFailedState>((set) => ({
    retries: {},
    fail: (name, retry) => set((s) => ({ retries: { ...s.retries, [name]: retry } })),
    clear: (name) =>
        set((s) => {
            if (!(name in s.retries)) return s;
            const { [name]: _gone, ...rest } = s.retries;
            return { retries: rest };
        }),
}));

/** Runs the save of a setting that already applies in memory; a failure is logged and shown with a Try again. */
export function saveSetting(name: string, write: () => Promise<unknown> | void): void {
    const attempt = async (): Promise<void> => {
        try {
            await write();
            useSaveFailedStore.getState().clear(name);
        } catch (err) {
            console.error(`Could not save the ${name}: ${err instanceof Error ? err.message : String(err)}`);
            useSaveFailedStore.getState().fail(name, attempt);
        }
    };
    void attempt();
}

/** Retries every failed save; each one that works leaves the list. */
export async function retryFailedSaves(): Promise<void> {
    await Promise.all(Object.values(useSaveFailedStore.getState().retries).map((retry) => retry()));
}
