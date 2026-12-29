// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Changes (#5278): a running total of what this chat changed on disk, a
 * review of every file across turns, Undo all, and — in a git folder —
 * Commit and Create PR, each behind a dialog where the drafted message can be
 * edited and nothing runs until the user confirms.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { AlertTriangle, ArrowRight, CornerDownRight, FileDiff as FileDiffIcon, GitBranch, GitCommit, GitPullRequest, Loader2, Undo2, X } from 'lucide-react';
import * as api from '../../services/api';
import { expectShape } from '../../utils/responseShape';
import { requestErrorParam, requestErrorText } from '../../utils/requestErrors';
import { log } from '../../utils/logger';
import { useTurnEnd } from '../../hooks/useTurnEnd';
import { usePanelDialog } from './usePanelDialog';
import { refreshTurnChanges } from '../../hooks/useTurnChanges';
import { keptCopiesNote } from '../../utils/keptCopies';
import { announceUndo, useUndoEvents } from '../../utils/undoEvents';
import { untrackedWarning } from '../../utils/untrackedWork';
import { DiffCard } from '../render/DiffCard';
import { UndoVersions } from '../UndoVersions';
import { PanelSection } from './PanelSection';
import { useSessionPanelStore } from '../../stores/sessionPanelStore';
import { fileKey, isCodeFile } from './sessionFocus';
import { useLatestRead } from '../../hooks/useLatestRead';
import type { ChatFileChange, GitRepo, SessionChanges, SessionGit } from '../../types/sessionPanel';
import { ref, type MessageKey, type Param } from '../../i18n/registry';
import { tEn, useT, type Translate } from '../../i18n/useT';
import { visibleName } from '../CalendarApproval';

function plural(n: number, one: string, many = `${one}s`): string {
    return `${n} ${n === 1 ? one : many}`;
}

function baseName(path: string): string {
    const parts = path.split(/[\\/]/).filter(Boolean);
    return parts[parts.length - 1] ?? path;
}

/** "4 files" as a message param, so each language words its own count. */
const filesRef = (n: number) => ref(n === 1 ? 'chg.files.one' : 'chg.files.other', { n });

/** "4 files changed, +120 −8". */
export function totalText(changes: SessionChanges, t: Translate = tEn): string {
    const { files, additions, deletions } = changes.totals;
    return t('chg.total', { files: filesRef(files), add: additions, del: deletions });
}

const CHANGE_LABEL: Record<ChatFileChange['change'], MessageKey> = {
    edited: 'chg.edited',
    created: 'chg.created',
    deleted: 'chg.deleted',
};

export function useChanges(sessionId: string, busy: boolean) {
    const [changes, setChanges] = useState<SessionChanges | null>(null);
    const [error, setError] = useState<Param | null>(null);
    // Kept here: after Undo all the list empties, and the result must stay readable.
    const [undone, setUndone] = useState<string | null>(null);

    const begin = useLatestRead();
    const load = useCallback(() => {
        const lands = begin();
        Promise.resolve()
            .then(() => api.getSessionChanges(sessionId))
            .then((res) => {
                if (!lands()) return;
                const loaded = expectShape(res, (r) => Array.isArray(r.files), "list of this chat's changes");
                setChanges(loaded);
                useSessionPanelStore.getState().setSignals(sessionId, {
                    changedFiles: loaded.files.length,
                    changedCode: loaded.files.filter((f) => isCodeFile(f.path)).length,
                });
                setError(null);
            })
            .catch((err) => {
                if (!lands()) return;
                log.ui.warn(`Could not total what session=${sessionId} changed`, err);
                setError(requestErrorParam(err));
            });
    }, [begin, sessionId]);
    useEffect(load, [load]);
    useTurnEnd(busy, () => { setUndone(null); load(); });
    useUndoEvents(sessionId, load);

    return { changes, error, load, undone, setUndone };
}

