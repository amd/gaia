// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * What GAIA's commands print before a tab shows them. The window hears of a
 * command while the terminal's code may still be loading; its output is kept
 * here, in order, until the tab takes it.
 */

const kept = new Map<string, string>();

/** Keep command `id`'s output from now on. */
export function keepOutput(id: string) {
    if (!kept.has(id)) kept.set(id, '');
}

/** A `terminal:data` event: kept only for a command no tab has taken yet. */
export function onEarlyData({ id, data }: { id: string; data: string }) {
    const text = kept.get(id);
    if (text !== undefined) kept.set(id, text + data);
}

/** What was kept for command `id`. Its tab gets the rest itself. */
export function takeOutput(id: string): string {
    const text = kept.get(id) ?? '';
    kept.delete(id);
    return text;
}
