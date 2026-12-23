// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Documents joining a chat: ones the agent indexed during a turn (the `done`
 * event's `documents_added`) and files dropped onto the chat view. Either way
 * the document lands in the library and is attached to the chat.
 */

import * as api from '../services/api';
import { useChatStore } from '../stores/chatStore';
import type { Translate } from '../i18n/useT';
import type { Document } from '../types';
import { visibleName } from './calendarApproval.core';
import { DISK_FULL } from './diskFull.core';
import { needsRetry, waitsForServerReturn } from './documentFailure';
import { log } from './logger';
import { requestErrorParam } from './requestErrors';

/** Attach *ids* to the chat's entry in the session list, without repeats. */
function attachInList(sessionId: string, ids: string[]): void {
    const store = useChatStore.getState();
    const existing = store.sessions.find((s) => s.id === sessionId)?.document_ids ?? [];
    const fresh = ids.filter((id) => !existing.includes(id));
    if (fresh.length > 0) store.updateSessionInList(sessionId, { document_ids: [...existing, ...fresh] });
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
 * uploaded while the model server was down or busy, or not attached.
 */
export interface DropFailure {
    name: string;
    stage: 'upload' | 'unreadable' | 'server' | 'busy' | 'attach';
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
            const doc = await api.uploadDocumentBlob(file);
            if (doc?.indexing_status === 'failed') {
                // Attaching it would promise the chat a file it can't search.
                const stage = doc.error_kind === DISK_FULL ? 'upload'
                    : waitsForServerReturn(doc.error_kind) ? 'server'
                    : needsRetry(doc.error_kind) ? 'busy' : 'unreadable';
                log.doc.warn(`"${file.name}" couldn't be added (${doc.error_kind ?? 'unreadable'}); not attaching it`);
                failures.push({ name: file.name, stage, error: doc.last_error ?? null });
            } else if (sessionId && doc?.id) {
                const [notAttached] = await attachDocuments(sessionId, [doc.id]);
                if (notAttached) failures.push({ name: file.name, stage: 'attach', error: notAttached.error });
            }
        } catch (err) {
            log.doc.error(`Upload failed: ${file.name}`, err);
            failures.push({ name: file.name, stage: 'upload', error: err });
        }
    }
    try {
        const data = await api.listDocuments();
        useChatStore.getState().setDocuments(data.documents || []);
    } catch (err) {
        log.doc.error('Could not refresh the document list after a drop', err);
    }
    return failures;
}
