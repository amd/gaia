// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { RunActivity } from '../types';
import type { ActiveRunActivity } from '../types/api.gen';

/** Slack for rounding between the server's clock and this one. */
const CLOCK_SLACK_MS = 100;

/** How long a message may take to become a running turn; a send further back began an earlier turn. */
const SEND_LAG_MS = 10_000;

/** When a chat's turn began: when this window sent it, as the chat's own clock counts, else as polled. */
export function runStart(sentAt: number | undefined, polledStart: number | undefined): number | undefined {
    if (polledStart === undefined || sentAt === undefined) return polledStart;
    return sentAt > polledStart - SEND_LAG_MS ? sentAt : polledStart;
}

/**
 * What each running chat is doing, after a poll sent at `askedAt` and answered at
 * `answeredAt`: the server read its clock somewhere between. An entry that
 * says nothing new keeps its identity, and so does the whole map, so only the row
 * of a chat that moved on redraws.
 */
export function nextActivity(
    prev: Record<string, RunActivity>,
    polled: Record<string, ActiveRunActivity | undefined>,
    askedAt: number,
    answeredAt: number = askedAt,
): Record<string, RunActivity> {
    const next: Record<string, RunActivity> = {};
    let changed = false;
    for (const [id, run] of Object.entries(polled)) {
        if (!run) continue;
        const before = prev[id];
        const earliest = askedAt - run.elapsed_ms;
        const latest = answeredAt - run.elapsed_ms;
        const agrees = before && before.startedAt >= earliest - CLOCK_SLACK_MS && before.startedAt <= latest + CLOCK_SLACK_MS;
        const entry: RunActivity = {
            startedAt: agrees ? before.startedAt : (earliest + latest) / 2,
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
