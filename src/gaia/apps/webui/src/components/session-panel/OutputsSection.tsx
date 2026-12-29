// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Outputs (#5277): everything this chat produced, newest first, each tied to its turn. */

import { useCallback, useEffect, useState } from 'react';
import {
    Brain, CalendarClock, CornerDownRight, FileOutput, FileText, FolderOpen, Image as ImageIcon, Library, Music, PanelRight,
} from 'lucide-react';
import * as api from '../../services/api';
import { expectShape } from '../../utils/responseShape';
import { requestErrorParam, requestErrorText } from '../../utils/requestErrors';
import { log } from '../../utils/logger';
import { useTurnEnd } from '../../hooks/useTurnEnd';
import { useUndoEvents } from '../../utils/undoEvents';
import { PanelSection } from './PanelSection';
import { useLatestRead } from '../../hooks/useLatestRead';
import type { TurnSummaryFile } from '../../types/api.gen';
import type { ChatFileChange, OutputItem, OutputKind } from '../../types/sessionPanel';
import { fileKey } from './sessionFocus';
import { ChangeDetails } from './ChangesSection';
import { ref, type MessageKey, type Param, type Params } from '../../i18n/registry';
import { dateLocale, tEn, useT, type Translate } from '../../i18n/useT';
import { visibleName } from '../CalendarApproval';
import { isDocumentPath, useArtifactStore } from '../../stores/artifactStore';

/** Rows shown before "Show more". */
export const OUTPUTS_SHOWN = 5;

const KIND: Record<OutputKind, { label: MessageKey; Icon: typeof FileText }> = {
    file: { label: 'out.kind.file', Icon: FileText },
    export: { label: 'out.kind.export', Icon: FileOutput },
    image: { label: 'out.kind.image', Icon: ImageIcon },
    audio: { label: 'out.kind.audio', Icon: Music },
    document: { label: 'out.kind.document', Icon: Library },
    memory: { label: 'out.kind.memory', Icon: Brain },
    schedule: { label: 'out.kind.schedule', Icon: CalendarClock },
};

const CHANGE_LABEL = { created: 'out.change.created', edited: 'out.change.edited', deleted: 'out.change.deleted' } as const;

/** "3 min ago", from a UTC `YYYY-MM-DD HH:MM:SS`. */
export function whenText(utc: string | null, now = Date.now(), t: Translate = tEn): string {
    const when = whenMessage(utc, now, dateLocale(t));
    return when == null ? '' : typeof when === 'string' ? when : t(when.key, when.params);
}

/** "3 min ago" as a message, a plain date once older than a day, or null. */
function whenMessage(utc: string | null, now: number, locale: string | undefined): { key: MessageKey; params?: Params } | string | null {
    if (!utc) return null;
    const at = Date.parse(`${utc.replace(' ', 'T')}Z`);
    if (Number.isNaN(at)) return null;
    const s = Math.max(0, Math.round((now - at) / 1000));
    if (s < 60) return { key: 'out.justNow' };
    if (s < 3600) return { key: 'out.minAgo', params: { n: Math.floor(s / 60) } };
    if (s < 86400) return { key: 'out.hAgo', params: { n: Math.floor(s / 3600) } };
    return new Date(at).toLocaleDateString(locale, { month: 'short', day: 'numeric' });
}

function stateKey(item: OutputItem): MessageKey | null {
    if (item.state === 'undone') return 'out.undone';
    if (item.state === 'gone') return 'sp.gone';
    return null;
}

/** How often listed files are re-checked, so a later delete or edit shows up. */
export const FILE_RECHECK_MS = 4000;

interface FileState {
    exists?: boolean | null;
    mtime?: number | null;
}