interface ChangesSectionProps {
    sessionId: string;
    busy: boolean;
    data: ReturnType<typeof useChanges>;
    outputPaths: ReadonlySet<string> | null;
    onJumpToMessage: (messageId: number) => boolean;
}

export function ChangesSection({ sessionId, busy, data, outputPaths, onJumpToMessage }: ChangesSectionProps) {
    const t = useT();
    const { changes, error, load, undone, setUndone } = data;
    const empty = !changes || changes.files.length === 0;
    // Nothing is shown for chats that changed no files.
    if (!error && empty && !undone) return null;
    return (
        <PanelSection
            id="changes"
            title={t('chg.title')}
            summary={changes && !empty
                ? t('chg.summary', { files: filesRef(changes.totals.files), add: changes.totals.additions, del: changes.totals.deletions })
                : null}
        >
            {error && <p className="sp-error">{t('chg.error', { error })}</p>}
            {changes && !empty && (
                <ChangesBody
                    sessionId={sessionId}
                    busy={busy}
                    changes={changes}
                    unlisted={outputPaths ? changes.files.filter((file) => !outputPaths.has(fileKey(file.path))) : []}
                    onChanged={load}
                    onUndone={setUndone}
                    onJumpToMessage={onJumpToMessage}
                />
            )}
            {empty && undone && <p className="sp-ok" role="status">{undone}</p>}
        </PanelSection>
    );
}

export function ChangeDetails({ file, showLabel }: { file: ChatFileChange; showLabel: boolean }) {
    const t = useT();
    return (
        <>
            {(showLabel || file.additions != null || file.message_ids.length > 1) && (
                <span className="sp-meta">
                    {showLabel && t(CHANGE_LABEL[file.change])}
                    {file.additions != null && <>
                        {showLabel && ' · '}
                        <span className="sp-add">+{file.additions}</span> <span className="sp-del">−{file.deletions}</span>
                    </>}
                    {file.message_ids.length > 1 && <>
                        {(showLabel || file.additions != null) && ' · '}
                        {t('chg.turns', { n: file.message_ids.length })}
                    </>}
                </span>
            )}
            {file.changed_since && (
                <span className="sp-warn-text"><AlertTriangle size={11} aria-hidden="true" /> {t('chg.outside', { when: file.changed_since })}</span>
            )}
        </>
    );
}

type UndoPhase = 'idle' | 'confirm' | 'working' | 'conflict' | 'done';

