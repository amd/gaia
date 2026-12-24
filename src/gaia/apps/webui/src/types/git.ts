// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Wire shapes for a chat's git view: branch, uncommitted work, pull request. */

export type GitChange = 'modified' | 'added' | 'deleted' | 'renamed' | 'untracked' | 'conflicted';

export interface GitFile {
    path: string;
    old_path: string | null;
    change: GitChange;
    staged: boolean;
    unstaged: boolean;
    /** Null when the file is binary or too large to count. */
    additions: number | null;
    deletions: number | null;
    /** One of GAIA's file tools changed it in this chat. */
    from_chat: boolean;
    /** Another repository inside this one; its own lines are not shown or changed here. */
    submodule?: boolean;
}

export type CheckState = 'pass' | 'fail' | 'pending' | 'skipped' | 'neutral';
export type PrState = 'open' | 'draft' | 'merged' | 'closed';

/** The last pull request read for a branch; shown without asking GitHub again. */
export interface PrSeen {
    number: number;
    state: PrState;
    checks: CheckState | 'none';
    /** An open pull request that cannot merge until its conflicts are resolved. */
    conflicts: boolean;
    url: string;
}

export interface GitRepoStatus {
    root: string;
    name: string;
    /** The branch, or the short commit when detached. */
    branch: string;
    detached: boolean;
    /** No commit yet. */
    initial: boolean;
    head: string | null;
    upstream: string | null;
    /** The branch's copy on a remote, e.g. `origin/feat`; null until pushed. */
    published: string | null;
    ahead: number | null;
    behind: number | null;
    base: { ref: string; branch: string; ahead: number; behind: number } | null;
    on_base: boolean;
    remotes: { name: string; slug: string | null }[];
    push_remote: string | null;
    github: string | null;
    gh: boolean;
    operation: string | null;
    worktree: {
        linked: boolean;
        main_root: string;
        managed: boolean;
        /** For a worktree GAIA made: files git ignores, which removing it deletes for good. */
        ignored: string[];
    };
    last_commit: { sha: string; subject: string; at: number } | null;
    files: GitFile[];
    more: number;
    totals: { files: number; additions: number; deletions: number; from_chat: number; conflicted: number };
    pr_seen: PrSeen | null;
}

export interface GitStatus {
    available: boolean;
    reason: string | null;
    repos: GitRepoStatus[];
    /** Repositories whose own git config names a program; not read until the user trusts them. */
    untrusted: { root: string; name: string }[];
    /** Repositories git could not read, each with its reason. */
    failed: { root: string; name: string; error: string }[];
}

export interface PrCheck {
    name: string;
    workflow: string | null;
    state: CheckState;
    url: string | null;
}

export interface PullRequest {
    number: number;
    title: string;
    url: string;
    repo: string;
    state: PrState;
    review: 'approved' | 'changes_requested' | 'review_required' | null;
    conflicts: boolean;
    merge_state: string | null;
    head: string | null;
    /** The commit GitHub has for the head. */
    head_sha: string | null;
    author: string | null;
    base: string | null;
    additions: number | null;
    deletions: number | null;
    files: number | null;
    updated_at: string | null;
    checks: { state: CheckState | 'none'; counts: Record<CheckState, number>; items: PrCheck[] };
}

export type PrUnavailable = 'no_branch' | 'not_github' | 'internet_off' | 'gh_missing' | 'gh_signed_out';

/** A comment, review or line thread on a pull request. Its body is someone else's text. */
export interface PrFeedback {
    id: string;
    kind: 'comment' | 'review' | 'thread';
    author: string;
    /** A maintainer or a bot the repository trusts; Auto-fix acts only on these. */
    trusted: boolean;
    body: string;
    path: string | null;
    line: number | null;
    url: string;
    at: string | null;
    handled: boolean;
}

export type AutoFixKind = 'conflicts' | 'checks' | 'comments';

export interface AutoFixState {
    enabled: boolean;
    /** What GAIA should fix next, or null when nothing waits. */
    next: { kind: AutoFixKind; keys: string[] } | null;
    /** Why Auto-fix stopped by itself. */
    paused: null | 'attempts';
    rounds: number;
    limit: number;
}

export interface PullRequestRead {
    available: boolean;
    reason: PrUnavailable | null;
    pr: PullRequest | null;
    feedback: PrFeedback[];
    autofix: AutoFixState;
}

export type DiffScope = 'working' | 'branch';

export interface GitDiffList {
    root: string;
    scope: DiffScope;
    base: string | null;
    files: GitFile[];
    more: number;
}

export interface GitFileDiff {
    path: string;
    unified: string;
    binary: boolean;
    truncated: boolean;
}

/** Repository and branch of a chat's folder, for the chat list. */
export interface GitHead {
    root: string;
    name: string;
    /** The main checkout; every worktree of a repository shares it. */
    main_root: string;
    branch: string;
    detached: boolean;
    linked: boolean;
    pr?: PrSeen | null;
}
