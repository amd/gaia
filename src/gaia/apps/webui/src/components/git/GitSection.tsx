// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Git: the branch a chat works on, what is uncommitted there (whoever changed
 * it), its pull request with checks and review comments, and the next step as
 * one button. GAIA takes every step in the chat: a button hands it the work.
 * Detail that isn't needed at a glance lives in bubbles and the More menu.
 */

import { Fragment, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
    AlertTriangle, ArrowDown, ArrowUp, ChevronRight, CircleCheck, ExternalLink, FileDiff as FileDiffIcon, FolderGit2, GitBranch, GitBranchPlus,
    GitCommit, GitPullRequest, ListChecks, Loader2, MessageSquare, MessageSquareX, MoreHorizontal, RefreshCw, Send, ShieldAlert, Sparkles, Trash2,
    Upload, Wrench,
} from 'lucide-react';
import * as gitApi from '../../services/gitApi';
import { requestErrorText } from '../../utils/requestErrors';
import { isSoleRepo, prKey, primaryRepo, refreshGit, useGitStatus, useGitStore } from '../../stores/gitStore';
import { useChatStore } from '../../stores/chatStore';
import { useSessionPanelStore } from '../../stores/sessionPanelStore';
import { useChanged, usePresence, usePresentList } from '../../hooks/usePresence';
import { useT, dateLocale } from '../../i18n/useT';
import { visibleName } from '../CalendarApproval';
import { Bubble, InfoBubble, useBubble } from '../InfoBubble';
import { Popover } from '../Popover';
import { RadioGroup } from '../RadioGroup';
import { PanelSection } from '../session-panel/PanelSection';
import { Switch } from '../session-panel/Switch';
import { useAppear } from '../session-panel/appear';
import { AutoFixDialog, RemoveWorktreeDialog } from './GitDialogs';
import { GitReview } from './GitReview';
import {
    CHANGE_NAME, CHECK_NAME, CheckIcon, DiffBar, DiffStat, FileGlyph, PR_STATE_NAME, PathLabel, PrMarks, PrStateIcon,
    addressFeedbackPrompt, canHavePr, commitPrompt, createPrPrompt, fixChecksPrompt, fixConflictsPrompt, newBranchPrompt,
    pullPrompt, pushPrompt, resolveOperationPrompt, useHandoff, useSingleFlight, usePrSeen,
} from './gitShared';
import type { MessageKey } from '../../i18n/registry';
import type { AutoFixKind, CheckState, DiffScope, GitFile, GitRepoStatus, PrFeedback, PrUnavailable, PullRequest, PullRequestRead } from '../../types/git';
import './Git.css';

/** File rows shown before "Show more". */
const FILES_SHOWN = 5;

const UNAVAILABLE: Record<PrUnavailable, MessageKey> = {
    no_branch: 'git.pr.why.no_branch',
    not_github: 'git.pr.why.not_github',
    internet_off: 'git.pr.why.internet_off',
    gh_missing: 'git.pr.why.gh_missing',
    gh_signed_out: 'git.pr.why.gh_signed_out',
};

const REVIEW: Record<NonNullable<PullRequest['review']>, MessageKey> = {
    approved: 'git.pr.review.approved',
    changes_requested: 'git.pr.review.changes_requested',
    review_required: 'git.pr.review.review_required',
};

const COUNTED: CheckState[] = ['fail', 'pending', 'pass', 'skipped'];
const CLUSTER: CheckState[] = ['fail', 'pending', 'pass'];
const COUNT_KEY: Record<CheckState, MessageKey> = {
    fail: 'git.pr.count.fail',
    pending: 'git.pr.count.pending',
    pass: 'git.pr.count.pass',
    skipped: 'git.pr.count.skipped',
    neutral: 'git.pr.count.skipped',
};

const FIXING: Record<AutoFixKind, MessageKey> = {
    checks: 'git.autofix.kind.checks',
    conflicts: 'git.autofix.kind.conflicts',
    comments: 'git.autofix.kind.comments',
};

type T = ReturnType<typeof useT>;

interface GitSectionProps {
    sessionId: string;
    busy: boolean;
}

export function GitSection({ sessionId, busy }: GitSectionProps) {
    const t = useT();
    const { status, error } = useGitStatus(sessionId);
    const [picked, setPicked] = useState<string | null>(null);
    const open = useSessionPanelStore((s) => s.sections.git);
    const repos = status?.repos ?? [];
    const untrusted = status?.untrusted ?? [];
    const failed = status?.failed ?? [];
    const repo = repos.find((r) => r.root === picked) ?? primaryRepo(status);
    const seen = usePrSeen(sessionId, repo);

    // Git shows only for a chat known to work in a repository; a failed first read is only logged.
    if (!repo && untrusted.length === 0 && failed.length === 0) return null;
    return (
        <PanelSection
            id="git"
            title={t('git.title')}
            // Open, the branch line right below says all this; folded, nothing of it is lost.
            summary={repo && !open ? (
                <span className="git-summary">
                    <bdi dir="ltr" className="git-summary-branch">{visibleName(repo.branch)}</bdi>
                    {repo.totals.files > 0 && <DiffStat additions={repo.totals.additions} deletions={repo.totals.deletions} />}
                    {seen && (
                        <span className="git-summary-pr">
                            <PrStateIcon state={seen.state} size={12} />
                            <bdi dir="ltr">#{seen.number}</bdi>
                            <PrMarks pr={seen} size={12} />
                        </span>
                    )}
                </span>
            ) : null}
        >
            {error && <p className="sp-error" role="alert" dir="auto">{t('git.error', { error })}</p>}
            {failed.map((f) => <p key={f.root} className="sp-error" role="alert" dir="auto" title={visibleName(f.root)}>{t('git.error', { error: `${visibleName(f.name)}: ${f.error}` })}</p>)}
            {untrusted.map((u) => <TrustRepo key={u.root} sessionId={sessionId} root={u.root} name={u.name} busy={busy} />)}
            {repos.length > 1 && repo && (
                <RadioGroup className="sp-segmented git-repos" aria-label={t('git.repoPicker')}>
                    {repos.map((r) => (
                        <button key={r.root} type="button" role="radio" aria-checked={r.root === repo.root} className={r.root === repo.root ? 'is-selected' : ''} onClick={() => setPicked(r.root)} title={visibleName(r.root)}>
                            <bdi dir="ltr">{visibleName(r.name)}</bdi>
                        </button>
                    ))}
                </RadioGroup>
            )}
            {repo && <RepoView key={repo.root} sessionId={sessionId} repo={repo} busy={busy} sole={isSoleRepo(status)} />}
        </PanelSection>
    );
}