function ChangesBody({ sessionId, busy, changes, unlisted, onChanged, onUndone, onJumpToMessage }: {
    sessionId: string;
    busy: boolean;
    changes: SessionChanges;
    unlisted: ChatFileChange[];
    onChanged: () => void;
    onUndone: (text: string) => void;
    onJumpToMessage: (messageId: number) => boolean;
}) {
    const t = useT();
    const [reviewing, setReviewing] = useState(false);
    const [phase, setPhase] = useState<UndoPhase>('idle');
    const [message, setMessage] = useState<string | null>(null);
    const [originals, setOriginals] = useState<string[]>([]);
    const count = changes.files.length;
    const choices = changes.files.filter((f) => f.turn_start);

    const undoAll = async (force: boolean) => {
        setPhase('working');
        setMessage(null);
        try {
            const result = await api.undoAllChanges(sessionId, force, originals);
            const parts = [];
            if (result.restored.length) parts.push(`restored ${plural(result.restored.length, 'file')}`);
            if (result.removed.length) parts.push(`removed ${plural(result.removed.length, 'new file')}`);
            let text = `Undone: ${parts.join(', ') || 'no files needed changing'}.`;
            if (result.kept_folders.length) {
                text += ` Kept ${plural(result.kept_folders.length, 'folder')} the chat created, because they now hold other files.`;
            }
            text += keptCopiesNote(result.kept_copies, tEn);
            setMessage(text);
            setPhase('done');
            onUndone(text);
            announceUndo(sessionId);
            await refreshTurnChanges(sessionId);
        } catch (err) {
            const conflict = (err as { reason?: unknown } | null)?.reason === 'conflict';
            setMessage(requestErrorText(err));
            setPhase(conflict ? 'conflict' : 'idle');
        }
    };

    return (
        <div className="sp-changes">
            <p className="sp-changes-total" aria-live="polite">
                <strong>{totalText(changes, t)}</strong>
                {changes.totals.uncounted > 0 && (
                    <span className="sp-meta"> · {t.plural('chg.uncounted', changes.totals.uncounted)}</span>
                )}
            </p>
            {changes.pending && <p className="sp-meta">{t('chg.pending')}</p>}
            {unlisted.length > 0 && <ul className="sp-list">
                {unlisted.map((f) => {
                    const latest = f.message_ids[f.message_ids.length - 1];
                    return (
                        <li key={f.path} className="sp-change">
                            <div className="sp-item-text">
                                <span className="sp-item-name" dir="ltr" title={visibleName(f.path)}>{visibleName(baseName(f.path))}</span>
                                <ChangeDetails file={f} showLabel />
                            </div>
                            {latest != null && (
                                <button
                                    type="button"
                                    className="btn-icon-sm"
                                    onClick={() => onJumpToMessage(latest)}
                                    aria-label={t('chg.goToLast', { name: visibleName(baseName(f.path)) })}
                                    title={t('sp.goToTurn')}
                                >
                                    <CornerDownRight size={12} />
                                </button>
                            )}
                        </li>
                    );
                })}
            </ul>}
            {changes.incomplete && (
                <p className="sp-warn-text" role="note">
                    <AlertTriangle size={11} aria-hidden="true" /> {untrackedWarning(changes.untracked, { inChat: true }, t)}
                </p>
            )}
            <div className="sp-actions-row">
                <button type="button" className="sp-action" onClick={() => setReviewing(true)}>
                    <FileDiffIcon size={12} aria-hidden="true" /> {t('chg.review')}
                </button>
                {phase !== 'confirm' && phase !== 'conflict' && (
                    <button
                        type="button"
                        className="sp-action"
                        onClick={() => { setOriginals([]); setPhase('confirm'); }}
                        disabled={phase === 'working' || busy}
                        title={busy ? t('chg.wait') : undefined}
                    >
                        <Undo2 size={12} aria-hidden="true" /> {phase === 'working' ? t('chg.undoing') : t('chg.undoAll')}
                    </button>
                )}
            </div>
            {phase === 'confirm' && (
                <div className="sp-confirm" role="group" aria-label={t('chg.confirmLabel')}>
                    {choices.length
                        ? <UndoVersions files={choices} text={t('chg.versions')} originals={originals} onChange={setOriginals} />
                        : t(count === 1 ? 'chg.confirm.one' : 'chg.confirm.other', { files: filesRef(count) })}
                    <span className="sp-actions-row">
                        <button type="button" className="sp-action is-danger" onClick={() => void undoAll(false)}>{t('chg.undoAll')}</button>
                        <button type="button" className="sp-action" onClick={() => setPhase('idle')}>{t('sp.cancel')}</button>
                    </span>
                </div>
            )}
            {message && (
                <div className={phase === 'done' ? 'sp-ok' : 'sp-error'} role={phase === 'done' ? 'status' : 'alert'}>
                    {message}
                    {phase === 'conflict' && (
                        <span className="sp-actions-row">
                            <button type="button" className="sp-action is-danger" onClick={() => void undoAll(true)}>
                                {t('chg.undoAnyway')}
                            </button>
                            <button type="button" className="sp-action" onClick={() => { setPhase('idle'); setMessage(null); }}>{t('chg.keep')}</button>
                        </span>
                    )}
                </div>
            )}
            <GitActions sessionId={sessionId} busy={busy} onCommitted={onChanged} />
            {reviewing && <ChatChangesReview changes={changes} onClose={() => setReviewing(false)} />}
        </div>
    );
}

