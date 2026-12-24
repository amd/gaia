// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * A chat's git state, read once and shared by the header chip, the session
 * panel's Git section and the chat list. Nothing here polls on its own: the
 * hook re-reads when a reply ends, when the window regains focus, after an
 * undo and after a git action; `useLiveGitRefresh` re-reads as GAIA's own
 * commands and edits finish mid-reply.
 */

import { useEffect } from 'react';
import { create } from 'zustand';
import * as gitApi from '../services/gitApi';
import { requestErrorText } from '../utils/requestErrors';
import { expectShape } from '../utils/responseShape';
import { useTurnEnd } from '../hooks/useTurnEnd';
import { useUndoEvents } from '../utils/undoEvents';
import { log } from '../utils/logger';
import type { AutoFixKind, GitHead, GitRepoStatus, GitStatus, PullRequestRead } from '../types/git';

interface PrEntry {
    read: PullRequestRead | null;
    error: string | null;
    loading: boolean;
    /** When GitHub was last asked, ms since epoch. */
    at: number | null;
}

/** What Auto-fix is doing for one pull request right now. */
export interface AutoFixRun {
    /** The round GAIA is working on, or null when it waits. */
    running: { kind: AutoFixKind; round: number } | null;
    error: string | null;
}

interface GitState {
    status: Record<string, GitStatus>;
    statusError: Record<string, string | null>;
    /** Keyed `${sessionId}\n${root}\n${branch}`: a pull request belongs to a branch. */
    prs: Record<string, PrEntry>;
    heads: Record<string, GitHead>;
    /** Keyed like *prs*. */
    autofix: Record<string, AutoFixRun>;
    loadStatus: (sessionId: string) => Promise<void>;
    /** Joins a read already under way; *fresh* makes that one start over, since what it reads just changed. */
    loadPr: (sessionId: string, repo: GitRepoStatus, fresh?: boolean) => Promise<void>;
    loadHeads: (sessionIds: string[]) => Promise<void>;
    setAutofixRun: (key: string, run: Partial<AutoFixRun>) => void;
    /** The switch's new position, shown before GitHub is read again. */
    setAutofixEnabled: (key: string, enabled: boolean) => void;
    reset: () => void;
}

export const prKey = (sessionId: string, repo: Pick<GitRepoStatus, 'root' | 'branch'>) =>
    `${sessionId}\n${repo.root}\n${repo.branch}`;

/**
 * A repository git could not read this time stays as last read, its error beside it:
 * dropping it would close a review being written on it.
 */
function keepUnread(before: GitStatus | undefined, now: GitStatus): GitStatus {
    const failed = new Set((now.failed ?? []).map((f) => f.root));
    const repos = [...now.repos];
    (before?.repos ?? []).forEach((r, i) => { if (failed.has(r.root)) repos.splice(i, 0, r); });
    return { ...now, repos };
}

const statusRead: Record<string, number> = {};
/** Moves on when the app itself changes what a read would return, so an older reply is dropped. */
const prEpoch: Record<string, number> = {};
const prReads: Record<string, Promise<void>> = {};
/** The most chats the summary route takes at once. */
const HEADS_PER_READ = 500;
const FOCUS_MIN_GAP_MS = 2000;