/** The current state of *paths*, re-read on show, on focus, and every few seconds. */
function useFileStatus(files: TurnSummaryFile[]) {
    const [status, setStatus] = useState<Map<string, FileState>>(() => new Map());
    const [error, setError] = useState<string | null>(null);
    useEffect(() => {
        if (!files.length) return;
        const paths = files.map((file) => file.path);
        let cancelled = false;
        const check = () => {
            if (document.visibilityState === 'hidden') return;
            api.getFileStatus(paths).then(
                (res) => {
                    if (cancelled) return;
                    setStatus(new Map(res.files.map((f) => [f.path, f])));
                    setError(null);
                },
                (err) => {
                    if (cancelled) return;
                    log.ui.warn('Could not re-check the files this turn wrote', err);
                    setError(requestErrorText(err));
                },
            );
        };
        check();
        const timer = window.setInterval(check, FILE_RECHECK_MS);
        window.addEventListener('focus', check);
        return () => {
            cancelled = true;
            window.clearInterval(timer);
            window.removeEventListener('focus', check);
        };
    }, [files]);
    return { status, error: files.length ? error : null };
}

export function useOutputs(sessionId: string, busy: boolean) {
    const [items, setItems] = useState<OutputItem[] | null>(null);
    const [error, setError] = useState<Param | null>(null);

    const begin = useLatestRead();
    const load = useCallback(() => {
        const lands = begin();
        Promise.resolve()
            .then(() => api.getOutputs(sessionId))
            .then((res) => {
                if (!lands()) return;
                setItems(expectShape(res, (r) => Array.isArray(r.items), 'list of outputs').items);
                setError(null);
            })
            .catch((err) => {
                if (!lands()) return;
                log.ui.warn(`Could not list what session=${sessionId} produced`, err);
                setError(requestErrorParam(err));
            });
    }, [begin, sessionId]);
    useEffect(() => { load(); }, [load]);
    useTurnEnd(busy, load);
    // Undo elsewhere (an answer's row, Undo all) changes what is on disk.
    useUndoEvents(sessionId, load);

    return { items, error };
}

interface OutputsSectionProps {
    sessionId: string;
    outputs: ReturnType<typeof useOutputs>;
    changes?: ReadonlyMap<string, ChatFileChange>;
    latestFiles?: TurnSummaryFile[];
    latestMessageId?: number;
    onJumpToMessage: (messageId: number) => boolean;
}

/** Shown once the chat has made something; an empty list is no section at all. */
export function OutputsSection(props: OutputsSectionProps) {
    const t = useT();
    const { items, error } = props.outputs;
    if (!error && (!items || items.length === 0)) return null;
    return (
        <PanelSection id="outputs" title={t('out.title')} summary={items && items.length > 0 ? String(items.length) : null}>
            {error
                ? <p className="sp-error">{t('out.listError', { error })}</p>
                : <OutputsList {...props} />}
        </PanelSection>
    );
}

