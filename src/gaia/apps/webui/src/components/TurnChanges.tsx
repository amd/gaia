// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState } from 'react';
import { AlertCircle, FileDiff, Info, Loader2, Undo2 } from 'lucide-react';
import * as api from '../services/api';
import { useTurnChanges } from '../hooks/useTurnChanges';
import { pluralKey, type PluralKey, type Say } from '../i18n/registry';
import { useT } from '../i18n/useT';
import { announceUndo } from '../utils/undoEvents';
import { describeUntracked, groupUntracked, untrackedWarning } from '../utils/untrackedWork';
import { ChangesReview } from './ChangesReview';
import { visibleName } from './CalendarApproval';
import { QuietNote } from './QuietNote';
import { FileGlyph } from './git/gitShared';
import { parseUnified } from './render/DiffLines';
import type { MessageKey } from '../i18n/types';
import { log } from '../utils/logger';
import type { TurnChanges as Turn } from '../types/changes';
import './TurnChanges.css';

const sayCount = (say: Say, base: PluralKey, n: number) => say(pluralKey(base, n), { n });

type Phase = 'idle' | 'confirm' | 'working' | 'conflict' | 'done';

interface TurnChangesProps {
    sessionId: string;
    messageId: number;
}

/** Files listed before "Show more". */
const FILES_SHOWN = 3;

type LineCounts = Record<string, { add: number; del: number } | null>;
const countsCache = new Map<string, LineCounts>();

