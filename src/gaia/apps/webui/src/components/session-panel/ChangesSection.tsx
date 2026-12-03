// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Changes (#5278): a running total of what this chat changed on disk, a
 * review of every file across turns, and Undo all. Committing and pull
 * requests live in the Git section, which shows the whole repository.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { AlertTriangle, CornerDownRight, FileDiff as FileDiffIcon, Undo2, X } from 'lucide-react';
import * as api from '../../services/api';
import { expectShape } from '../../utils/responseShape';
import { requestErrorParam, requestErrorText } from '../../utils/requestErrors';
import { log } from '../../utils/logger';
import { useTurnEnd } from '../../hooks/useTurnEnd';
import { useEscapeToClose } from '../../hooks/useEscapeToClose';
import { useFocusTrap } from '../../hooks/useFocusTrap';
import { refreshTurnChanges } from '../../hooks/useTurnChanges';
import { announceUndo, useUndoEvents } from '../../utils/undoEvents';
import { untrackedWarning } from '../../utils/untrackedWork';
import { DiffCard } from '../render/DiffCard';
import { PanelSection } from './PanelSection';
import { useSessionPanelStore } from '../../stores/sessionPanelStore';
import { isCodeFile } from './sessionFocus';
import type { ChatFileChange, SessionChanges } from '../../types/sessionPanel';
import { ref, type MessageKey, type Param } from '../../i18n/registry';
import { tEn, useT, type Translate } from '../../i18n/useT';
import { visibleName } from '../CalendarApproval';
import { InfoBubble } from '../InfoBubble';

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

/** The badge the (English-only) review dialog shows. */
const CHANGE_BADGE: Record<ChatFileChange['change'], string> = {
    edited: 'Edited',
    created: 'Created',
    deleted: 'Deleted',
};

const CHANGE_LABEL: Record<ChatFileChange['change'], MessageKey> = {
    edited: 'chg.edited',
    created: 'chg.created',
    deleted: 'chg.deleted',
};

interface ChangesSectionProps {
    sessionId: string;
    busy: boolean;
    /** The Git section lists these files already: start folded. */
    quiet?: boolean;
    onJumpToMessage: (messageId: number) => boolean;
}

export function ChangesSection({ sessionId, busy, quiet = false, onJumpToMessage }: ChangesSectionProps) {
    const t = useT();
    const [changes, setChanges] = useState<SessionChanges | null>(null);
    const [error, setError] = useState<Param | null>(null);
    // Kept here: after Undo all the list empties, and the result must stay readable.
    const [undone, setUndone] = useState<string | null>(null);

    const load = useCallback(() => {
        Promise.resolve()
            .then(() => api.getSessionChanges(sessionId))
            .then((res) => {
                const loaded = expectShape(res, (r) => Array.isArray(r.files), "list of this chat's changes");
                setChanges(loaded);
                useSessionPanelStore.getState().setSignals(sessionId, {
                    changedFiles: loaded.files.length,
                    changedCode: loaded.files.filter((f) => isCodeFile(f.path)).length,
                });
                setError(null);
            })
            .catch((err) => {
                log.ui.warn(`Could not total what session=${sessionId} changed`, err);
                setError(requestErrorParam(err));
            });
    }, [sessionId]);
    useEffect(load, [load]);
    useTurnEnd(busy, () => { setUndone(null); load(); });
    useUndoEvents(sessionId, load);

    const empty = !changes || changes.files.length === 0;
    // Nothing is shown for chats that changed no files.
    if (!error && empty && !undone) return null;
    return (
        <PanelSection
            id="changes"
            title={t('chg.title')}
            startCollapsed={quiet}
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
                    onUndone={setUndone}
                    onJumpToMessage={onJumpToMessage}
                />
            )}
            {empty && undone && <p className="sp-ok" role="status">{undone}</p>}
        </PanelSection>
    );
}

type UndoPhase = 'idle' | 'confirm' | 'working' | 'conflict' | 'done';

