// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The chat header's git chip: branch, uncommitted line counts and the pull
 * request's state at a glance, the rest in its bubble. One click opens the
 * session panel's Git section. It also keeps the pull request current and runs
 * Auto-fix for the open chat, panel open or not.
 */

import { ArrowDown, ArrowUp, FolderGit2, GitBranch, Wrench } from 'lucide-react';
import { isSoleRepo, prKey, primaryRepo, useGitStatus, useGitStatusSync, useGitStore } from '../../stores/gitStore';
import { useSessionPanelStore } from '../../stores/sessionPanelStore';
import { useT } from '../../i18n/useT';
import { visibleName } from '../CalendarApproval';
import { useBubble } from '../InfoBubble';
import { CHECK_NAME, DiffStat, isAutoFixActive, PR_STATE_NAME, PrMarks, PrStateIcon, useAutoFix, useLiveGitRefresh, usePrSeen, usePullRequestSync } from './gitShared';
import './Git.css';

export function GitChip({ sessionId, busy }: { sessionId: string; busy: boolean }) {
    const t = useT();
    useGitStatusSync(sessionId, busy);
    useLiveGitRefresh(sessionId, busy);
    const { status } = useGitStatus(sessionId);
    const repo = primaryRepo(status);
    usePullRequestSync(sessionId, repo, busy);
    useAutoFix(sessionId, repo, busy, isSoleRepo(status));
    const pr = usePrSeen(sessionId, repo);
    const autofix = useGitStore((s) => (repo ? isAutoFixActive(s.prs[prKey(sessionId, repo)]?.read?.autofix) : false));
    const reveal = useSessionPanelStore((s) => s.reveal);
    const { trigger, bubble } = useBubble<HTMLButtonElement>({ placement: 'below' });
    if (!repo) return null;

    const live = pr && (pr.state === 'open' || pr.state === 'draft');
    const parts = [t('git.chip.branch', { repo: visibleName(repo.name), branch: visibleName(repo.branch) })];
    if (repo.totals.files > 0) parts.push(t.plural('git.files.count', repo.totals.files));
    if (repo.ahead) parts.push(t.plural('git.sync.ahead', repo.ahead));
    if (repo.behind) parts.push(t.plural('git.sync.behind', repo.behind));
    if (pr) parts.push(`${t('git.chip.pr', { n: pr.number })} ${t(PR_STATE_NAME[pr.state])}`);
    if (pr && live && pr.conflicts) parts.push(t('git.chip.conflicts'));
    if (pr && live && pr.checks !== 'none') parts.push(t(CHECK_NAME[pr.checks]));
    if (autofix && live) parts.push(t('git.chip.autofix'));
    const label = parts.join(', ');

    return (
        <>
            <button {...trigger} type="button" className="git-chip" onClick={() => reveal('git')} aria-label={label}>
                {repo.worktree.linked ? <FolderGit2 size={13} aria-hidden="true" /> : <GitBranch size={13} aria-hidden="true" />}
                <bdi className="git-chip-branch" dir="ltr">{visibleName(repo.branch)}</bdi>
                {repo.totals.files > 0 && <DiffStat additions={repo.totals.additions} deletions={repo.totals.deletions} />}
                {(repo.ahead || repo.behind) ? (
                    <span className="git-chip-sync">
                        {repo.ahead ? <bdi dir="ltr"><ArrowUp size={11} aria-hidden="true" />{repo.ahead}</bdi> : null}
                        {repo.behind ? <bdi dir="ltr"><ArrowDown size={11} aria-hidden="true" />{repo.behind}</bdi> : null}
                    </span>
                ) : null}
                {repo.operation && <span className="git-chip-warn">{repo.operation}</span>}
                {pr && (
                    <span className="git-chip-pr">
                        <PrStateIcon state={pr.state} />
                        <bdi dir="ltr">#{pr.number}</bdi>
                        <PrMarks pr={pr} />
                        {autofix && live && <Wrench size={12} className="git-autofix-mark" aria-hidden="true" />}
                    </span>
                )}
            </button>
            {bubble(
                <>
                    <ul className="info-bubble-lines">{parts.map((p) => <li key={p}>{p}</li>)}</ul>
                    <p className="info-bubble-lines">{t('git.chip.click')}</p>
                </>,
            )}
        </>
    );
}
