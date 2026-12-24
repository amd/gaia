// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * A chat's git view. Commits, branches, pushes and pull requests are GAIA's to
 * make in the chat; the calls here that change something run only from a confirm.
 */

import type { DiffScope, GitDiffList, GitFileDiff, GitHead, GitStatus, PullRequestRead } from '../types/git';
import { apiFetch } from './api';

const gitPath = (sessionId: string) => `/sessions/${encodeURIComponent(sessionId)}/git`;
const query = (params: Record<string, string | undefined>) => new URLSearchParams(
    Object.entries(params).filter((e): e is [string, string] => e[1] != null),
).toString();

export async function getGitStatus(sessionId: string): Promise<GitStatus> {
    return apiFetch('GET', `${gitPath(sessionId)}/status`);
}

export async function getGitDiffFiles(sessionId: string, root: string, scope: DiffScope): Promise<GitDiffList> {
    return apiFetch('GET', `${gitPath(sessionId)}/diff?${query({ root, scope })}`);
}

export async function getGitFileDiff(
    sessionId: string, root: string, scope: DiffScope, path: string, oldPath?: string | null,
): Promise<GitFileDiff> {
    return apiFetch('GET', `${gitPath(sessionId)}/diff/file?${query({ root, scope, path, old_path: oldPath ?? undefined })}`);
}

export async function getPullRequest(sessionId: string, root: string): Promise<PullRequestRead> {
    return apiFetch('GET', `${gitPath(sessionId)}/pr?${query({ root })}`);
}

/** Turn Auto-fix on for *pr*, the pull request the user was shown and confirmed; it works on no other. */
export async function turnAutoFixOn(sessionId: string, root: string, pr: { repo: string; number: number }): Promise<{ enabled: boolean }> {
    return apiFetch('POST', `${gitPath(sessionId)}/autofix`, { root, enabled: true, confirmed: true, repo: pr.repo, number: pr.number });
}

export async function turnAutoFixOff(sessionId: string, root: string): Promise<{ enabled: boolean }> {
    return apiFetch('POST', `${gitPath(sessionId)}/autofix`, { root, enabled: false });
}

/**
 * Mark *keys* as being handled now, so the same work is never sent to GAIA twice.
 * Only an Auto-fix claim uses one of its rounds; it names the pull request it acts on (*autoFor*).
 * The reply's `keys` are the ones this call took; another window may hold the rest.
 */
export async function claimAutoFix(sessionId: string, root: string, keys: string[], autoFor?: { repo: string; number: number }): Promise<{ claimed: boolean; rounds: number; keys: string[] }> {
    return apiFetch('POST', `${gitPath(sessionId)}/autofix/claim`, {
        root, keys, auto: !!autoFor, ...(autoFor ? { repo: autoFor.repo, number: autoFor.number } : {}),
    });
}

/** Give back *keys* whose prompt never reached GAIA, so the next read can claim them again. */
export async function releaseAutoFix(sessionId: string, root: string, keys: string[], auto = false): Promise<{ rounds: number }> {
    return apiFetch('POST', `${gitPath(sessionId)}/autofix/release`, { root, keys, auto });
}

/** Put one hunk back as committed. *expected* is the hunk as shown, so a file that changed since is refused. */
export async function discardHunk(sessionId: string, root: string, path: string, hunk: number, expected: string): Promise<{ hunks_left: number }> {
    return apiFetch('POST', `${gitPath(sessionId)}/discard`, { root, path, hunk, expected, confirmed: true });
}

/** Let GAIA run git in a repository whose own config names a program git would start. */
export async function trustRepo(sessionId: string, root: string): Promise<{ root: string }> {
    return apiFetch('POST', `${gitPath(sessionId)}/trust`, { root, confirmed: true });
}

/** *ignored* are the files the user was told go with it; the server refuses if there are others. */
export async function removeWorktree(sessionId: string, root: string, ignored: string[]): Promise<{ branch: string; repo: string }> {
    return apiFetch('POST', `${gitPath(sessionId)}/worktree/remove`, { root, confirmed: true, ignored });
}

export async function getGitSummary(sessionIds: string[]): Promise<{ sessions: Record<string, GitHead> }> {
    return apiFetch('POST', '/git/summary', { session_ids: sessionIds });
}

export async function inspectFolder(path: string): Promise<{ repo: GitHead | null }> {
    return apiFetch('POST', '/git/inspect', { path });
}