export const useGitStore = create<GitState>((set, get) => ({
    status: {},
    statusError: {},
    prs: {},
    heads: {},
    autofix: {},
    loadStatus: async (sessionId) => {
        // Overlapping reads (a reply ending as the window regains focus): the latest wins.
        const read = (statusRead[sessionId] = (statusRead[sessionId] ?? 0) + 1);
        try {
            const loaded = expectShape(await gitApi.getGitStatus(sessionId), (r) => Array.isArray(r.repos), 'git status');
            if (read !== statusRead[sessionId]) return;
            set((s) => ({
                status: { ...s.status, [sessionId]: keepUnread(s.status[sessionId], loaded) },
                statusError: { ...s.statusError, [sessionId]: null },
            }));
        } catch (err) {
            if (read !== statusRead[sessionId]) return;
            log.ui.warn(`Could not read the git state of session=${sessionId}`, err);
            set((s) => ({ statusError: { ...s.statusError, [sessionId]: requestErrorText(err) } }));
        }
    },
    loadPr: (sessionId, repo, fresh = false) => {
        const key = prKey(sessionId, repo);
        if (fresh) prEpoch[key] = (prEpoch[key] ?? 0) + 1;
        if (get().prs[key]?.loading) return prReads[key] ?? Promise.resolve();
        const read = async () => {
            for (;;) {
                const epoch = prEpoch[key];
                let next: Partial<PrEntry>;
                try {
                    next = { read: expectShape(await gitApi.getPullRequest(sessionId, repo.root), (r) => typeof r.available === 'boolean' && Array.isArray(r.feedback) && typeof r.autofix?.enabled === 'boolean', 'pull request') };
                } catch (err) {
                    log.ui.warn(`Could not read the pull request of session=${sessionId}`, err);
                    next = { error: requestErrorText(err) };
                }
                if (epoch !== prEpoch[key]) continue;
                set((s) => ({ prs: { ...s.prs, [key]: { read: s.prs[key]?.read ?? null, error: null, loading: false, at: Date.now(), ...next } } }));
                if (next.read) void get().loadHeads(listedIds);
                return;
            }
        };
        set((s) => ({ prs: { ...s.prs, [key]: { read: s.prs[key]?.read ?? null, error: null, at: s.prs[key]?.at ?? null, loading: true } } }));
        prReads[key] = read();
        return prReads[key];
    },
    loadHeads: async (sessionIds) => {
        if (sessionIds.length === 0) return;
        try {
            const turn = ++headsRead;
            const batches: string[][] = [];
            for (let i = 0; i < sessionIds.length; i += HEADS_PER_READ) batches.push(sessionIds.slice(i, i + HEADS_PER_READ));
            const read = await Promise.all(batches.map((ids) => gitApi.getGitSummary(ids)));
            const heads = Object.assign({}, ...read.map((r) => expectShape(r, (x) => typeof x.sessions === 'object', 'git summary').sessions));
            // A slow read of an older chat list never replaces a newer one.
            if (turn === headsRead) set({ heads });
        } catch (err) {
            // The chat list works without branch hints; the Git section reports a real failure.
            log.ui.warn('Could not read the branches of the chat list', err);
        }
    },
    setAutofixRun: (key, run) => set((s) => ({
        autofix: { ...s.autofix, [key]: { ...(s.autofix[key] ?? { running: null, error: null }), ...run } },
    })),
    setAutofixEnabled: (key, enabled) => {
        // A read that began before the switch moved would move it back.
        prEpoch[key] = (prEpoch[key] ?? 0) + 1;
        set((s) => {
            const entry = s.prs[key];
            if (!entry?.read) return {};
            const autofix = { ...entry.read.autofix, enabled, paused: enabled ? null : entry.read.autofix.paused };
            return { prs: { ...s.prs, [key]: { ...entry, read: { ...entry.read, autofix } } } };
        });
    },
    reset: () => set({ status: {}, statusError: {}, prs: {}, heads: {}, autofix: {} }),
}));

let listedIds: string[] = [];
let headsRead = 0;

/** Re-read every open git view; called after any git action. */
export function refreshGit(sessionId: string): Promise<void> {
    void useGitStore.getState().loadHeads(listedIds);
    return useGitStore.getState().loadStatus(sessionId);
}

/** Branch hints for the chat list: read when the list changes and when the window regains focus. */
export function useGitHeads(sessionIds: string[]): void {
    const loadHeads = useGitStore((s) => s.loadHeads);
    const key = sessionIds.join(' ');
    useEffect(() => {
        listedIds = key ? key.split(' ') : [];
        void loadHeads(listedIds);
        const onFocus = () => { if (document.visibilityState === 'visible') void loadHeads(listedIds); };
        window.addEventListener('focus', onFocus);
        return () => window.removeEventListener('focus', onFocus);
    }, [key, loadHeads]);
}

/** Keep one chat's git status current. Mount once per chat view. */
export function useGitStatusSync(sessionId: string, busy: boolean): void {
    const load = useGitStore((s) => s.loadStatus);
    useEffect(() => { void load(sessionId); }, [load, sessionId]);
    useTurnEnd(busy, () => { void load(sessionId); void useGitStore.getState().loadHeads(listedIds); });
    useUndoEvents(sessionId, () => { void load(sessionId); });
    useEffect(() => {
        // Back from the editor or terminal: what changed there shows at once. Focus can
        // fire in bursts (a dialog closing, a click into the pane); one read covers them.
        let last = 0;
        const onFocus = () => {
            if (document.visibilityState !== 'visible' || Date.now() - last < FOCUS_MIN_GAP_MS) return;
            last = Date.now();
            void load(sessionId);
        };
        window.addEventListener('focus', onFocus);
        return () => window.removeEventListener('focus', onFocus);
    }, [load, sessionId]);
}

export function useGitStatus(sessionId: string): { status: GitStatus | null; error: string | null } {
    const status = useGitStore((s) => s.status[sessionId] ?? null);
    const error = useGitStore((s) => s.statusError[sessionId] ?? null);
    return { status, error };
}

/** The chat touches exactly one repository, so a prompt need not say which. */
export function isSoleRepo(status: GitStatus | null): boolean {
    if (!status) return false;
    return new Set([...status.repos, ...(status.untrusted ?? []), ...(status.failed ?? [])].map((r) => r.root)).size === 1;
}

/** The repository a chat mainly works in: its folder's, which the backend lists first. */
export function primaryRepo(status: GitStatus | null): GitRepoStatus | null {
    return status?.repos[0] ?? null;
}