function ChangesBody({ sessionId, busy, changes, onUndone, onJumpToMessage }: {
    sessionId: string;
    busy: boolean;
    changes: SessionChanges;
    onUndone: (text: string) => void;
    onJumpToMessage: (messageId: number) => boolean;
}) {
    const t = useT();
    const [reviewing, setReviewing] = useState(false);
    const [phase, setPhase] = useState<UndoPhase>('idle');
    const [message, setMessage] = useState<string | null>(null);
    const count = changes.files.length;
    // A standing caveat, not an alert: behind an ⓘ, still read out.
    const untracked = changes.incomplete ? untrackedWarning(changes.untracked, { inChat: true }, t) : null;

    const undoAll = async (force: boolean) => {
        setPhase('working');
        setMessage(null);
        try {
            const result = await api.undoAllChanges(sessionId, force);
            const parts = [];
            if (result.restored.length) parts.push(`restored ${plural(result.restored.length, 'file')}`);
            if (result.removed.length) parts.push(`removed ${plural(result.removed.length, 'new file')}`);
            let text = `Undone: ${parts.join(', ') || 'no files needed changing'}.`;
            if (result.kept_folders.length) {
                text += ` Kept ${plural(result.kept_folders.length, 'folder')} the chat created, because they now hold other files.`;
            }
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
                {untracked && (
                    <>
                        <InfoBubble label={t('turnChanges.undoLimits')} placement="below"><p>{untracked}</p></InfoBubble>
                        <span className="visually-hidden" role="note">{untracked}</span>
                    </>
                )}
            </p>
            {changes.pending && <p className="sp-meta">{t('chg.pending')}</p>}
            <ul className="sp-list">
                {changes.files.map((f) => {
                    const latest = f.message_ids[f.message_ids.length - 1];
                    return (
                        <li key={f.path} className="sp-change">
                            <div className="sp-item-text">
                                <span className="sp-item-name" dir="ltr" title={visibleName(f.path)}>{visibleName(baseName(f.path))}</span>
                                <span className="sp-meta">
                                    {t(CHANGE_LABEL[f.change])}
                                    {f.additions != null && <> · <bdi dir="ltr"><span className="sp-add">+{f.additions}</span> <span className="sp-del">−{f.deletions}</span></bdi></>}
                                    {f.message_ids.length > 1 && ` · ${t('chg.turns', { n: f.message_ids.length })}`}
                                </span>
                                {f.changed_since && (
                                    <span className="sp-warn-text"><AlertTriangle size={11} aria-hidden="true" /> {t('chg.outside', { when: f.changed_since })}</span>
                                )}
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
            </ul>
            <div className="sp-actions-row">
                <button type="button" className="sp-action" onClick={() => setReviewing(true)}>
                    <FileDiffIcon size={12} aria-hidden="true" /> {t('chg.review')}
                </button>
                {phase !== 'confirm' && phase !== 'conflict' && (
                    <button
                        type="button"
                        className="sp-action"
                        onClick={() => setPhase('confirm')}
                        disabled={phase === 'working' || busy}
                        title={busy ? t('chg.wait') : undefined}
                    >
                        <Undo2 size={12} aria-hidden="true" /> {phase === 'working' ? t('chg.undoing') : t('chg.undoAll')}
                    </button>
                )}
            </div>
            {phase === 'confirm' && (
                <div className="sp-confirm" role="group" aria-label={t('chg.confirmLabel')}>
                    {t(count === 1 ? 'chg.confirm.one' : 'chg.confirm.other', { files: filesRef(count) })}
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
            {reviewing && <ChatChangesReview changes={changes} onClose={() => setReviewing(false)} />}
        </div>
    );
}

function note(file: ChatFileChange): string | undefined {
    if (file.too_large) return `Too large to show: ${file.before_size} → ${file.after_size} bytes.`;
    if (file.binary) return `Binary file: ${file.before_size} → ${file.after_size} bytes. No text diff.`;
    if (file.truncated) return 'Diff shortened: the change is too long to show in full.';
    return undefined;
}

/** Every file the chat changed, from before its first turn to after its last. */
function ChatChangesReview({ changes, onClose }: { changes: SessionChanges; onClose: () => void }) {
    useEscapeToClose(true, onClose);
    const dialogRef = useRef<HTMLDivElement>(null);
    useFocusTrap(dialogRef, true);
    return (
        <div ref={dialogRef} className="modal-overlay" onClick={onClose} role="dialog" aria-modal="true" aria-label="Review this chat's changes">
            <div className="modal-panel changes-review" onClick={(e) => e.stopPropagation()}>
                <div className="modal-header">
                    <h3>Changes in this chat · {totalText(changes)}</h3>
                    <button type="button" className="btn-icon" onClick={onClose} aria-label="Close">
                        <X size={18} />
                    </button>
                </div>
                <div className="modal-body changes-review-body">
                    {changes.files.map((file) => (
                        <section key={file.path} className="changes-review-file">
                            <DiffCard
                                data={{
                                    path: file.path,
                                    badge: CHANGE_BADGE[file.change],
                                    note: note(file),
                                    unified: file.binary || file.too_large ? '' : file.unified,
                                }}
                            />
                        </section>
                    ))}
                </div>
            </div>
        </div>
    );
}