function note(file: ChatFileChange, t: Translate): string | undefined {
    const sizes = { before: file.before_size, after: file.after_size };
    if (file.too_large) return t('changes.tooLarge', sizes);
    if (file.binary) return t('changes.binary', sizes);
    if (file.truncated) return t('changes.truncated');
    return undefined;
}

/** Every file the chat changed, from before its first turn to after its last. */
function ChatChangesReview({ changes, onClose }: { changes: SessionChanges; onClose: () => void }) {
    const t = useT();
    const [filter, setFilter] = useState('');
    const bodyRef = useRef<HTMLDivElement>(null);
    const query = filter.trim().toLowerCase();
    const files = changes.files.filter((file) => visibleName(file.path).toLowerCase().includes(query));
    const dialogRef = usePanelDialog(onClose);
    // The panel stacks below the sidebar. Let the whole window own its dialogs.
    return createPortal(
        <div ref={dialogRef} className="modal-overlay" onClick={onClose} role="dialog" aria-modal="true" aria-label={t('chg.review')}>
            <div className={`modal-panel changes-review${changes.files.length > 3 ? ' is-long' : ''}`} onClick={(e) => e.stopPropagation()}>
                <div className="modal-header">
                    <h3>{t('chg.title')} · {totalText(changes, t)}</h3>
                    <button type="button" className="btn-icon" onClick={onClose} aria-label={t('changes.close')}>
                        <X size={18} />
                    </button>
                </div>
                {(changes.files.length > 1 || filter) && (
                    <label className="changes-filter">
                        <input type="search" value={filter} placeholder={t('docs.filterPlaceholder')}
                            aria-label={t('docs.filterPlaceholder')} onChange={(e) => {
                                if (bodyRef.current) bodyRef.current.scrollTop = 0;
                                setFilter(e.target.value);
                            }} />
                        <bdi dir="ltr" role="status">{files.length} / {changes.files.length}</bdi>
                    </label>
                )}
                <div className="modal-body changes-review-body" ref={bodyRef}>
                    {!files.length && query && <p className="settings-hint">{t('fileBrowser.noFiles')}</p>}
                    {files.map((file) => (
                        <section key={file.path} className="changes-review-file">
                            <DiffCard
                                data={{
                                    path: file.path,
                                    badge: t(`changes.${file.change}`),
                                    note: note(file, t),
                                    unified: file.binary || file.too_large ? '' : file.unified,
                                }}
                            />
                        </section>
                    ))}
                </div>
            </div>
        </div>,
        document.body,
    );
}

/** Existing servers give prose. Translate the known reasons and preserve unfamiliar detail. */
function blockedReason(repo: GitRepo, t: Translate) {
    const branch = { branch: repo.branch };
    if (repo.pr_blocked === tEn('chatGit.branchNeeded', branch)) return t('chatGit.branchNeeded', branch);
    if (repo.pr_blocked === tEn('chatGit.noGh')) return t('chatGit.noGh');
    if (repo.pr_blocked === tEn('chatGit.noRemote')) return t('chatGit.noRemote');
    return repo.pr_blocked;
}

function uncheckedReason(repo: GitRepo, t: Translate) {
    return repo.status_unchecked === tEn('chatGit.statusUnknown') ? t('chatGit.statusUnknown') : repo.status_unchecked;
}

