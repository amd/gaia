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
    label: 'Needs you' | 'Pinned' | 'Group' | RecencyGroup['label'];
    /** The user's name for a `Group` section. */
    name?: string;
    /** In display order: a nested child follows its parent. */
    sessions: Session[];
    /** Ids of the rows shown indented under the parent before them. */
    nested: ReadonlySet<string>;
    /** Each parent's nested children, oldest first. */
    children: ReadonlyMap<string, Session[]>;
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

/** The group a chat is filed under; a child goes wherever its parent is. */
export function chatGroup(s: Session): string | null {
    return isChildSession(s) ? null : s.group?.trim() || null;
}

/** Every group name in use, in display order. */
export function groupNames(sessions: Session[]): string[] {
    const names = new Set<string>();
    for (const s of sessions) {
        const g = chatGroup(s);
        if (g) names.add(g);
    }
    return [...names].sort((a, b) => a.localeCompare(b));
}

/**
 * Needs you first, then pinned, then the user's groups by name, then by
 * recency. Eval and scheduled runs are left out unless `showAutomated`; a chat
 * appears in one group only. With `nest`, a child follows its parent in the
 * parent's group, oldest first, unless it waits on the user or its parent isn't
 * listed. Without `nest` (search results) the user's groups are not used.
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
    const others = top.filter((s) => !needsYou.includes(s) && !pinned.includes(s));
    const filed = new Map<string, Session[]>();
    if (nest) {
        for (const name of groupNames(others)) filed.set(name, []);
        for (const s of others) {
            const name = chatGroup(s);
            if (name) filed.get(name)!.push(s);
        }
    }
    const rest = others.filter((s) => !nest || !chatGroup(s));
    const groups: { label: ListGroup['label']; name?: string; sessions: Session[] }[] = [];
    if (needsYou.length) groups.push({ label: 'Needs you', sessions: needsYou });
    if (pinned.length) groups.push({ label: 'Pinned', sessions: pinned });
    for (const [name, list] of filed) groups.push({ label: 'Group', name, sessions: list.sort(byRecency) });
    groups.push(...groupSessionsByRecency(rest, now));
    return groups.map((g) => ({
        ...g,
        sessions: g.sessions.flatMap((s) => [s, ...(children.get(s.id) ?? [])]),
        nested,
        children,
    }));
}

/** Children of one parent shown before "Show more". */
export const SHOWN_CHILDREN = 5;

/**
 * The children listed while the rest are folded, in their own order: the open
 * chat, then ones working, waiting or unread, then the most recently started.
 */
export function childrenToShow(
    kids: Session[], live: LiveRuns, openId: string | null, limit = SHOWN_CHILDREN,
): Session[] {
    if (kids.length <= limit) return kids;
    const busy = (s: Session) => {
        const status = sessionRowStatus(s, live);
        return status === 'running' || status === 'queued' || status === 'waiting' || !!s.unread;
    };
    const rank = (s: Session) => (s.id === openId ? 0 : busy(s) ? 1 : 2);
    const picked = new Set(
        [...kids]
            .sort((a, b) => rank(a) - rank(b) || createdAtMs(b) - createdAtMs(a) || b.id.localeCompare(a.id))
            .slice(0, limit)
            .map((s) => s.id),
    );
    return kids.filter((s) => picked.has(s.id));
}

/** How many eval and scheduled runs the default list hides. */
export function hiddenAutomatedCount(sessions: Session[]): number {
    return sessions.filter(isAutomated).length;
}
