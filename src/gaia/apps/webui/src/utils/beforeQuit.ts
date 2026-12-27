// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Resolves to what went wrong, in words for the user, or null. */
type Finish = () => Promise<string | null>;

const waiting = new Set<Finish>();

/** The desktop app runs *finish*, and waits for it, before it stops the backend (services/quit-settle.cjs). */
export function finishBeforeQuit(finish: Finish): () => void {
    waiting.add(finish);
    return () => { waiting.delete(finish); };
}

declare global {
    interface Window {
        gaiaFinishBeforeQuit?: () => Promise<string[]>;
    }
}

window.gaiaFinishBeforeQuit = async () => {
    const results = await Promise.all([...waiting].map((finish) => finish()));
    return results.filter((words) => words !== null);
};
