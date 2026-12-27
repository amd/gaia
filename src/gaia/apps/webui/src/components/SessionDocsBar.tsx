// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useState } from 'react';
import { AlertCircle, CheckCircle2, FileText, X } from 'lucide-react';
import { useChatStore } from '../stores/chatStore';
import * as api from '../services/api';
import { log } from '../utils/logger';
import { isIndexing } from '../utils/documentLibrary.core';
import { StatusEyes } from './StatusEyes';
import { visibleName } from './CalendarApproval';
import { middleTruncate } from '../utils/format';
import { useT } from '../i18n/useT';
import { pluralKey } from '../i18n/registry';
import { CHAT_FAILURE_TITLES, chatFailureStage, needsRetry, waitsForServerReturn } from '../utils/documentFailure';

/** What one chat searches at once: ``RAGConfig.max_indexed_files`` and ``max_total_chunks`` in ``gaia/rag/sdk.py``. */
export const SEARCHED_AT_ONCE = 100;
export const PASSAGES_AT_ONCE = 10000;

/**
 * Which limit stops the chat's index short of *docs*, walked in the order they load:
 * ``'size'`` for passages, ``'files'`` for the document count, null when all fit.
 * Mirrors ``RAGSDK.full_by``: a load past the passage limit pushes one out and stops there.
 */
export function indexLimitHit(docs: { chunk_count: number }[]): 'files' | 'size' | null {
    let held = 0;
    let passages = 0;
    for (const d of docs) {
        if (passages >= PASSAGES_AT_ONCE) return 'size';
        if (held >= SEARCHED_AT_ONCE) return 'files';
        passages += d.chunk_count;
        held += 1;
        if (passages > PASSAGES_AT_ONCE && held > 1) return 'size';
    }
    return null;
}

