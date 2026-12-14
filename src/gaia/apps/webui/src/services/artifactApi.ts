// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The document pane: list, read, save and watch the documents a chat wrote. */

import type { DocumentContent, DocumentEvent, DocumentList, DocumentSaved, PageData } from '../types/artifact';
import { getApiBase } from '../utils/apiBase';
import { log } from '../utils/logger';
import { apiFetch } from './api';

const base = (sessionId: string) => `/sessions/${encodeURIComponent(sessionId)}/artifacts`;

export async function listDocuments(sessionId: string): Promise<DocumentList> {
    return apiFetch('GET', base(sessionId));
}

export async function readDocument(sessionId: string, path: string): Promise<DocumentContent> {
    return apiFetch('GET', `${base(sessionId)}/content?path=${encodeURIComponent(path)}`);
}

/** Rejects with an ApiError whose `reason` is `conflict` (its `body.version` is the file's) or `busy`. */
export async function saveDocument(sessionId: string, path: string, content: string, baseVersion: string): Promise<DocumentSaved> {
    return apiFetch('PUT', `${base(sessionId)}/content`, { path, content, base_version: baseVersion });
}

/** What a web page saved in GAIA's database, key by key. */
export async function readPageData(sessionId: string, path: string): Promise<PageData> {
    return apiFetch('GET', `${base(sessionId)}/data?path=${encodeURIComponent(path)}`);
}

/** Save one key for a page; `null` removes it. Rejects with reason `data_full` past the page's limit. */
export async function savePageData(sessionId: string, path: string, key: string, value: string | null): Promise<void> {
    await apiFetch('PUT', `${base(sessionId)}/data`, { path, key, value });
}

/** Forget everything a page saved. */
export async function clearPageData(sessionId: string, path: string): Promise<{ removed: number }> {
    return apiFetch('DELETE', `${base(sessionId)}/data?path=${encodeURIComponent(path)}`);
}

/** Follow one document on disk until the returned function is called. */
export function watchDocument(sessionId: string, path: string, onEvent: (event: DocumentEvent) => void): () => void {
    const source = new EventSource(`${getApiBase()}${base(sessionId)}/events?path=${encodeURIComponent(path)}`);
    source.onmessage = (message) => {
        try {
            onEvent(JSON.parse(message.data) as DocumentEvent);
        } catch (err) {
            log.api.error(`Unreadable document event for ${path}`, err);
        }
    };
    // EventSource reconnects by itself; the first event after it does re-syncs the pane.
    source.onerror = () => log.api.warn(`Lost the watch on ${path}; reconnecting`);
    return () => source.close();
}
