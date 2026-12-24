// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The confirms behind the git actions the user runs directly: removing a
 * chat's worktree and turning Auto-fix on. Each says plainly what will happen
 * and runs nothing until its button is pressed.
 */

import { useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { Loader2, X } from 'lucide-react';
import * as gitApi from '../../services/gitApi';
import { requestErrorText } from '../../utils/requestErrors';
import { useEscapeToClose } from '../../hooks/useEscapeToClose';
import { useDialogFocus } from '../../hooks/useDialogFocus';
import { useFocusTrap } from '../../hooks/useFocusTrap';
import { useT } from '../../i18n/useT';
import { visibleName } from '../CalendarApproval';
import { refreshGit } from '../../stores/gitStore';
import type { GitRepoStatus, PullRequest } from '../../types/git';

interface ShellProps {
    title: string;
    note: ReactNode;
    run: string;
    danger?: boolean;
    disabled?: boolean;
    onRun: () => Promise<string>;
    onClose: () => void;
    onDone: (text: string) => void;
    children?: ReactNode;
}

export function DialogShell({ title, note, run, danger, disabled, onRun, onClose, onDone, children }: ShellProps) {
    const t = useT();
    const [running, setRunning] = useState(false);
    const [error, setError] = useState<string | null>(null);
    useEscapeToClose(true, onClose, !running);
    const ref = useRef<HTMLDivElement>(null);
    useFocusTrap(ref, true);
    useDialogFocus(ref, true);

    const go = async () => {
        setRunning(true);
        setError(null);
        try {
            onDone(await onRun());
        } catch (err) {
            setError(requestErrorText(err));
            setRunning(false);
        }
    };

    return createPortal(
        <div className="modal-overlay" onClick={running ? undefined : onClose}>
            <div
                ref={ref}
                className="modal-panel sp-git-dialog"
                role="dialog"
                aria-modal="true"
                aria-label={title}
                onClick={(e) => e.stopPropagation()}
            >
                <div className="modal-header">
                    <h3>{title}</h3>
                    <button type="button" className="btn-icon" onClick={onClose} disabled={running} aria-label={t('git.dlg.close')}>
                        <X size={18} />
                    </button>
                </div>
                <form
                    className="modal-body sp-git-body"
                    onSubmit={(e) => { e.preventDefault(); if (!disabled && !running) void go(); }}
                >
                    <div className="git-dialog-note">{note}</div>
                    {children}
                    {error && <p className="sp-error" role="alert" dir="auto">{error}</p>}
                    <div className="sp-picker-actions">
                        <button type="button" className="btn-secondary" onClick={onClose} disabled={running}>{t('sp.cancel')}</button>
                        <button type="submit" className={danger ? 'btn-danger' : 'btn-primary'} disabled={running || disabled}>
                            {running && <Loader2 size={13} className="spin" aria-hidden="true" />}
                            {run}
                        </button>
                    </div>
                </form>
            </div>
        </div>,
        document.body,
    );
}

const Code = ({ children }: { children: string }) => <bdi dir="ltr" className="git-code">{visibleName(children)}</bdi>;

interface DialogProps {
    sessionId: string;
    repo: GitRepoStatus;
    onClose: () => void;
    onDone: (text: string) => void;
}

export function RemoveWorktreeDialog({ sessionId, repo, onClose, onDone }: DialogProps) {
    const t = useT();
    const ignored = repo.worktree.ignored ?? [];
    return (
        <DialogShell
            title={t('git.dlg.wt.title')}
            note={(
                <>
                    <p>{t('git.dlg.wt.note', { branch: repo.branch })} <Code>{repo.root}</Code></p>
                    {ignored.length > 0 && (
                        <>
                            <p>{t('git.dlg.wt.ignored')}</p>
                            <ul className="git-dialog-list is-long" tabIndex={0} aria-label={t('git.dlg.wt.ignored')}>
                                {/* All of them: agreeing deletes every one. */}
                                {ignored.map((path) => <li key={path}><Code>{path}</Code></li>)}
                            </ul>
                        </>
                    )}
                </>
            )}
            run={t('git.dlg.wt.run')}
            danger
            onRun={async () => {
                try {
                    const res = await gitApi.removeWorktree(sessionId, repo.root, ignored);
                    return t('git.done.wt', { branch: res.branch });
                } catch (err) {
                    // Refused because the folder changed: list what is in it now.
                    await refreshGit(sessionId);
                    throw err;
                }
            }}
            onClose={onClose}
            onDone={onDone}
        />
    );
}

/** What Auto-fix will do on its own, said before it is turned on. */
export function AutoFixDialog({ sessionId, repo, pr, limit, onClose, onDone }: DialogProps & { pr: PullRequest; limit: number }) {
    const t = useT();
    return (
        <DialogShell
            title={t('git.autofix.confirmTitle')}
            note={(
                <>
                    <p className="git-dialog-pr"><Code>{`${pr.repo}#${pr.number}`}</Code> <bdi>{visibleName(pr.title)}</bdi></p>
                    <p>{t('git.autofix.confirmLead')}</p>
                    <ul className="git-dialog-list">
                        <li>{t('git.autofix.confirmChecks')}</li>
                        <li>{t('git.autofix.confirmConflicts')}</li>
                        <li>{t('git.autofix.confirmComments')}</li>
                    </ul>
                    <p>{t('git.autofix.confirmPush', { n: limit })}</p>
                </>
            )}
            run={t('git.autofix.confirmRun')}
            onRun={async () => {
                await gitApi.turnAutoFixOn(sessionId, repo.root, pr);
                return '';
            }}
            onClose={onClose}
            onDone={onDone}
        />
    );
}