/** Lines added and removed per file, counted from the turn's diff; null for a file with no text diff. */
function useLineCounts(sessionId: string, turn: Turn | null): LineCounts {
    const key = turn ? `${sessionId}/${turn.turn_id}/${turn.restored_at ?? ''}` : '';
    const [counts, setCounts] = useState<LineCounts>(() => countsCache.get(key) ?? {});
    useEffect(() => {
        if (!turn || turn.files.length === 0) return undefined;
        const cached = countsCache.get(key);
        if (cached) { setCounts(cached); return undefined; }
        let live = true;
        Promise.resolve()
            .then(() => api.getTurnDiff(sessionId, turn.turn_id))
            .then((res) => {
                const next: LineCounts = {};
                for (const file of res.files) {
                    if (file.binary || file.too_large) { next[file.path] = null; continue; }
                    const lines = parseUnified(file.unified);
                    next[file.path] = { add: lines.filter((l) => l.kind === 'added').length, del: lines.filter((l) => l.kind === 'removed').length };
                }
                countsCache.set(key, next);
                if (live) setCounts(next);
            })
            // The names still show; Review reports a diff that can't be read.
            .catch((err) => log.ui.warn(`Could not count the lines turn=${turn.turn_id} changed`, err));
        return () => { live = false; };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [key, sessionId]);
    return counts;
}

const CHANGE_LABEL: Record<string, MessageKey> = { edited: 'changes.edited', created: 'changes.created', deleted: 'changes.deleted' };

/** "Undo this turn" and "Review changes" under an answer whose turn changed files. */
export function TurnChanges({ sessionId, messageId }: TurnChangesProps) {
    const t = useT();
    const { turn, error: loadError, refresh } = useTurnChanges(sessionId, messageId);
    // An agent that keeps no record of a turn's changes (gaiacpp) simply shows nothing here.
    const unrecorded = !turn || (turn.files.length === 0 && !turn.incomplete);
    const [phase, setPhase] = useState<Phase>('idle');
    const [message, setMessage] = useState<string | null>(null);
    // A path opens the review at that file.
    const [reviewing, setReviewing] = useState<boolean | string>(false);
    const [showAll, setShowAll] = useState(false);
    const lineCounts = useLineCounts(sessionId, turn);

    const undo = useCallback(async (force: boolean) => {
        if (!turn) return;
        setPhase('working');
        setMessage(null);
        try {
            const result = await api.undoTurn(sessionId, turn.turn_id, force);
            setMessage(t.compose((say) => {
                const parts = [];
                if (result.restored.length) parts.push(sayCount(say, 'turnChanges.restored', result.restored.length));
                if (result.removed.length) parts.push(sayCount(say, 'turnChanges.removed', result.removed.length));
                let text = parts.length
                    ? say('turnChanges.undone', { list: parts.join(say('untracked.sep')) })
                    : say('turnChanges.undoneNothing');
                if (result.kept_folders.length) text += ` ${sayCount(say, 'turnChanges.keptFolders', result.kept_folders.length)}`;
                return text;
            }));
            setPhase('done');
            announceUndo(sessionId);
            await refresh();
        } catch (err) {
            const conflict = err instanceof api.ApiError && err.reason === 'conflict';
            setMessage(err instanceof api.ApiError ? err.detail : String(err));
            setPhase(conflict ? 'conflict' : 'idle');
        }
    }, [refresh, sessionId, t, turn]);

    if (loadError) {
        return (
            <div className="turn-changes is-error" role="note">
                <AlertCircle size={12} aria-hidden="true" />
                <span>{t('turnChanges.loadError', { error: loadError })}</span>
            </div>
        );
    }
    if (!turn || unrecorded) return null;

    const count = turn.files.length;
    const undone = Boolean(turn.restored_at);
    const groups = groupUntracked(turn.untracked, t);
    const warning = turn.incomplete ? untrackedWarning(turn.untracked, { also: count > 0 }, t) : null;
    const warningList = groups.length > 0 && (
        <ul>
            {groups.map((g) => (
                <li key={g.kind}>
                    {g.entries.length === 1 ? (
                        <span title={g.entries[0].detail || undefined}>{g.title}</span>
                    ) : (
                        <details>
                            <summary>{g.title}</summary>
                            <ul>
                                {g.entries.map((e) => (
                                    <li key={e.detail} title={e.detail || undefined}>
                                        {e.label || t('untracked.noDescription')}
                                        {e.count > 1 && ` ×${e.count}`}
                                    </li>
                                ))}
                            </ul>
                        </details>
                    )}
                </li>
            ))}
        </ul>
    );

    const total = Object.values(lineCounts).reduce<{ add: number; del: number }>(
        (sum, c) => (c ? { add: sum.add + c.add, del: sum.del + c.del } : sum), { add: 0, del: 0 },
    );
    const counted = Object.keys(lineCounts).length > 0;
    const open = (path?: string) => setReviewing(path ?? true);

    return (
        <div className="turn-changes" aria-label={t('turnChanges.label')}>
            {count > 0 && (
                <div className={`turn-card${undone ? ' is-undone' : ''}`}>
                    <div className="turn-card-head">{t.plural(undone ? 'turnChanges.changedUndone' : 'turnChanges.changed', count)}</div>
                    <ul className="turn-card-files" aria-label={t('turnChanges.files')}>
                        {turn.files.map((file, i) => {
                            if (!showAll && i >= FILES_SHOWN) return null;
                            const c = lineCounts[file.path];
                            const name = file.path.split(/[\\/]/).filter(Boolean).pop() ?? file.path;
                            const change = t(CHANGE_LABEL[file.change] ?? 'changes.edited');
                            const stat = c ? t('git.stat.label', { add: c.add, del: c.del }) : null;
                            return (
                                <li key={file.path} className={i >= FILES_SHOWN ? 'sp-appear' : undefined}>
                                    <button
                                        type="button"
                                        className={`turn-card-file is-${file.change}`}
                                        onClick={() => open(file.path)}
                                        title={visibleName(file.path)}
                                        aria-label={[t('turnChanges.fileRow', { change, name: visibleName(name) }), stat].filter(Boolean).join(', ')}
                                    >
                                        <FileGlyph path={file.path} />
                                        <bdi className="turn-card-name" dir="ltr">{visibleName(name)}</bdi>
                                        {c && (
                                            <bdi className="turn-card-stat" dir="ltr" aria-label={stat ?? undefined}>
                                                {(c.add > 0 || c.del === 0) && <span className="sp-add" aria-hidden="true">+{c.add}</span>}
                                                {c.del > 0 && <>{c.add > 0 ? ' ' : ''}<span className="git-removed" aria-hidden="true">−{c.del}</span></>}
                                            </bdi>
                                        )}
                                    </button>
                                </li>
                            );
                        })}
                    </ul>
                    {count > FILES_SHOWN && (
                        <button type="button" className="turn-card-more" aria-expanded={showAll} onClick={() => setShowAll((v) => !v)}>
                            {showAll ? t('git.pr.fewer') : t('turnChanges.showMore', { n: count - FILES_SHOWN })}
                        </button>
                    )}
                    <div className="turn-card-foot">
                        <button type="button" className="turn-card-view" onClick={() => open()}>
                            <FileDiff size={13} aria-hidden="true" /> {t('turnChanges.view')}
                        </button>
                        {counted && !undone && (
                            <bdi className="turn-card-stat" dir="ltr" role="img" aria-label={t('git.stat.label', { add: total.add, del: total.del })}>
                                <span className="sp-add" aria-hidden="true">+{total.add}</span>
                                {total.del > 0 && <>{' '}<span className="git-removed" aria-hidden="true">−{total.del}</span></>}
                            </bdi>
                        )}
                        <span className="turn-card-end">
                            {warning && !undone && (
                                <QuietNote
                                    className="turn-changes-warning"
                                    icon={<Info size={12} aria-hidden="true" />}
                                    label={t('untracked.chip', { work: describeUntracked(turn.untracked, t) })}
                                    text={warning}
                                >
                                    {warningList}
                                </QuietNote>
                            )}
                            {!undone && phase !== 'confirm' && phase !== 'conflict' && (
                                <button
                                    type="button"
                                    className="turn-card-undo"
                                    onClick={() => setPhase('confirm')}
                                    disabled={phase === 'working'}
                                    aria-label={phase === 'working' ? t('chg.undoing') : t('turnChanges.undo')}
                                    title={phase === 'working' ? t('chg.undoing') : t('turnChanges.undo')}
                                >
                                    {phase === 'working' ? <Loader2 size={13} className="spin" aria-hidden="true" /> : <Undo2 size={13} aria-hidden="true" />}{' '}
                                    {phase === 'working' ? t('chg.undoing') : t('turnChanges.confirmUndo')}
                                </button>
                            )}
                        </span>
                    </div>
                    {phase === 'confirm' && (
                        <div className="turn-changes-confirm sp-appear" role="group" aria-label={t('turnChanges.confirmLabel')}>
                            {t.plural('turnChanges.confirm', count)}
                            <button type="button" className="turn-changes-btn is-primary" onClick={() => void undo(false)}>{t('turnChanges.confirmUndo')}</button>
                            <button type="button" className="turn-changes-btn" onClick={() => setPhase('idle')}>{t('turnChanges.cancel')}</button>
                        </div>
                    )}
                </div>
            )}
            {warning && (count === 0 || undone) && (
                <div className="turn-changes-ran">
                    <QuietNote
                        className="turn-changes-warning"
                        icon={<Info size={12} aria-hidden="true" />}
                        label={t('untracked.chip', { work: describeUntracked(turn.untracked, t) })}
                        text={warning}
                    >
                        {warningList}
                    </QuietNote>
                </div>
            )}
            {message && (
                <div className={`turn-changes-message${phase === 'done' ? ' is-ok' : ' is-error'}`} role={phase === 'done' ? 'status' : 'alert'}>
                    {message}
                    {phase === 'conflict' && (
                        <span className="turn-changes-confirm">
                            <button type="button" className="turn-changes-btn is-danger" onClick={() => void undo(true)}>
                                {t('chg.undoAnyway')}
                            </button>
                            <button type="button" className="turn-changes-btn" onClick={() => { setPhase('idle'); setMessage(null); }}>{t('chg.keep')}</button>
                        </span>
                    )}
                </div>
            )}
            {reviewing && (
                <ChangesReview
                    sessionId={sessionId}
                    turn={turn}
                    initialPath={typeof reviewing === 'string' ? reviewing : undefined}
                    onClose={() => setReviewing(false)}
                />
            )}
        </div>
    );
}
