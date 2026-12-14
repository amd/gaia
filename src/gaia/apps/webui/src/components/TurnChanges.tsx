// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useState } from 'react';
import { AlertTriangle, FileDiff as FileDiffIcon, Undo2 } from 'lucide-react';
import * as api from '../services/api';
import { useTurnChanges } from '../hooks/useTurnChanges';
import { useSessionProgram } from '../hooks/useSessionProgram';
import { useT } from '../i18n/useT';
import { announceUndo } from '../utils/undoEvents';
import { undoneText } from '../utils/undoneText';
import { describeUntracked, groupUntracked, untrackedWarning } from '../utils/untrackedWork';
import { ChangesReview } from './ChangesReview';
import { QuietNote } from './QuietNote';
import './TurnChanges.css';

type Phase = 'idle' | 'confirm' | 'working' | 'conflict' | 'done';

interface TurnChangesProps {
    sessionId: string;
    messageId: number;
    /** The turn ran a tool that writes files or runs commands. */
    ranChangingTool?: boolean;
    /** The flagship program recorded on this message (`gaiapy` or `gaiacpp`), if known. */
    agentProgram?: string;
}

/** "Undo this turn" and "Review changes" under an answer whose turn changed files. */
export function TurnChanges({ sessionId, messageId, ranChangingTool = false, agentProgram }: TurnChangesProps) {
    const t = useT();
    const { turn, error: loadError, checked, refresh } = useTurnChanges(sessionId, messageId);
    const unrecorded = !turn || (turn.files.length === 0 && !turn.incomplete);
    const knownProgram = agentProgram === 'gaiacpp' || agentProgram === 'gaiapy' ? agentProgram : null;
    // gaiacpp keeps no record of a turn's file changes, so Undo has nothing to work from.
    const queriedProgram = useSessionProgram(
        sessionId,
        checked && !loadError && unrecorded && ranChangingTool && knownProgram === null,
    );
    const program = knownProgram ?? queriedProgram;
    const [phase, setPhase] = useState<Phase>('idle');
    const [message, setMessage] = useState<{ text: string; detail?: string } | null>(null);
    const [reviewing, setReviewing] = useState(false);

    const undo = useCallback(async (force: boolean) => {
        if (!turn) return;
        setPhase('working');
        setMessage(null);
        try {
            const result = await api.undoTurn(sessionId, turn.turn_id, force);
            setMessage({ text: undoneText(result, t) });
            setPhase('done');
            announceUndo(sessionId);
            await refresh();
        } catch (err) {
            const conflict = err instanceof api.ApiError && err.reason === 'conflict';
            setMessage({
                text: t(conflict ? 'mobileApp.changes.undoTurnConflict' : 'turnChanges.undoFailed'),
                detail: err instanceof api.ApiError ? err.detail : String(err),
            });
            setPhase(conflict ? 'conflict' : 'idle');
        }
    }, [refresh, sessionId, t, turn]);

    if (loadError) {
        return (
            <div className="turn-changes is-error" role="note">
                <AlertTriangle size={12} aria-hidden="true" />
                <span>{t('turnChanges.loadError', { error: loadError })}</span>
            </div>
        );
    }
    if (!turn || unrecorded) {
        if (!ranChangingTool || program !== 'gaiacpp') return null;
        return (
            <div className="turn-changes is-unavailable">
                <QuietNote
                    icon={<Undo2 size={12} aria-hidden="true" />}
                    label={t('turnChanges.nativeNoUndoShort')}
                    text={t('turnChanges.nativeNoUndo', { name: 'gaiacpp' })}
                />
            </div>
        );
    }

    const count = turn.files.length;
    const undone = Boolean(turn.restored_at);
    const groups = groupUntracked(turn.untracked, t);

    return (
        <div className="turn-changes" aria-label={t('turnChanges.region')}>
            {(count > 0 || turn.incomplete) && (
                <div className="turn-changes-row">
                    {count > 0 && (
                        <>
                            <span className="turn-changes-summary">
                                {t.plural('mobileApp.changes.summary', count)}
                                {undone && ` · ${t('mobileApp.changes.undone')}`}
                            </span>
                            <button type="button" className="turn-changes-btn" onClick={() => setReviewing(true)}>
                                <FileDiffIcon size={12} aria-hidden="true" /> {t('chg.review')}
                            </button>
                            {!undone && phase !== 'confirm' && phase !== 'conflict' && (
                                <button
                                    type="button"
                                    className="turn-changes-btn"
                                    onClick={() => setPhase('confirm')}
                                    disabled={phase === 'working'}
                                >
                                    <Undo2 size={12} aria-hidden="true" /> {phase === 'working' ? t('chg.undoing') : t('mobileApp.changes.undo')}
                                </button>
                            )}
                            {phase === 'confirm' && (
                                <span className="turn-changes-confirm" role="group" aria-label={t('turnChanges.confirmLabel')}>
                                    {t.plural('mobileApp.changes.confirm', count)}
                                    <button type="button" className="turn-changes-btn is-primary" onClick={() => void undo(false)}>{t('mobileApp.changes.confirmYes')}</button>
                                    <button type="button" className="turn-changes-btn" onClick={() => setPhase('idle')}>{t('mobileApp.changes.cancel')}</button>
                                </span>
                            )}
                        </>
                    )}
                    {turn.incomplete && (
                        <QuietNote
                            className="turn-changes-warning is-warning"
                            icon={<AlertTriangle size={12} aria-hidden="true" />}
                            label={t('untracked.chip', { work: describeUntracked(turn.untracked, t) })}
                            text={untrackedWarning(turn.untracked, { also: count > 0 }, t)}
                        >
                            {groups.length > 0 && (
                                <ul>
                                    {groups.map((g) => (
                                        <li key={g.kind}>
                                            {g.entries.length === 1 ? (
                                                <span title={g.entries[0].detail || undefined}>
                                                    {g.heading}
                                                    {g.entries[0].label && <> <bdi dir="ltr" className="turn-changes-detail">{g.entries[0].label}</bdi></>}
                                                </span>
                                            ) : (
                                                <details>
                                                    <summary>{g.title}</summary>
                                                    <ul>
                                                        {g.entries.map((e) => (
                                                            <li key={e.detail} title={e.detail || undefined}>
                                                                {e.label
                                                                    ? <bdi dir="ltr">{e.count > 1 ? `${e.label} ×${e.count}` : e.label}</bdi>
                                                                    : t('untracked.noDescription')}
                                                                {!e.label && e.count > 1 && ` ×${e.count}`}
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
                    {message.text}
                    {phase === 'conflict' && (
                        <span className="turn-changes-confirm">
                            <button type="button" className="turn-changes-btn is-danger" onClick={() => void undo(true)}>
                                {t('chg.undoAnyway')}
                            </button>
                            <button type="button" className="turn-changes-btn" onClick={() => { setPhase('idle'); setMessage(null); }}>{t('chg.keep')}</button>
                        </span>
                    )}
                    {message.detail && (
                        <details className="turn-changes-details">
                            <summary>{t('failedTurn.details')}</summary>
                            <bdi dir="ltr" className="turn-changes-detail">{message.detail}</bdi>
                        </details>
                    )}
                </div>
            )}
            {reviewing && (
                <ChangesReview sessionId={sessionId} turn={turn} onClose={() => setReviewing(false)} />
            )}
        </div>
    );
}