function OutputsList({ sessionId, outputs, changes, latestFiles = [], latestMessageId, onJumpToMessage }: OutputsSectionProps) {
    const items = outputs.items ?? [];
    const latest = new Map(latestFiles.map((f) => [fileKey(f.path), f]));
    const { status, error: checkError } = useFileStatus(latestFiles);
    const t = useT();
    const [actionError, setActionError] = useState<string | null>(null);
    const [all, setAll] = useState(false);

    const act = (op: Promise<unknown>, name: string) => {
        setActionError(null);
        op.catch((err) => setActionError(t('sp.couldntOpen', { name, error: requestErrorParam(err) })));
    };

    const shown = all ? items : items.slice(0, OUTPUTS_SHOWN);
    const listLabel = items.some((item) => item.observed_only) ? t('out.observedList') : t('out.listLabel');
    return (
        <>
            <ul className="sp-list" aria-label={listLabel}>
                {shown.map((item) => {
                    const { label, Icon } = KIND[item.kind];
                    const key = item.path && fileKey(item.path);
                    const change = key && !item.observed_only ? changes?.get(key) : undefined;
                    const file = key ? latest.get(key) : undefined;
                    const now = file && status.get(file.path);
                    const gone = now?.exists === false && item.change !== 'deleted';
                    const changedSince = item.message_id === latestMessageId
                        && now?.exists && typeof now.mtime === 'number'
                        && typeof file?.mtime === 'number' && now.mtime !== file.mtime;
                    const state = stateKey(item) ?? (gone ? 'sp.gone' : null);
                    const canOpen = !state && item.change !== 'deleted';
                    const changed = item.change && item.kind !== 'document' ? CHANGE_LABEL[item.change] : undefined;
                    const when = whenMessage(item.created_at, Date.now(), dateLocale(t));
                    // A picture's or track's prompt, or the document read aloud; other kinds' details are internal.
                    const madeFrom = (item.kind === 'image' || item.kind === 'audio') && item.detail ? item.detail : null;
                    // One line per language, bracketed once: kind, time, state.
                    const meta = t.compose((say) => [
                        changed ? say('out.kindChanged', { kind: ref(label), change: ref(changed) }) : say(label),
                        when == null ? '' : typeof when === 'string' ? when : say(when.key, when.params),
                        state ? say(state) : '',
                        !state && changedSince && !change?.changed_since ? say('rail.changedSince') : '',
                    ].filter(Boolean).join(' · '));
                    return (
                        <li key={item.id} className={`sp-output${state ? ' is-inactive' : ''}`}>
                            <Icon size={13} className="sp-item-icon" aria-hidden="true" />
                            <div className="sp-item-text">
                                <span className="sp-item-name" dir="ltr" title={visibleName(item.path ?? item.name)}>{visibleName(item.name)}</span>
                                {madeFrom && <span className="sp-item-detail" dir="auto" title={madeFrom}>{madeFrom}</span>}
                                <span className="sp-meta">
                                    {meta}
                                </span>
                                {item.observed_only && <span className="sp-meta">{t('out.observed')}</span>}
                                {change && <ChangeDetails file={change} showLabel={!changed || change.change !== item.change} />}
                                <span className="sp-item-actions">
                                    {item.message_id != null && (
                                        <button
                                            type="button"
                                            className="sp-action"
                                            onClick={() => {
                                                if (!onJumpToMessage(item.message_id as number)) {
                                                    setActionError(t('out.notLoaded'));
                                                }
                                            }}
                                            aria-label={t(item.observed_only ? 'out.goToObserved' : 'out.goToAria', { name: visibleName(item.name) })}
                                        >
                                            <CornerDownRight size={11} aria-hidden="true" /> {t('sp.goToTurn')}
                                        </button>
                                    )}
                                    {canOpen && !item.observed_only && item.kind === 'file' && isDocumentPath(item.path) && (
                                        <button type="button" className="sp-action" onClick={() => useArtifactStore.getState().show(sessionId, item.path as string)}>
                                            <PanelRight size={11} aria-hidden="true" /> {t('docPane.openHere')}
                                        </button>
                                    )}
                                    {canOpen && item.openable && item.path && (
                                        <button type="button" className="sp-action" onClick={() => act(api.openFileInApp(item.path as string, sessionId), visibleName(item.name))}>
                                            {t('sp.open')}
                                        </button>
                                    )}
                                    {!state && item.revealable && item.path && (
                                        <button type="button" className="sp-action" onClick={() => act(api.openFileOrFolder(item.path as string, true, sessionId), visibleName(item.name))}>
                                            <FolderOpen size={11} aria-hidden="true" /> {t('sp.showInFolder')}
                                        </button>
                                    )}
                                </span>
                            </div>
                        </li>
                    );
                })}
            </ul>
            {items.length > OUTPUTS_SHOWN && (
                <button type="button" className="link-btn sp-more" onClick={() => setAll((v) => !v)}>
                    {all ? t('out.fewer') : t('out.more', { n: items.length - OUTPUTS_SHOWN })}
                </button>
            )}
            {actionError && <p className="sp-error" role="alert">{actionError}</p>}
            {checkError && <p className="sp-error">{t('rail.checkFailed', { error: checkError })}</p>}
        </>
    );
}