/** The documents indexed for this chat, shown under the header; renders nothing when there are none. */
export function SessionDocsBar({ sessionId, onDetachFailed }: {
    sessionId: string;
    /** Called with the document's name when removing it from the chat fails. */
    onDetachFailed: (name: string, err: unknown) => void;
}) {
    const session = useChatStore((s) => s.sessions.find((x) => x.id === sessionId));
    const documents = useChatStore((s) => s.documents);
    const setShowDocLibrary = useChatStore((s) => s.setShowDocLibrary);
    const updateSessionInList = useChatStore((s) => s.updateSessionInList);
    const [docsExpanded, setDocsExpanded] = useState(false);
    const t = useT();

    const sessionDocIds = new Set(session?.document_ids ?? []);
    const sessionDocs = documents.filter(d => sessionDocIds.has(d.id));

    /** Detach a document from this session via the context bar (does not delete from library). */
    const handleRemoveDocument = useCallback(async (e: React.MouseEvent, docId: string) => {
        e.stopPropagation(); // Don't trigger the context bar click
        const doc = documents.find((d) => d.id === docId);
        log.doc.info(`Detaching document from session: ${doc?.filename || docId}`);
        try {
            await api.detachDocument(sessionId, docId);
            // Read fresh state after await to avoid stale-closure bugs when
            // the user removes multiple documents in quick succession.
            const freshSession = useChatStore.getState().sessions.find(s => s.id === sessionId);
            const remaining = (freshSession?.document_ids ?? []).filter(id => id !== docId);
            updateSessionInList(sessionId, { document_ids: remaining });
            // Auto-collapse when 3 or fewer session docs remain after removal
            if (remaining.length <= 3) setDocsExpanded(false);
            log.doc.info(`Detached document from session: ${doc?.filename || docId}`);
        } catch (err) {
            log.doc.error(`Failed to detach document: ${doc?.filename || docId}`, err);
            onDetachFailed(doc?.filename ? visibleName(doc.filename) : docId, err);
        }
    }, [documents, sessionId, updateSessionInList, onDetachFailed]);

    if (sessionDocs.length === 0) return null;

    const sorted = [...sessionDocs].sort((a, b) => {
        const aTime = a.last_accessed_at || a.indexed_at || '';
        const bTime = b.last_accessed_at || b.indexed_at || '';
        return bTime.localeCompare(aTime);
    });
    const visibleDocs = docsExpanded ? sorted : sorted.slice(0, 3);
    const hiddenCount = sorted.length - 3;
    const failedDocs = sessionDocs.filter((d) => d.indexing_status === 'failed' || d.indexing_status === 'missing');
    const failedCount = failedDocs.length;
    // A file that failed only because the model server was down isn't unreadable.
    const serverWaitCount = failedDocs.filter((d) => waitsForServerReturn(d.error_kind)).length;
    const retryCount = failedDocs.filter((d) => needsRetry(d.error_kind)).length;
    const unreadableCount = failedCount - serverWaitCount - retryCount;
    const indexing = sessionDocs.some((d) => isIndexing(d.indexing_status));
    const cancelled = sessionDocs.some((d) => d.indexing_status === 'cancelled');
    const ready = sessionDocs.filter((d) => !d.indexing_status || d.indexing_status === 'complete');
    const readableCount = ready.length;
    const byId = new Map(ready.map((d) => [d.id, d]));
    const loadOrder = (session?.document_ids ?? []).flatMap((id) => {
        const d = byId.get(id);
        return d ? [d] : [];
    });
    const limitHit = indexLimitHit(loadOrder);
    const label = t.compose((say) => [
        readableCount > 0 ? say(pluralKey('docsBar.count', readableCount), { n: readableCount }) : null,
        indexing ? say('docs.indexingLabel') : null,
        cancelled ? say('docs.cancelled') : null,
        unreadableCount > 0 ? say(pluralKey('docsBar.failed', unreadableCount), { n: unreadableCount }) : null,
        serverWaitCount > 0 ? say(pluralKey('docsBar.serverWaiting', serverWaitCount), { n: serverWaitCount }) : null,
        retryCount > 0 ? say(pluralKey('docsBar.needsRetry', retryCount), { n: retryCount }) : null,
    ].filter(Boolean).join(' · '));
    return (
        <div
            className={`doc-context-bar${docsExpanded ? ' doc-context-expanded' : ''}`}
            aria-label={readableCount < sessionDocs.length ? label : t.plural('docsBar.aria', readableCount)}
        >
            {failedCount > 0 || cancelled
                ? <AlertCircle size={12} className="doc-context-icon doc-context-icon-failed" aria-hidden="true" />
                : indexing ? <StatusEyes act="read" />
                : <CheckCircle2 size={12} className="doc-context-icon" aria-hidden="true" />}
            <button type="button" className="doc-context-label" aria-live="polite" onClick={() => setShowDocLibrary(true)} title={t('docsBar.manage')}>
                {label}
            </button>
            <div className={`doc-context-pills${docsExpanded ? ' doc-context-pills-expanded' : ''}`}>
                {visibleDocs.map((d) => {
                    const failed = d.indexing_status === 'failed' || d.indexing_status === 'missing';
                    const name = visibleName(d.filename);
                    const title = failed ? t(CHAT_FAILURE_TITLES[chatFailureStage(d.error_kind)], { name })
                        : isIndexing(d.indexing_status) ? t('docs.indexingFile', { name })
                        : d.indexing_status === 'cancelled' ? t('docs.cancelled')
                        : visibleName(d.filepath || d.filename);
                    return (
                    <span
                        key={d.id}
                        className={`doc-pill${failed ? ' doc-pill-failed' : ''}`}
                        title={title}
                    >
                        {failed
                            ? <AlertCircle size={9} className="doc-pill-icon" aria-hidden="true" />
                            : <FileText size={9} className="doc-pill-icon" aria-hidden="true" />}
                        <span className="doc-pill-name" dir="ltr">{middleTruncate(name, 24)}</span>
                        <button
                            className="doc-pill-remove"
                            onClick={(e) => handleRemoveDocument(e, d.id)}
                            aria-label={t('docsBar.remove', { name })}
                        >
                            <X size={10} />
                        </button>
                    </span>
                    );
                })}
                {!docsExpanded && hiddenCount > 0 && (
                    <button className="doc-pill-more" onClick={(e) => { e.stopPropagation(); setDocsExpanded(true); }}>
                        {t('docsBar.more', { n: hiddenCount })}
                    </button>
                )}
            </div>
            {docsExpanded && hiddenCount > 0 && (
                <button className="doc-pill-collapse" onClick={(e) => { e.stopPropagation(); setDocsExpanded(false); }}>
                    {t('docsBar.less')}
                </button>
            )}
            {limitHit && (
                <p className="doc-context-past-cap" role="status">
                    <AlertCircle size={12} className="doc-context-icon doc-context-icon-warn" aria-hidden="true" />
                    <span className="doc-context-past-cap-text">
                        {limitHit === 'size'
                            ? t('docsBar.pastSize', { passages: PASSAGES_AT_ONCE.toLocaleString(), n: readableCount })
                            : t('docsBar.pastCap', { limit: SEARCHED_AT_ONCE, n: readableCount })}
                    </span>
                </p>
            )}
        </div>
    );
}
