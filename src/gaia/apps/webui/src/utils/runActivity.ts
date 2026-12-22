// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { RunActivity } from '../types';
import type { ActiveRunActivity } from '../types/api.gen';

/** How far two polls may disagree about when a turn started and still mean the same start. */
const SAME_START_MS = 1_500;

/**
 * What each running chat is doing, after a poll sent at `askedAt`. An entry that
 * says nothing new keeps its identity, and so does the whole map, so only the row
 * of a chat that moved on redraws.
 */
export function nextActivity(
    prev: Record<string, RunActivity>,
    polled: Record<string, ActiveRunActivity | undefined>,
    askedAt: number,
): Record<string, RunActivity> {
    const next: Record<string, RunActivity> = {};
    let changed = false;
    for (const [id, run] of Object.entries(polled)) {
        if (!run) continue;
        const before = prev[id];
        const started = askedAt - run.elapsed_ms;
        const entry: RunActivity = {
            startedAt: before && Math.abs(before.startedAt - started) < SAME_START_MS ? before.startedAt : started,
            ...(run.step ? { step: run.step } : {}),
            ...(run.ask ? { ask: run.ask } : {}),
        };
        if (before && JSON.stringify(before) === JSON.stringify(entry)) {
            next[id] = before;
        } else {
            next[id] = entry;
            changed = true;
        }
    }
    return changed || Object.keys(prev).length !== Object.keys(next).length ? next : prev;
}