function GitActions({ sessionId, busy, onCommitted }: { sessionId: string; busy: boolean; onCommitted: () => void }) {
    const t = useT();
    const [git, setGit] = useState<SessionGit | null>(null);
    const [error, setError] = useState<Param | null>(null);
    const [dialog, setDialog] = useState<{ kind: 'commit' | 'pr'; repo: GitRepo } | null>(null);
    const [done, setDone] = useState<string | null>(null);
    const result = useRef<HTMLParagraphElement>(null);
    useEffect(() => {
        if (done) result.current?.scrollIntoView?.({ block: 'nearest' });
    }, [done]);

    const load = useCallback(() => {
        Promise.resolve()
            .then(() => api.getSessionGit(sessionId))
            .then((res) => {
                setGit(expectShape(res, (r) => Array.isArray(r.repos), 'list of git repositories'));
                setError(null);
            })
            .catch((err) => setError(requestErrorParam(err)));
    }, [sessionId]);
    useEffect(load, [load]);
    useTurnEnd(busy, load);
    useUndoEvents(sessionId, load);

    if (error) return <p className="sp-error">{t('chg.gitError', { error })}</p>;
    if (!git || !git.available || git.repos.length === 0) return null;

    return (
        <div className="sp-git">
            {git.repos.map((repo) => (
                <div key={repo.root} className="sp-git-repo">
                    <span className="sp-meta" title={visibleName(repo.root)}>
                        <GitBranch size={12} aria-hidden="true" /> {visibleName(baseName(repo.root))} · {visibleName(repo.branch)}
                        {!repo.status_unchecked && repo.uncommitted.length === 0 && repo.files.length > 0 && <> · {t('chatGit.committed')}</>}
                    </span>
                    <span className="sp-actions-row">
                        <button
                            type="button"
                            className="sp-action"
                            disabled={busy || (repo.uncommitted.length === 0 && !repo.status_unchecked)}
                            onClick={() => { setDone(null); setDialog({ kind: 'commit', repo }); }}
                        >
                            <GitCommit size={12} aria-hidden="true" /> {t('chatGit.commit')}
                        </button>
                        <button
                            type="button"
                            className="sp-action"
                            disabled={busy || repo.pr_blocked != null}
                            title={blockedReason(repo, t) ?? undefined}
                            onClick={() => { setDone(null); setDialog({ kind: 'pr', repo }); }}
                        >
                            <GitPullRequest size={12} aria-hidden="true" /> {t('chatGit.createPr')}
                        </button>
                    </span>
                    {repo.pr_blocked && <span className="sp-meta">{blockedReason(repo, t)}</span>}
                    {repo.status_unchecked && <span className="sp-meta">{uncheckedReason(repo, t)}</span>}
                </div>
            ))}
            {done && <p ref={result} className="sp-ok" role="status">{done}</p>}
            {dialog && (
                <GitDialog
                    sessionId={sessionId}
                    kind={dialog.kind}
                    repo={dialog.repo}
                    onClose={() => setDialog(null)}
                    onDone={(text) => { setDialog(null); setDone(text); load(); onCommitted(); }}
                />
            )}
        </div>
    );
}