/** A repository whose git config would start a program: nothing is read until the user says so. */
function TrustRepo({ sessionId, root, name, busy }: { sessionId: string; root: string; name: string; busy: boolean }) {
    const t = useT();
    const [running, setRunning] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const run = async () => {
        setRunning(true);
        setError(null);
        try {
            await gitApi.trustRepo(sessionId, root);
            await refreshGit(sessionId);
        } catch (err) {
            setError(requestErrorText(err));
            setRunning(false);
        }
    };
    return (
        <div className="sp-confirm git-trust" role="group" aria-label={t('git.trust.label', { name: visibleName(name) })}>
            <span>
                <ShieldAlert size={12} aria-hidden="true" /> <bdi dir="ltr" className="git-code" title={visibleName(root)}>{visibleName(name)}</bdi>{' '}
                {t('git.trust.note')}
            </span>
            <span className="sp-actions-row">
                <button type="button" className="sp-action is-warning" onClick={() => void run()} disabled={running || busy} title={busy ? t('git.busy') : undefined}>
                    {running && <Loader2 size={12} className="spin" aria-hidden="true" />} {t('git.trust.run')}
                </button>
            </span>
            {error && <span className="sp-error" role="alert" dir="auto">{error}</span>}
        </div>
    );
}

function syncText(repo: GitRepoStatus, t: T): string {
    if (repo.detached) return t('git.sync.detached');
    if (repo.initial) return t('git.sync.initial');
    if (repo.remotes.length === 0) return t('git.sync.noRemote');
    if (!repo.published) return t('git.sync.notPushed');
    // No tracking ref (a single-branch clone): how far apart the two are is unknown.
    if (repo.ahead == null && repo.behind == null) return t('git.sync.published', { ref: repo.published });
    const parts = [];
    if (repo.ahead) parts.push(t.plural('git.sync.ahead', repo.ahead));
    if (repo.behind) parts.push(t.plural('git.sync.behind', repo.behind));
    return parts.length ? parts.join(' · ') : t('git.sync.upToDate');
}

/** One thing GAIA can be asked to do: what it is, what happens, and the message that asks. */
interface Step {
    id: string;
    label: string;
    /** What happens when it is clicked, for its bubble or menu line. */
    note: string;
    icon: ReactNode;
    /** Hand it to GAIA; a thrown error is the card's to show. */
    run: () => Promise<void> | void;
    /** Kept back while an operation is in progress, not only while GAIA replies. */
    needsCleanTree?: boolean;
}

