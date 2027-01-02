// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Documents joining a chat: ones the agent indexed during a turn (the `done`
 * event's `documents_added`) and files dropped onto the chat view. Either way
 * the document lands in the library and is attached to the chat.
 */

import * as api from '../services/api';
import { startDocumentRead, useChatStore } from '../stores/chatStore';
import type { Translate } from '../i18n/useT';
import type { Document } from '../types';
import { visibleName } from './calendarApproval.core';
import { DISK_FULL } from './diskFull.core';
import { chatFailureStage } from './documentFailure';
import { INDEX_POLL_MS, isIndexing } from './documentLibrary.core';
import { log } from './logger';
import { setVisibleInterval } from './visibleInterval';
import { requestErrorParam } from './requestErrors';

// Closing Documents commits its deletion, but the next upload can start in another view.
const removals = new Set<Promise<void>>();

export async function trackDocumentRemoval(removal: Promise<void>): Promise<void> {
    removals.add(removal);
    try {
        await removal;
    } finally {
        removals.delete(removal);
    }
}

export async function uploadAfterRemovals(upload: () => Promise<Document>): Promise<Document> {
    if (removals.size) await Promise.all(removals);
    return upload();
}

/** Attach *ids* to the chat's entry in the session list, without repeats. */
function attachInList(sessionId: string, ids: string[]): void {
    const store = useChatStore.getState();
    const existing = store.sessions.find((s) => s.id === sessionId)?.document_ids ?? [];
    const fresh = ids.filter((id) => !existing.includes(id));
    if (fresh.length > 0) store.updateSessionInList(sessionId, { document_ids: [...existing, ...fresh] });
}

/**
 * Poll active rows, then refresh the list once for the outcome (including
 * error_kind). Documents owns this while open. Otherwise the chat still needs
 * to learn about a late failure or a file waiting for the model server.
 */
export function watchIndexingDocuments(options: {
    include: (doc: Document) => boolean;
    listWhilePending?: boolean;
    onTick?: () => void;
    onProgress?: (id: string, progress: api.IndexProgress | null) => void;
}): () => void {
    let polling = false;
    let stopped = false;
    const stop = setVisibleInterval(async () => {
        options.onTick?.();
        if (polling) return;
        polling = true;
        try {
            const { documents, setDocuments } = useChatStore.getState();
            const refresh = async () => {
                const read = startDocumentRead();
                const data = await api.listDocuments();
                // A newer upload, removal or retry wins over an old poll.
                if (!stopped && useChatStore.getState().documents === documents) setDocuments(data.documents || [], read);
            };
            // A folder queues all its files at once. One list request covers
            // the entire queue and any individual uploads alongside it.
            if (options.listWhilePending && documents.some((d) => d.indexing_status === 'pending' && options.include(d))) {
                await refresh();
                return;
            }
            for (const doc of documents) {
                if (!options.include(doc)) continue;
                try {
                    const status = await api.getDocumentStatus(doc.id);
                    if (stopped) return;
                    options.onProgress?.(doc.id, status.progress);
                    if (isIndexing(status.indexing_status)) continue;
                } catch (err) {
                    // A removed row also needs a refresh. Retry a transient failure next tick.
                    if ((err as { httpStatus?: number } | null)?.httpStatus !== 404) {
                        log.doc.warn('Indexing status unavailable for ' + doc.filename, err);
                        continue;
                    }
                }
                await refresh();
                break;
            }
        } catch (err) {
            log.doc.warn('Could not refresh the document list after indexing', err);
        } finally {
            polling = false;
        }
    }, INDEX_POLL_MS);
    return () => {
        stopped = true;
        stop();
    };
}

export interface AttachFailure {
    id: string;
    error: unknown;
}

/** Attach *ids* to a chat, on the server and in its list entry; returns the ones that couldn't be. */
export async function attachDocuments(sessionId: string, ids: string[]): Promise<AttachFailure[]> {
    const attached: string[] = [];
    const failures: AttachFailure[] = [];
    for (const id of new Set(ids)) {
        try {
            await api.attachDocument(sessionId, id);
            attached.push(id);
        } catch (error) {
            log.doc.warn(`Could not attach document ${id} to session ${sessionId}`, error);
            failures.push({ id, error });
        }
    }
    attachInList(sessionId, attached);
    return failures;
}

/** "Couldn't attach notes.txt (+2 more) to {chat}: why", for one or more failures. */
export function attachFailureText(t: Translate, failures: AttachFailure[], nameOf: (id: string) => string, chat: string): string {
    const first = visibleName(nameOf(failures[0].id));
    const name = failures.length > 1 ? t('fileBrowser.scopeMore', { first, n: failures.length - 1 }) : first;
    return t('docs.attachFailed', { name, chat, error: requestErrorParam(failures[0].error) });
}

/** Show library documents the backend already attached to the chat. */
export function showAddedDocuments(sessionId: string, added: Document[]): void {
    if (added.length === 0) return;
    const store = useChatStore.getState();
    const addedIds = new Set(added.map((d) => d.id));
    store.setDocuments([...added, ...store.documents.filter((d) => !addedIds.has(d.id))]);
    attachInList(sessionId, added.map((d) => d.id));
}

/**
 * A dropped file that didn't make it: not uploaded, uploaded but unreadable,
 * uploaded without a working search model, or not attached.
 */
export interface DropFailure {
    name: string;
    stage: 'upload' | ReturnType<typeof chatFailureStage> | 'attach';
    error: unknown;
}

/**
 * Upload dropped files, attach each to the chat, then reload the library list
 * (the document bar lists only documents the store knows about).
 *
 * Uploads the blob rather than relying on File.path, which browsers leave
 * undefined and Electron 32+ removed. The Document Library is not opened, so a
 * drop doesn't interrupt the chat; it still shows a large file's progress (#728).
 * Returns the files that failed, for the chat to show.
 */
export async function addDroppedFiles(sessionId: string | null, files: File[]): Promise<DropFailure[]> {
    const failures: DropFailure[] = [];
    for (const file of files) {
        log.doc.info(`Dropped on chat view: ${file.name}`);
        try {
            const doc = await uploadAfterRemovals(() => api.uploadDocumentBlob(file));
            if (doc?.indexing_status === 'failed') {
                // Attaching it would promise the chat a file it can't search.
                const stage = doc.error_kind === DISK_FULL ? 'upload' : chatFailureStage(doc.error_kind);
                log.doc.warn(`"${file.name}" couldn't be added (${doc.error_kind ?? 'unreadable'}); not attaching it`);
                failures.push({ name: file.name, stage, error: doc.last_error ?? null });
            } else if (sessionId && doc?.id) {
                const [notAttached] = await attachDocuments(sessionId, [doc.id]);
                if (notAttached) {
                    failures.push({ name: file.name, stage: 'attach', error: notAttached.error });
                } else if (doc.indexing_status === 'indexing') {
                    // Show progress even if the next file in this drop takes a while.
                    showAddedDocuments(sessionId, [doc]);
                }
            }
        } catch (err) {
            log.doc.error(`Upload failed: ${file.name}`, err);
            failures.push({ name: file.name, stage: 'upload', error: err });
        }
    }
    try {
        const read = startDocumentRead();
        const data = await api.listDocuments();
        useChatStore.getState().setDocuments(data.documents || [], read);
    } catch (err) {
        log.doc.error('Could not refresh the document list after a drop', err);
    }
    return failures;
}
