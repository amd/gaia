// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The document pane: list, read, save and watch the documents a chat wrote. */

import type { DocumentContent, DocumentEvent, DocumentList, DocumentPreviews, DocumentSaved } from '../types/artifact';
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

/** The size and first lines of each of *paths*, at most 50; a file that can't be shown says why instead. */
export async function previewDocuments(sessionId: string, paths: readonly string[]): Promise<DocumentPreviews> {
    return apiFetch('GET', `${base(sessionId)}/previews?${paths.map((p) => `path=${encodeURIComponent(p)}`).join('&')}`);
}

/** Where an `<img>` loads a picture the chat made. *stamp* changes with the file, so an edited one is drawn again. */
export function documentImageUrl(sessionId: string, path: string, stamp: string | number): string {
    return `${getApiBase()}${base(sessionId)}/image?path=${encodeURIComponent(path)}&v=${encodeURIComponent(stamp)}`;
}

/** Rejects with an ApiError whose `reason` is `conflict` (its `body.version` is the file's) or `busy`. */
export async function saveDocument(sessionId: string, path: string, content: string, baseVersion: string): Promise<DocumentSaved> {
    return apiFetch('PUT', `${base(sessionId)}/content`, { path, content, base_version: baseVersion });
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