function RepoView({ sessionId, repo, busy, sole }: { sessionId: string; repo: GitRepoStatus; busy: boolean; sole: boolean }) {
    const t = useT();
    const commitable = useMemo(() => repo.files.filter((f) => f.change !== 'conflicted'), [repo.files]);
    // Every file is in the commit until the user takes one out.
    const [excluded, setExcluded] = useState<Set<string>>(new Set());
    const [dialog, setDialog] = useState<'removeWorktree' | null>(null);
    const [review, setReview] = useState<{ path?: string; scope?: DiffScope } | null>(null);
    const [done, setDone] = useState<string | null>(null);
    const [actionError, setActionError] = useState<string | null>(null);
    const [menu, setMenu] = useState(false);
    const menuAnchor = useRef<HTMLButtonElement>(null);
    const entry = useGitStore((s) => s.prs[prKey(sessionId, repo)]);
    const loadPr = useGitStore((s) => s.loadPr);
    const read = entry?.read ?? null;
    const pr = read?.pr ?? null;
    const livePr = pr && (pr.state === 'open' || pr.state === 'draft') ? pr : null;
    const { sent, working, hand } = useHandoff(sessionId, busy);
    const fixing = useGitStore((s) => s.autofix[prKey(sessionId, repo)]?.running?.kind ?? null);

    // The header chip keeps every pull request current; this covers a panel shown before it.
    useEffect(() => {
        if (canHavePr(repo) && !entry) void loadPr(sessionId, repo);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [repo.root, repo.branch, repo.published]);

    // A file that is gone takes its unticked mark along.
    useEffect(() => {
        setExcluded((cur) => {
            const here = new Set(repo.files.map((f) => f.path));
            const left = [...cur].filter((p) => here.has(p));
            return left.length === cur.size ? cur : new Set(left);
        });
    }, [repo.files]);

    const selected = commitable.filter((f) => !excluded.has(f.path)).map((f) => f.path);
    const everything = selected.length === commitable.length;
    const locked = busy || !!repo.operation;
    const branchAhead = !repo.on_base && !repo.detached && (repo.base?.ahead ?? 0) > 0;
    // Offered only once GitHub has said this branch has no open pull request.
    const canPr = !repo.detached && !repo.initial && !repo.on_base && !!repo.github && repo.gh && !livePr && !!repo.base
        && (repo.base?.ahead ?? 0) > 0 && (!repo.published || read?.available === true);
    const needsPush = !repo.detached && !repo.initial && repo.remotes.length > 0 && !!repo.push_remote && (!repo.published || (repo.ahead ?? 0) > 0);

    const steps: Step[] = [];
    if (selected.length > 0) {
        steps.push({
            id: 'commit',
            // The list stops at its display limit; a commit of everything does not.
            label: t.plural('git.action.commit', selected.length + (everything ? repo.more : 0)),
            note: repo.on_base || repo.detached ? t('git.note.commitBranch') : t('git.note.commit'),
            icon: <GitCommit size={13} aria-hidden="true" />,
            run: () => hand('commit', commitPrompt(repo, selected, everything, sole)),
            needsCleanTree: true,
        });
    }
    // Behind with nothing of your own to send: catching up comes first.
    const pull: Step | null = (repo.behind ?? 0) > 0 ? {
        id: 'pull', label: t('git.action.pull'), note: t('git.note.pull'), icon: <ArrowDown size={13} aria-hidden="true" />,
        run: () => hand('pull', pullPrompt(repo, sole)), needsCleanTree: true,
    } : null;
    const push: Step | null = needsPush ? {
        id: 'push', label: repo.published ? t('git.action.push') : t('git.action.publish'), note: t('git.note.push'),
        icon: <Upload size={13} aria-hidden="true" />, run: () => hand('push', pushPrompt(repo, sole)), needsCleanTree: true,
    } : null;
    const branch: Step = {
        id: 'branch', label: t('git.action.newBranch'), note: t('git.note.branch'), icon: <GitBranchPlus size={13} aria-hidden="true" />,
        run: () => hand('branch', newBranchPrompt(repo, sole)), needsCleanTree: true,
    };
    const createPr: Step | null = canPr ? {
        id: 'pr', label: t('git.action.createPr'), note: t('git.note.pr'), icon: <GitPullRequest size={13} aria-hidden="true" />,
        run: () => hand('pr', createPrPrompt(repo, sole)), needsCleanTree: true,
    } : null;
    if (repo.detached) steps.push(branch);
    if (pull && !(repo.ahead ?? 0)) steps.push(pull);
    if (push) steps.push(push);
    if (pull && (repo.ahead ?? 0)) steps.push(pull);
    if (createPr) steps.push(createPr);
    if (!repo.detached) steps.push(branch);

    // The pull request's own next steps, most blocking first.
    const feedback = read?.feedback ?? [];
    const unhandled = feedback.filter((f) => !f.handled);
    const prSteps: Step[] = [];
    if (livePr?.conflicts) {
        prSteps.push({
            id: 'conflicts', label: t('git.pr.fixConflicts'), note: t('git.note.conflicts', { base: livePr.base ?? '' }),
            icon: <Wrench size={13} aria-hidden="true" />, run: () => hand('conflicts', fixConflictsPrompt(livePr)),
        });
    }
    if (livePr && livePr.checks.items.some((c) => c.state === 'fail')) {
        prSteps.push({
            id: 'checks', label: t('git.pr.fixChecks'), note: t('git.note.checks'),
            icon: <Wrench size={13} aria-hidden="true" />, run: () => hand('checks', fixChecksPrompt(livePr, repo, sole)),
        });
    }
    if (livePr && unhandled.length > 0) {
        prSteps.push({
            id: 'comments', label: t.plural('git.fb.address', unhandled.length), note: t('git.note.comments'),
            icon: <Wrench size={13} aria-hidden="true" />,
            run: async () => {
                // Claimed first, so Auto-fix never sends the same comments again.
                let taken: string[];
                try {
                    taken = (await gitApi.claimAutoFix(sessionId, repo.root, unhandled.map((f) => f.id))).keys;
                    if (!Array.isArray(taken)) throw new Error('The claim reply has no keys; the GAIA server is older than this app.');
                } catch (err) {
                    throw new Error(t('git.fb.claimError', { error: requestErrorText(err) }));
                }
                const items = unhandled.filter((f) => taken.includes(f.id));
                if (items.length === 0) throw new Error(t('git.fb.allTaken'));
                await hand('comments', addressFeedbackPrompt(livePr, repo, items, sole), () => gitApi.releaseAutoFix(sessionId, repo.root, taken));
            },
        });
    }
    // Every button is work GAIA does. With an open pull request: what blocks it first, then
    // committing and pushing; nothing left, no button (its title already links to GitHub).
    // Without one, a new branch leads only on a detached HEAD; elsewhere it waits in More.
    const commit = steps.find((s) => s.id === 'commit') ?? null;
    const primary = repo.operation ? null
        : livePr ? prSteps[0] ?? commit ?? push
        : steps.find((s) => s.id !== 'branch' || repo.detached) ?? null;
    const onCard = !!primary && prSteps.includes(primary);

    const once = useSingleFlight();
    const runStep = (step: Pick<Step, 'run'>) => once(async () => {
        setMenu(false);
        setDone(null);
        setActionError(null);
        try {
            await step.run();
        } catch (err) {
            setActionError(err instanceof Error ? err.message : String(err));
        }
    });
    /** A dialog opened from the menu gives focus back to the menu's button: its own row is gone by then. */
    const fromMenu = (open: () => void) => {
        menuAnchor.current?.focus();
        setMenu(false);
        open();
    };

    const stepButton = (step: Step) => (
        <StepButton
            key={step.id}
            step={step}
            disabled={step.needsCleanTree ? locked : busy}
            title={busy ? t('git.busy') : repo.operation && step.needsCleanTree ? t('git.operationShort') : undefined}
            state={sent === step.id ? 'sent' : working === step.id || (busy && fixing === step.id) ? 'working' : 'idle'}
            onRun={() => runStep(step)}
        />
    );

    const more: Array<Step | 'review' | 'worktree'> = [
        ...steps.filter((s) => s !== primary),
        ...prSteps.filter((s) => s !== primary),
    ];
    if (repo.totals.files === 0 && branchAhead) more.push('review');
    if (repo.worktree.managed) more.push('worktree');

    const finish = (text: string) => {
        setDialog(null);
        setDone(text);
        void refreshGit(sessionId);
    };

    const rowPrimary = primary && !onCard ? primary : null;
    const moreMenu = more.length > 0 && (
        <span className="git-more">
            <button
                ref={menuAnchor}
                type="button"
                className="btn-icon-sm git-more-btn"
                aria-label={t('git.more')}
                title={t('git.more')}
                aria-haspopup="dialog"
                aria-expanded={menu}
                onClick={() => setMenu((v) => !v)}
            >
                <MoreHorizontal size={15} aria-hidden="true" />
            </button>
            <Popover open={menu} onClose={() => setMenu(false)} anchor={menuAnchor} label={t('git.more')} placement="below" align="end" className="git-more-menu">
                {more.map((item) => {
                    if (item === 'review') {
                        return (
                            <button key="review" type="button" className="popover-item" onClick={() => fromMenu(() => setReview({ scope: 'branch' }))}>
                                <FileDiffIcon size={14} aria-hidden="true" />
                                <span className="popover-item-body">
                                    <span className="popover-item-title">{t('git.reviewBranch')}</span>
                                    <span className="popover-item-note">{t('git.note.reviewBranch')}</span>
                                </span>
                            </button>
                        );
                    }
                    if (item === 'worktree') {
                        return (
                            <Fragment key="worktree">
                                {more.length > 1 && <div className="popover-divider" />}
                                <button type="button" className="popover-item is-danger" disabled={locked} onClick={() => fromMenu(() => setDialog('removeWorktree'))}>
                                    <Trash2 size={14} aria-hidden="true" />
                                    <span className="popover-item-body">
                                        <span className="popover-item-title">{t('git.dlg.wt.run')}</span>
                                        <span className="popover-item-note">{t('git.note.worktree')}</span>
                                    </span>
                                </button>
                            </Fragment>
                        );
                    }
                    return (
                        <button
                            key={item.id}
                            type="button"
                            className="popover-item"
                            disabled={item.needsCleanTree ? locked : busy}
                            title={busy ? t('git.busy') : undefined}
                            onClick={() => runStep(item)}
                        >
                            {item.icon}
                            <span className="popover-item-body">
                                <span className="popover-item-title">{item.label}</span>
                                <span className="popover-item-note">{item.note}</span>
                            </span>
                        </button>
                    );
                })}
            </Popover>
        </span>
    );

    return (
        <div className="git-repo">
            {/* With no button of its own row, "⋯" ends the branch line instead of standing alone. */}
            <div className="git-head-row">
                <BranchLine repo={repo} t={t} />
                {!rowPrimary && moreMenu}
            </div>

            {repo.operation && (
                <p className="sp-confirm git-operation" role="status">
                    <span className="sp-warn-text"><AlertTriangle size={12} aria-hidden="true" /> {t('git.operation', { op: repo.operation })}</span>
                    {repo.totals.conflicted > 0 && (
                        <span className="sp-actions-row">
                            <button type="button" className="sp-action" disabled={busy} title={busy ? t('git.busy') : undefined} onClick={() => runStep({ run: () => hand('operation', resolveOperationPrompt(repo, sole)) })}>
                                <Wrench size={12} aria-hidden="true" /> {t('git.askResolve')}
                            </button>
                        </span>
                    )}
                </p>
            )}

            <FilesBlock
                repo={repo}
                excluded={excluded}
                setExcluded={setExcluded}
                onReview={(path) => setReview(path ? { path } : { scope: 'working' })}
            />

            {rowPrimary && (
                <div className="git-actions">
                    {stepButton(rowPrimary)}
                    {moreMenu}
                </div>
            )}
            {actionError && <p className="sp-error" role="alert" dir="auto">{actionError}</p>}
            {done && <p className="sp-ok" role="status" dir="auto">{done}</p>}

            <PullRequestCard
                sessionId={sessionId}
                repo={repo}
                action={onCard && primary ? stepButton(primary) : null}
            />

            {dialog === 'removeWorktree' && <RemoveWorktreeDialog sessionId={sessionId} repo={repo} onClose={() => setDialog(null)} onDone={finish} />}
            {review && <GitReview sessionId={sessionId} repo={repo} busy={busy} initialPath={review.path} initialScope={review.scope} onClose={() => setReview(null)} />}
        </div>
    );
}

/** A button that hands a step to GAIA: says what happens in a bubble, acknowledges the click, then shows GAIA at work. */
function StepButton({ step, disabled, title, state, onRun }: {
    step: Step;
    disabled: boolean;
    title?: string;
    state: 'idle' | 'sent' | 'working';
    onRun: () => void;
}) {
    const t = useT();
    const { trigger, bubble } = useBubble<HTMLButtonElement>({ placement: 'below' });
    // Stopped on a question or an approval, GAIA is not at work: the user is.
    const waiting = useChatStore((s) => s.awaitingUser) && state === 'working';
    const label = state === 'sent' ? t('git.sent') : waiting ? t('activity.waiting') : state === 'working' ? t('git.working') : step.label;
    const { changed, key } = useChanged(label);
    // Send is "handed to GAIA" everywhere (the review uses it too); a tick only ever means a check passed.
    const icon = state === 'sent' ? <Send size={13} aria-hidden="true" /> : waiting ? null : state === 'working' ? <Loader2 size={13} className="spin" aria-hidden="true" /> : step.icon;
    return (
        <>
            <button
                {...trigger}
                type="button"
                className={`btn-primary git-primary${state !== 'idle' ? ` is-${state}` : ''}`}
                disabled={disabled || state !== 'idle'}
                aria-label={title && state === 'idle' ? `${label}. ${title}` : label}
                title={disabled && state === 'idle' ? title : undefined}
                onClick={onRun}
            >
                <span key={key} className={`git-step-label${changed ? ' git-swap' : ''}`}>{icon} {label}</span>
            </button>
            {bubble(<>{title && <p className="info-bubble-title">{title}</p>}<p>{step.note}</p></>)}
        </>
    );
}

/** The branch, its distance from the remote, and how much is uncommitted; everything else in its bubble. */
function BranchLine({ repo, t }: { repo: GitRepoStatus; t: T }) {
    const facts = (
        <>
            <p className="info-bubble-title"><bdi dir="ltr">{visibleName(repo.branch)}</bdi></p>
            <ul className="info-bubble-lines">
                <li>{syncText(repo, t)}</li>
                {repo.published && (repo.ahead != null || repo.behind != null) && <li>{t('git.sync.asOfFetch', { ref: repo.published })}</li>}
                {repo.base && !repo.on_base && !repo.detached && (
                    <li>{t('git.base', { ahead: repo.base.ahead, behind: repo.base.behind })} <bdi dir="ltr">{visibleName(repo.base.branch)}</bdi></li>
                )}
                {repo.last_commit && (
                    <li>{t('git.lastCommit')}: <bdi dir="ltr">{repo.last_commit.sha}</bdi> <span dir="auto">{repo.last_commit.subject}</span></li>
                )}
                {repo.worktree.linked && (
                    <li title={visibleName(repo.root)}>{t('git.worktreeTitle', { path: visibleName(repo.root.split(/[\\/]/).filter(Boolean).pop() ?? repo.root) })}</li>
                )}
            </ul>
        </>
    );
    const ahead = repo.ahead ?? 0;
    const behind = repo.behind ?? 0;
    return (
        <Bubble as="div" className="git-branch-line" content={facts} label={t('git.branchFacts', { branch: visibleName(repo.branch) })}>
            {repo.worktree.linked
                ? <FolderGit2 size={14} className="git-branch-icon" aria-label={t('git.worktree')} role="img" />
                : <GitBranch size={14} className="git-branch-icon" aria-hidden="true" />}
            <bdi className="git-branch-name" dir="ltr">{visibleName(repo.branch)}</bdi>
            {(ahead > 0 || behind > 0) && (
                <span className="git-sync">
                    {ahead > 0 && <Count value={ahead} label={t.plural('git.sync.ahead', ahead)}><ArrowUp size={11} aria-hidden="true" /></Count>}
                    {behind > 0 && <Count value={behind} label={t.plural('git.sync.behind', behind)}><ArrowDown size={11} aria-hidden="true" /></Count>}
                </span>
            )}
        </Bubble>
    );
}

/** A number that ticks over when it changes, never on first paint. */
function Count({ value, label, children }: { value: number; label: string; children?: ReactNode }) {
    const { changed, key } = useChanged(value);
    return (
        <bdi key={key} dir="ltr" className={changed ? 'git-tick' : undefined} title={label} role="img" aria-label={label}>
            {children}{value}
        </bdi>
    );
}

/** The uncommitted files: at most five at rest, checkboxes only once the user is choosing. */
function FilesBlock({ repo, excluded, setExcluded, onReview }: {
    repo: GitRepoStatus;
    excluded: Set<string>;
    setExcluded: (next: Set<string>) => void;
    onReview: (path?: string) => void;
}) {
    const t = useT();
    const appear = useAppear();
    const has = repo.files.length > 0;
    const { mounted, leaving, ref } = usePresence<HTMLDivElement>(has);
    // While the block folds away after a commit, it still shows what was committed.
    const last = useRef(repo);
    if (has) last.current = repo;
    const shown = has ? repo : last.current;
    const [choosing, setChoosing] = useState(false);
    const [expanded, setExpanded] = useState(false);
    const listRef = useRef<HTMLUListElement>(null);
    const commitable = shown.files.filter((f) => f.change !== 'conflicted');
    const chatFiles = commitable.filter((f) => f.from_chat);
    const visible = expanded ? shown.files : shown.files.slice(0, FILES_SHOWN);
    const rows = usePresentList(visible, (f) => f.path, listRef);
    if (!mounted) return null;

    const toggle = (path: string) => {
        const next = new Set(excluded);
        if (next.has(path)) next.delete(path); else next.add(path);
        setExcluded(next);
    };
    const picking = choosing || excluded.size > 0;

    return (
        <div ref={ref} className={`git-files-block${leaving ? ' is-leaving' : ''}${appear}`}>
            <div className="git-files-head">
                <span className="git-files-title">{t.plural('git.nFiles', shown.totals.files)}</span>
                <DiffStat additions={shown.totals.additions} deletions={shown.totals.deletions} />
                <DiffBar additions={shown.totals.additions} deletions={shown.totals.deletions} />
                <span className="git-files-tools">
                    {commitable.length > 1 && (
                        <button
                            type="button"
                            className={`btn-icon-sm git-choose${picking ? ' is-on' : ''}`}
                            aria-pressed={picking}
                            aria-label={t('git.files.choose')}
                            title={t('git.files.chooseTitle')}
                            onClick={() => { setChoosing(!picking); if (picking) setExcluded(new Set()); }}
                        >
                            <ListChecks size={13} aria-hidden="true" />
                        </button>
                    )}
                    <button type="button" className="sp-action git-review-btn" onClick={() => onReview()} title={t('git.reviewTitle')}>
                        <FileDiffIcon size={12} aria-hidden="true" /> {t('git.review')}
                    </button>
                </span>
            </div>
            {picking && (
                <div className="git-select sp-appear" role="group" aria-label={t('git.files.select')}>
                    <span className="sp-quiet">{t('git.files.select')}</span>
                    <button type="button" className="link-btn" onClick={() => setExcluded(new Set())}>{t('git.files.selectAll')}</button>
                    {chatFiles.length > 0 && chatFiles.length < commitable.length && (
                        <button type="button" className="link-btn" onClick={() => setExcluded(new Set(commitable.filter((f) => !f.from_chat).map((f) => f.path)))}>
                            {t('git.files.selectChat')}
                        </button>
                    )}
                </div>
            )}
            <ul ref={listRef} className={`git-files${picking ? ' is-choosing' : ''}`} aria-label={t('git.files.label')}>
                {rows.map(({ item: f, entering, leaving: going }) => (
                    <FileRow
                        key={f.path}
                        file={f}
                        className={`${entering ? ' sp-appear' : ''}${going ? ' is-leaving' : ''}`}
                        checked={f.change !== 'conflicted' && !excluded.has(f.path)}
                        onToggle={() => toggle(f.path)}
                        onOpen={() => onReview(f.path)}
                    />
                ))}
            </ul>
            {shown.files.length > FILES_SHOWN && (
                <button type="button" className="git-show-more" aria-expanded={expanded} onClick={() => setExpanded((v) => !v)}>
                    {expanded ? t('git.pr.fewer') : t('turnChanges.showMore', { n: shown.files.length - FILES_SHOWN })}
                </button>
            )}
            {shown.more > 0 && <p className="sp-meta">{t.plural('git.files.more', shown.more)}</p>}
        </div>
    );
}

function FileRow({ file: f, className, checked, onToggle, onOpen }: {
    file: GitFile;
    className: string;
    checked: boolean;
    onToggle: () => void;
    onOpen: () => void;
}) {
    const t = useT();
    const conflicted = f.change === 'conflicted';
    return (
        <li data-key={f.path} className={`git-file is-${f.change}${className}`}>
            <span className="git-file-slot">
                <FileGlyph path={f.path} conflicted={conflicted} />
                <input type="checkbox" checked={checked} disabled={conflicted} onChange={onToggle} aria-label={t('git.files.pick', { path: f.path })} />
            </span>
            <button
                type="button"
                className="git-file-open"
                onClick={onOpen}
                title={t('git.files.open', { path: f.path })}
                aria-label={t('git.files.row', { change: t(CHANGE_NAME[f.change]), path: f.path })}
            >
                <PathLabel path={f.path} />
            </button>
            {f.from_chat && <span className="git-chat-dot" title={t('git.files.fromChat')} aria-label={t('git.files.fromChat')} role="img"><Sparkles size={10} aria-hidden="true" /></span>}
            <DiffStat additions={f.additions} deletions={f.deletions} />
        </li>
    );
}

function PullRequestCard({ sessionId, repo, action }: { sessionId: string; repo: GitRepoStatus; action: ReactNode }) {
    const t = useT();
    const key = prKey(sessionId, repo);
    const entry = useGitStore((s) => s.prs[key]);
    const appear = useAppear();
    if (!repo.github || repo.detached || repo.initial || !repo.published) return null;
    const read = entry?.read;
    const failed = entry?.error
        ? <p className="sp-error git-pr-error" role="alert" dir="auto">{t('git.pr.error', { error: entry.error })}</p>
        : null;
    // A failed re-read keeps the last pull request on screen, so Auto-fix can still be turned off.
    if (!read || (failed && !read.pr)) return failed;
    if (!read.available && read.reason) {
        // Said only where a pull request exists or could be created; elsewhere it answers nothing asked.
        const relevant = !!repo.pr_seen || (!repo.on_base && (repo.base?.ahead ?? 0) > 0);
        return relevant ? <p className="sp-meta git-pr-why">{t(UNAVAILABLE[read.reason])}</p> : null;
    }
    if (!read.pr) return null;
    return (
        <div className={`git-pr${appear}`} aria-label={t('git.pr.title')} role="group">
            {failed}
            <PrBody sessionId={sessionId} repo={repo} read={read} pr={read.pr} at={entry?.at ?? null} loading={!!entry?.loading} action={action} />
        </div>
    );
}

function PrBody({ sessionId, repo, read, pr, at, loading, action }: {
    sessionId: string;
    repo: GitRepoStatus;
    read: PullRequestRead;
    pr: PullRequest;
    at: number | null;
    loading: boolean;
    action: ReactNode;
}) {
    const t = useT();
    const loadPr = useGitStore((s) => s.loadPr);
    const [showAll, setShowAll] = useState(false);
    const titleBubble = useBubble<HTMLAnchorElement>({ placement: 'below' });
    const clusterBubble = useBubble<HTMLButtonElement>({ placement: 'below' });
    const live = pr.state === 'open' || pr.state === 'draft';
    const conflicts = usePresence<HTMLSpanElement>(live && pr.conflicts);
    const checkedAt = at ? t('git.pr.checkedAt', { time: new Date(at).toLocaleTimeString(dateLocale(t), { hour: 'numeric', minute: '2-digit' }) }) : null;
    const counts = COUNTED.filter((s) => pr.checks.counts[s] > 0).map((s) => t(COUNT_KEY[s], { n: pr.checks.counts[s] })).join(' · ');
    const failing = pr.checks.items.filter((c) => c.state === 'fail');
    const ran = pr.checks.items.filter((c) => c.state !== 'skipped' && c.state !== 'neutral');
    const rest = pr.checks.items.filter((c) => c.state === 'skipped' || c.state === 'neutral');
    const listed = showAll ? [...ran, ...rest] : failing;
    const loud = pr.review === 'approved' || pr.review === 'changes_requested';
    const hasMarks = (live && loud) || conflicts.mounted || pr.checks.items.length > 0;

    return (
        <>
            <div className="git-pr-head">
                <a {...titleBubble.trigger} className="git-pr-title" href={pr.url} target="_blank" rel="noopener noreferrer">
                    <PrStateIcon state={pr.state} size={14} />
                    <span className="git-pr-text">
                        <span dir="auto" className="git-pr-name">{pr.title}</span>{' '}
                        <span className="git-pr-ref"><bdi dir="ltr" className="git-pr-number">#{pr.number}</bdi> <ExternalLink size={11} aria-hidden="true" className="git-ext" /></span>
                    </span>
                </a>
                <button
                    type="button"
                    className="btn-icon-sm git-pr-refresh"
                    onClick={() => void loadPr(sessionId, repo)}
                    disabled={loading}
                    aria-label={t('git.pr.refresh')}
                    title={checkedAt ? `${t('git.pr.refresh')} · ${checkedAt}` : t('git.pr.refresh')}
                >
                    {loading ? <Loader2 size={12} className="spin" aria-hidden="true" /> : <RefreshCw size={12} aria-hidden="true" />}
                </button>
            </div>
            {titleBubble.bubble(
                <>
                    <p className="info-bubble-title" dir="auto">{pr.title}</p>
                    <ul className="info-bubble-lines">
                        <li>
                            {t(PR_STATE_NAME[pr.state])}
                            {pr.base && <> · {t('git.pr.into')} <bdi dir="ltr">{visibleName(pr.base)}</bdi></>}
                            {' · '}<DiffStat additions={pr.additions} deletions={pr.deletions} />
                        </li>
                        {live && pr.review && <li>{t(REVIEW[pr.review])}</li>}
                        {pr.author && <li>{t('git.pr.author', { name: pr.author })}</li>}
                        {checkedAt && <li>{checkedAt}</li>}
                        <li>{t('git.pr.openGithub')}</li>
                    </ul>
                </>,
            )}
            {hasMarks && <div className="git-pr-marks">
                {live && loud && pr.review && (
                    <span className={`git-review-mark is-${pr.review}`}>
                        {pr.review === 'approved' ? <CircleCheck size={12} aria-hidden="true" /> : <MessageSquareX size={12} aria-hidden="true" />} {t(REVIEW[pr.review])}
                    </span>
                )}
                {conflicts.mounted && (
                    <span ref={conflicts.ref} className={`git-conflict-mark${conflicts.leaving ? ' is-leaving' : ''}`} title={t('git.pr.conflicts', { base: pr.base ?? '' })}>
                        <AlertTriangle size={12} className="git-conflict-icon" aria-hidden="true" /> {t('git.pr.conflictsShort')}
                    </span>
                )}
                {pr.checks.items.length > 0 && (
                    <>
                        <button
                            {...clusterBubble.trigger}
                            type="button"
                            className="git-check-cluster"
                            aria-expanded={showAll}
                            aria-label={`${counts}. ${showAll ? t('git.pr.fewer') : t('git.pr.showAll', { n: pr.checks.items.length })}`}
                            onClick={() => setShowAll((v) => !v)}
                        >
                            {CLUSTER.filter((s) => pr.checks.counts[s] > 0).map((s) => (
                                <span key={s} className={`git-cluster-part is-${s}`}>
                                    <CheckIcon state={s} size={12} />
                                    <bdi dir="ltr">{pr.checks.counts[s]}</bdi>
                                </span>
                            ))}
                        </button>
                        {clusterBubble.bubble(<><p>{counts}</p><p className="info-bubble-lines">{showAll ? t('git.pr.fewerNote') : t('git.pr.showAllNote')}</p></>)}
                    </>
                )}
            </div>}
            {listed.length > 0 && (
                <ul className="git-checks" aria-label={t('git.pr.checks')}>
                    {listed.map((c, i) => {
                        const label = (
                            <>
                                <CheckIcon state={c.state} label={t(CHECK_NAME[c.state])} />
                                <span className="git-check-name" dir="auto">{c.name}</span>
                            </>
                        );
                        return (
                            <li key={`${c.workflow ?? ''}/${c.name}/${i}`} className={`git-check is-${c.state}`} title={c.workflow ? `${c.workflow} · ${t(CHECK_NAME[c.state])}` : t(CHECK_NAME[c.state])}>
                                {c.url
                                    ? <a href={c.url} target="_blank" rel="noopener noreferrer">{label}<ExternalLink size={10} aria-hidden="true" className="git-ext" /></a>
                                    : <span>{label}</span>}
                            </li>
                        );
                    })}
                </ul>
            )}
            {live && action && <div className="git-pr-action">{action}</div>}
            {live && <FeedbackBlock sessionId={sessionId} repo={repo} feedback={read.feedback} />}
            {live && repo.gh && <AutoFixRow sessionId={sessionId} repo={repo} read={read} />}
        </>
    );
}

/** Review comments: one line at rest, the comments under it. Their text is someone else's, shown as written. */
function FeedbackBlock({ sessionId, repo, feedback }: { sessionId: string; repo: GitRepoStatus; feedback: PrFeedback[] }) {
    const t = useT();
    const appear = useAppear();
    const loadPr = useGitStore((s) => s.loadPr);
    const [error, setError] = useState<string | null>(null);
    if (feedback.length === 0) return null;
    const open = feedback.filter((f) => !f.handled);
    const handled = feedback.filter((f) => f.handled);
    // A round that was stopped or failed leaves its comments handled; this is the way back.
    const reopen = async () => {
        setError(null);
        try {
            await gitApi.releaseAutoFix(sessionId, repo.root, handled.map((f) => f.id));
            await loadPr(sessionId, repo, true);
        } catch (err) {
            setError(requestErrorText(err));
        }
    };
    const again = (
        <>
            <button type="button" className="link-btn git-fb-reopen" title={t('git.fb.reopenHint')} onClick={() => void reopen()}>{t('git.fb.reopen')}</button>
            {error && <p className="sp-error" role="alert" dir="auto">{error}</p>}
        </>
    );
    return (
        <details className={`git-fb${appear}`}>
            <summary>
                <MessageSquare size={12} aria-hidden="true" />
                {open.length > 0 ? t.plural('git.fb.count', open.length) : t.plural('git.fb.handledOnly', handled.length)}
                <ChevronRight size={12} className="git-fold" aria-hidden="true" />
            </summary>
            {open.length > 0 && <FeedbackList items={open} />}
            {handled.length > 0 && open.length > 0 && (
                <details className="git-fb-handled">
                    <summary>{t.plural('git.fb.handled', handled.length)} <ChevronRight size={12} className="git-fold" aria-hidden="true" /></summary>
                    <FeedbackList items={handled} />
                    {again}
                </details>
            )}
            {open.length === 0 && <><FeedbackList items={handled} />{again}</>}
        </details>
    );
}

function FeedbackList({ items }: { items: PrFeedback[] }) {
    const t = useT();
    return (
        <ul className="git-fb-list">
            {items.map((f) => (
                <li key={f.id} className="git-fb-item">
                    <span className="git-fb-head">
                        <bdi dir="ltr" className="git-fb-author" title={f.trusted ? t('git.fb.trusted') : undefined}>{visibleName(f.author)}</bdi>
                        {f.path && (
                            <bdi dir="ltr" className="git-path git-fb-where" title={visibleName(f.path)}>
                                {visibleName(f.path)}{f.line != null ? `:${f.line}` : ''}
                            </bdi>
                        )}
                        <a href={f.url} target="_blank" rel="noopener noreferrer" className="git-fb-link" aria-label={t('git.fb.open')} title={t('git.fb.open')}>
                            <ExternalLink size={11} aria-hidden="true" />
                        </a>
                    </span>
                    <span className="git-fb-body" dir="auto"><CommentText text={f.body} /></span>
                </li>
            ))}
        </ul>
    );
}

/** A comment's preview, its `code` set as code and blank lines closed up. Every hidden character but a line break is shown as a code. */
function CommentText({ text }: { text: string }) {
    const shown = text.split('\n').filter((l) => l.trim()).map(visibleName).join('\n');
    return <>{shown.split(/`([^`\n]+)`/).map((part, i) => (i % 2 ? <code key={i} dir="ltr">{part}</code> : part))}</>;
}

/** Auto-fix: one switch, what it does in a bubble and the confirm, and what it is doing now. */
function AutoFixRow({ sessionId, repo, read }: { sessionId: string; repo: GitRepoStatus; read: PullRequestRead }) {
    const t = useT();
    const key = prKey(sessionId, repo);
    const run = useGitStore((s) => s.autofix[key]);
    const setEnabled = useGitStore((s) => s.setAutofixEnabled);
    const loadPr = useGitStore((s) => s.loadPr);
    const [confirming, setConfirming] = useState(false);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const af = read.autofix;
    const { changed, key: popKey } = useChanged(af.enabled);

    const turnOff = async () => {
        setSaving(true);
        setError(null);
        // Off here first, so a claim already in flight sends nothing.
        setEnabled(key, false);
        try {
            await gitApi.turnAutoFixOff(sessionId, repo.root);
            void loadPr(sessionId, repo, true);
        } catch (err) {
            setEnabled(key, true);
            setError(requestErrorText(err));
        } finally {
            setSaving(false);
        }
    };

    let status: ReactNode = null;
    // At its limit it is still switched on, but sends nothing until resumed.
    const stopped = af.paused === 'attempts';
    if (af.enabled && run?.running) {
        status = `${t(FIXING[run.running.kind])} · ${t('git.autofix.round', { n: run.running.round, limit: af.limit })}`;
    } else if (stopped) {
        status = null;
    } else if (af.enabled) {
        status = t('git.autofix.watching');
    } else {
        status = t('env.off');
    }

    return (
        <>
            <div className={`git-autofix${af.enabled && !stopped ? ' is-on' : ''}`}>
                <Wrench size={14} className="git-autofix-icon" aria-hidden="true" />
                <span className="git-autofix-name">{t('git.autofix.label')}</span>
                <InfoBubble label={t('git.autofix.about')} placement="below">
                    <p>{t('git.autofix.hint', { n: af.limit })}</p>
                </InfoBubble>
                {status && <span key={popKey} className={`git-autofix-status${changed ? ' git-pop-soft' : ''}`} role="status">{status}</span>}
                <Switch
                    checked={af.enabled}
                    onChange={(on) => (on ? setConfirming(true) : void turnOff())}
                    disabled={saving}
                    label={t('git.autofix.label')}
                />
            </div>
            {stopped && !run?.running && (
                <div className="git-autofix-stopped" role="status">
                    <span className="git-autofix-status-full">{t('git.autofix.paused', { n: af.limit })}</span>
                    <button type="button" className="link-btn git-autofix-resume" onClick={() => setConfirming(true)}>{t('git.autofix.resume')}</button>
                </div>
            )}
            {run?.error && <p className="sp-error" role="alert" dir="auto">{t('git.autofix.claimError', { error: run.error })}</p>}
            {error && <p className="sp-error" role="alert" dir="auto">{error}</p>}
            {confirming && read.pr && (
                <AutoFixDialog
                    sessionId={sessionId}
                    repo={repo}
                    pr={read.pr}
                    limit={af.limit}
                    onClose={() => setConfirming(false)}
                    onDone={() => {
                        setConfirming(false);
                        setEnabled(key, true);
                        void loadPr(sessionId, repo, true);
                    }}
                />
            )}
        </>
    );
}
