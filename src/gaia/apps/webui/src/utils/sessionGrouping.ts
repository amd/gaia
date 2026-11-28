// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Group sidebar chats: what needs you, what is pinned, then how recently they were used. */

import type { Session } from '../types';

export interface RecencyGroup {
    label: 'Today' | 'Yesterday' | 'Previous 7 days' | 'Previous 30 days' | 'Older';
    sessions: Session[];
}

function updatedAtMs(s: Session): number {
    const t = new Date(s.updated_at).getTime();
    return Number.isNaN(t) ? 0 : t;
}

/** Newest first, bucketed by calendar day relative to `now`. Empty buckets are dropped. */
export function groupSessionsByRecency(sessions: Session[], now: Date = new Date()): RecencyGroup[] {
    const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const day = 24 * 60 * 60 * 1000;
    const buckets: RecencyGroup[] = [
        { label: 'Today', sessions: [] },
        { label: 'Yesterday', sessions: [] },
        { label: 'Previous 7 days', sessions: [] },
        { label: 'Previous 30 days', sessions: [] },
        { label: 'Older', sessions: [] },
    ];
    const sorted = [...sessions].sort((a, b) => updatedAtMs(b) - updatedAtMs(a));
    for (const s of sorted) {
        const t = updatedAtMs(s);
        const i = t >= startOfToday ? 0
            : t >= startOfToday - day ? 1
            : t >= startOfToday - 7 * day ? 2
            : t >= startOfToday - 30 * day ? 3
            : 4;
        buckets[i].sessions.push(s);
    }
    return buckets.filter((b) => b.sessions.length > 0);
}

// ── The chat list as a queue (#5221) ─────────────────────────────────────

/** A row's status dot. `queued` waits for the GPU; `waiting` waits on you. */
export type RowStatus = 'running' | 'queued' | 'waiting' | 'done' | 'failed';

export interface LiveRuns {
    running: readonly string[];
    queued: readonly string[];
    /** Chats paused on a permission prompt or a question. */
    awaiting: Readonly<Record<string, unknown>>;
    /** Chats with an unanswered prompt in the notification store (the open chat's arrive first here). */
    prompting: readonly string[];
}

export function sessionRowStatus(s: Session, live: LiveRuns): RowStatus | null {
    if (live.awaiting[s.id] || live.prompting.includes(s.id)) return 'waiting';
    if (live.queued.includes(s.id)) return 'queued';
    if (live.running.includes(s.id)) return 'running';
    if (s.last_run_status === 'failed') return 'failed';
    if (s.last_run_status === 'done' || s.last_run_status === 'stopped') return 'done';
    return null;
}

export function isAutomated(s: Session): boolean {
    return s.kind === 'eval' || s.kind === 'scheduled';
}

export interface ListGroup {
    label: 'Needs you' | 'Pinned' | RecencyGroup['label'];
    /** In display order: a nested child follows its parent. */
    sessions: Session[];
    /** Ids of the rows shown indented under the parent before them. */
    nested: ReadonlySet<string>;
}

/** Chats another chat started; they can't be pinned. */
export function isChildSession(s: Session): boolean {
    return !!s.parent_session_id;
}

/** The parent `s` sits under, when it is in `byId` and not itself nested (depth is one). */
export function listedParent(s: Session, byId: ReadonlyMap<string, Session>): Session | undefined {
    if (!s.parent_session_id || s.parent_session_id === s.id) return undefined;
    const parent = byId.get(s.parent_session_id);
    if (!parent || (parent.parent_session_id && byId.has(parent.parent_session_id))) return undefined;
    return parent;
}

function createdAtMs(s: Session): number {
    const t = new Date(s.created_at).getTime();
    return Number.isNaN(t) ? 0 : t;
}

/**
 * Needs you first, then pinned, then by recency. Eval and scheduled runs are
 * left out unless `showAutomated`; a chat appears in one group only. With
 * `nest`, a child follows its parent in the parent's group, oldest first,
 * unless it waits on the user or its parent isn't listed.
 */
export function groupSessionsForList(
    sessions: Session[],
    live: LiveRuns,
    { showAutomated = false, nest = true, now = new Date() }: { showAutomated?: boolean; nest?: boolean; now?: Date } = {},
): ListGroup[] {
    const visible = showAutomated ? sessions : sessions.filter((s) => !isAutomated(s));
    const byRecency = (a: Session, b: Session) => updatedAtMs(b) - updatedAtMs(a);
    const waiting = (s: Session) => sessionRowStatus(s, live) === 'waiting';
    const byId = new Map(visible.map((s) => [s.id, s]));
    const children = new Map<string, Session[]>();
    const nested = new Set<string>();
    if (nest) {
        for (const s of visible) {
            const parent = waiting(s) ? undefined : listedParent(s, byId);
            if (!parent) continue;
            nested.add(s.id);
            children.set(parent.id, [...(children.get(parent.id) ?? []), s]);
        }
        for (const list of children.values()) {
            list.sort((a, b) => createdAtMs(a) - createdAtMs(b) || a.id.localeCompare(b.id));
        }
    }
    const top = visible.filter((s) => !nested.has(s.id));
    const needsYou = top.filter(waiting).sort(byRecency);
    const pinned = top.filter((s) => s.pinned && !isChildSession(s) && !needsYou.includes(s)).sort(byRecency);
    const rest = top.filter((s) => !needsYou.includes(s) && !pinned.includes(s));
    const groups: { label: ListGroup['label']; sessions: Session[] }[] = [];
    if (needsYou.length) groups.push({ label: 'Needs you', sessions: needsYou });
    if (pinned.length) groups.push({ label: 'Pinned', sessions: pinned });
    groups.push(...groupSessionsByRecency(rest, now));
    return groups.map((g) => ({
        label: g.label,
        sessions: g.sessions.flatMap((s) => [s, ...(children.get(s.id) ?? [])]),
        nested,
    }));
}

/** How many eval and scheduled runs the default list hides. */
export function hiddenAutomatedCount(sessions: Session[]): number {
    return sessions.filter(isAutomated).length;
}