/** The message drafted from the chat's turns, editable; nothing runs until the user confirms. */
function GitDialog({ sessionId, kind, repo, onClose, onDone }: {
    sessionId: string;
    kind: 'commit' | 'pr';
    repo: GitRepo;
    onClose: () => void;
    onDone: (text: string) => void;
}) {
    const t = useT();
    const heading = t(kind === 'commit' ? 'chatGit.commitTitle' : 'chatGit.prTitle');
    const [title, setTitle] = useState(repo.draft.title);
    const [body, setBody] = useState(repo.draft.body);
    const [running, setRunning] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const dialogRef = usePanelDialog(onClose, !running);

    const run = async () => {
        setRunning(true);
        setError(null);
        try {
            if (kind === 'commit') {
                const res = await api.commitChanges(sessionId, repo.root, `${title.trim()}\n\n${body.trim()}`.trim());
                onDone(t('chatGit.saved', { files: filesRef(res.files.length), id: res.commit }));
            } else {
                const res = await api.createPullRequest(sessionId, repo.root, title, body);
                onDone(t('chatGit.opened', { url: res.url }));
            }
        } catch (err) {
            setError(requestErrorText(err));
            setRunning(false);
        }
    };

    // Git rechecks all eligible chat paths at commit time. Dirty paths
    // describe the last status read, not a limit on what can be included.
    const files = repo.files;
    const pending = new Set(repo.uncommitted);
    const allPending = !repo.status_unchecked && files.every((file) => pending.has(file));
    return createPortal(
        <div className="modal-overlay" onClick={running ? undefined : onClose}>
            <div
                ref={dialogRef}
                className="modal-panel sp-git-dialog"
                role="dialog"
                aria-modal="true"
                aria-label={heading}
                onClick={(e) => e.stopPropagation()}
            >
                <div className="modal-header">
                    <h3>{heading}</h3>
                    <button type="button" className="btn-icon" onClick={onClose} disabled={running} aria-label={t('changes.close')}>
                        <X size={18} />
                    </button>
                </div>
                <div className="modal-body sp-git-body">
                    {kind === 'pr' && (
                        <div className="git-route" dir="ltr">
                            <GitBranch size={15} aria-hidden="true" /><bdi>{visibleName(repo.branch)}</bdi>
                            <ArrowRight size={15} aria-hidden="true" /><bdi>{visibleName(repo.remote ?? '')}</bdi>
                        </div>
                    )}
                    <p className="sp-meta">{kind === 'commit'
                        ? t('chatGit.commitHelp', { root: visibleName(repo.root), branch: visibleName(repo.branch) })
                        : t('chatGit.prHelp')}</p>
                    {repo.status_unchecked ? <p className="sp-warn-text">{uncheckedReason(repo, t)}</p>
                        : kind === 'pr' && pending.size > 0 && (
                            <p className="sp-warn-text"><AlertTriangle size={14} aria-hidden="true" /> {t('chatGit.localEdits')}</p>
                        )}
                    <label className="sp-field">
                        <span>{t(kind === 'commit' ? 'chatGit.summary' : 'chatGit.title')}</span>
                        <input dir="auto" value={title} onChange={(e) => setTitle(e.target.value)} disabled={running} />
                    </label>
                    <label className="sp-field">
                        <span>{t(kind === 'commit' ? 'newChat.details' : 'chatGit.body')}</span>
                        <textarea dir="auto" value={body} onChange={(e) => setBody(e.target.value)} rows={5} disabled={running} />
                    </label>
                    <details className="sp-meta git-files" open={files.length <= 5}>
                        <summary>{kind === 'pr' ? t('chatGit.changedHere', { n: files.length }) : t.plural('chg.files', files.length)}</summary>
                        <ul>{files.map((file) => (
                            <li key={file}>
                                <bdi dir="ltr">{visibleName(file)}</bdi>
                                {!repo.status_unchecked && pending.has(file) && (kind === 'pr' || !allPending)
                                    && <span>{t('chatGit.uncommitted')}</span>}
                            </li>
                        ))}</ul>
                    </details>
                    {kind === 'commit' && repo.ignored.length > 0 && (
                        <div className="sp-meta">
                            {t('chatGit.ignore')} · <bdi dir="ltr">{repo.ignored.map(visibleName).join(', ')}</bdi>
                        </div>
                    )}
                    {error && <p className="sp-error" role="alert">{error}</p>}
                </div>
                <div className="sp-picker-actions">
                    <button type="button" className="btn-secondary" onClick={onClose} disabled={running}>{t('turnChanges.cancel')}</button>
                    <button type="button" className="btn-primary" onClick={() => void run()} disabled={running || !title.trim()}>
                        {running && <Loader2 size={13} className="spin" aria-hidden="true" />}
                        {kind === 'pr' ? t('chatGit.publish') : allPending
                            ? t('chatGit.commitFiles', { files: filesRef(files.length) })
                            : t('chatGit.commitNow')}
                    </button>
                </div>
            </div>
        </div>,
        document.body,
    );
}
