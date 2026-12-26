// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useState } from 'react';
import { AlertTriangle, FileDiff as FileDiffIcon, Info, Undo2 } from 'lucide-react';
import * as api from '../services/api';
import { useTurnChanges } from '../hooks/useTurnChanges';
import { pluralKey, type PluralKey, type Say } from '../i18n/registry';
import { useT } from '../i18n/useT';
import { announceUndo } from '../utils/undoEvents';
import { describeUntracked, groupUntracked, untrackedWarning } from '../utils/untrackedWork';
import { visibleName } from './CalendarApproval';
import { ChangesReview } from './ChangesReview';
import { QuietNote } from './QuietNote';
import './TurnChanges.css';

const sayCount = (say: Say, base: PluralKey, n: number) => say(pluralKey(base, n), { n });

type Phase = 'idle' | 'confirm' | 'working' | 'conflict' | 'done';

interface TurnChangesProps {
    sessionId: string;
    messageId: number;
}

/** "Undo this turn" and "Review changes" under an answer whose turn changed files. */
export function TurnChanges({ sessionId, messageId }: TurnChangesProps) {
    const t = useT();
    const { turn, error: loadError, refresh } = useTurnChanges(sessionId, messageId);
    // Older sessions may have no snapshot, even when a file was written.
    const unrecorded = !turn || (turn.files.length === 0 && !turn.incomplete);
    const [phase, setPhase] = useState<Phase>('idle');
    const [message, setMessage] = useState<string | null>(null);
    const [reviewing, setReviewing] = useState(false);
    const [originals, setOriginals] = useState<string[]>([]);

    const undo = useCallback(async (force: boolean) => {
        if (!turn) return;
        setPhase('working');
        setMessage(null);
        try {
            const result = await api.undoTurn(sessionId, turn.turn_id, force, originals);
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
    }, [originals, refresh, sessionId, t, turn]);

    if (loadError) {
        return (
            <div className="turn-changes is-error" role="note">
                <AlertTriangle size={12} aria-hidden="true" />
                <span>{t('turnChanges.loadError', { error: loadError })}</span>
            </div>
        );
    }
    if (!turn || unrecorded) return null;

    const count = turn.files.length;
    const choices = turn.files.filter((file) => file.turn_start);
    const undone = Boolean(turn.restored_at);
    const groups = groupUntracked(turn.untracked, t);

    return (
        <div className="turn-changes" aria-label={t('turnChanges.label')}>
            {(count > 0 || turn.incomplete) && (
                <div className="turn-changes-row">
                    {count > 0 && (
                        <>
                            <span className="turn-changes-summary">
                                {t.plural(undone ? 'turnChanges.changedUndone' : 'turnChanges.changed', count)}
                            </span>
                            <button type="button" className="turn-changes-btn" onClick={() => setReviewing(true)}>
                                <FileDiffIcon size={12} aria-hidden="true" /> {t('chg.review')}
                            </button>
                            {!undone && phase !== 'confirm' && phase !== 'conflict' && (
                                <button
                                    type="button"
                                    className="turn-changes-btn"
                                    onClick={() => { setOriginals([]); setPhase('confirm'); }}
                                    disabled={phase === 'working'}
                                >
                                    <Undo2 size={12} aria-hidden="true" /> {phase === 'working' ? t('chg.undoing') : t('turnChanges.undo')}
                                </button>
                            )}
                            {phase === 'confirm' && (
                                <span className="turn-changes-confirm" role="group" aria-label={t('turnChanges.confirmLabel')}>
                                    {choices.length ? (
                                        <span className="turn-changes-versions">
                                            {t('turnChanges.versions')}
                                            {choices.map(({ path, turn_start }) => (
                                                <label key={path}>
                                                    <input
                                                        type="checkbox"
                                                        checked={originals.includes(path)}
                                                        onChange={(event) => {
                                                            const checked = event.currentTarget.checked;
                                                            setOriginals((prev) => checked
                                                                ? [...prev, path] : prev.filter((p) => p !== path));
                                                        }}
                                                    />
                                                    <span>
                                                        {turn_start === 'remove' ? t('turnChanges.removeNew') : t('turnChanges.restoreOriginal')}
                                                        <bdi dir="ltr">{visibleName(path)}</bdi>
                                                    </span>
                                                </label>
                                            ))}
                                        </span>
                                    ) : t.plural('turnChanges.confirm', count)}
                                    <button type="button" className="turn-changes-btn is-primary" onClick={() => void undo(false)}>{t('turnChanges.confirmUndo')}</button>
                                    <button type="button" className="turn-changes-btn" onClick={() => setPhase('idle')}>{t('turnChanges.cancel')}</button>
                                </span>
                            )}
                        </>
                    )}
                    {turn.incomplete && (
                        <QuietNote
                            className="turn-changes-warning"
                            icon={<Info size={12} aria-hidden="true" />}
                            label={t('untracked.chip', { work: describeUntracked(turn.untracked, t) })}
                            text={untrackedWarning(turn.untracked, { also: count > 0 }, t)}
                        >
                            {groups.length > 0 && (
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
                            )}
                        </QuietNote>
                    )}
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
                <ChangesReview sessionId={sessionId} turn={turn} onClose={() => setReviewing(false)} />
            )}
        </div>
    );
}
