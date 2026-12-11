// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { FolderGit2, GitBranch } from 'lucide-react';
import { useT } from '../../i18n/useT';
import { visibleName } from '../CalendarApproval';
import { PR_STATE_NAME, PrMarks, PrStateIcon } from './gitShared';
import type { GitHead } from '../../types/git';
import './Git.css';

/** Names a repository's default branch usually has; the chat list has no other way to tell. */
const DEFAULT_BRANCHES = new Set(['main', 'master', 'trunk', 'develop']);

/** Whether a chat's branch says something its row doesn't: a work branch, a worktree or a pull request. */
export function headIsWorthALine(head: GitHead): boolean {
    return !!head.pr || head.linked || head.detached || !DEFAULT_BRANCHES.has(head.branch);
}

export function useGitHeadLabel(): (head: GitHead) => string {
    const t = useT();
    return (head) => [
        t('git.chip.branch', { repo: visibleName(head.name), branch: visibleName(head.branch) }),
        head.pr ? `${t('git.chip.pr', { n: head.pr.number })} ${t(PR_STATE_NAME[head.pr.state])}` : null,
    ].filter(Boolean).join(', ');
}

/** A chat row's quiet second line: the branch it works on, and its pull request once one was read. */
export function GitRowLine({ head }: { head: GitHead }) {
    const labelOf = useGitHeadLabel();
    const pr = head.pr ?? null;
    return (
        <span className="sb-git" title={labelOf(head)}>
            {head.linked ? <FolderGit2 size={11} aria-hidden="true" /> : <GitBranch size={11} aria-hidden="true" />}
            <bdi className="sb-git-branch" dir="ltr">{visibleName(head.branch)}</bdi>
            {pr && (
                <span className="sb-git-pr">
                    <PrStateIcon state={pr.state} size={11} />
                    <bdi dir="ltr">#{pr.number}</bdi>
                    <PrMarks pr={pr} size={11} />
                </span>
            )}
        </span>
    );
}
