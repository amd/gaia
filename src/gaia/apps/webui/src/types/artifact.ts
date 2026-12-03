// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A document a chat wrote, as the document pane's endpoints describe it. */

export type DocumentKind = 'markdown' | 'text' | 'html';

export interface DocumentItem {
    path: string;
    name: string;
    kind: DocumentKind;
    /** The answer that last wrote it; null while that turn is still running. */
    message_id: number | null;
    change: 'created' | 'edited' | 'deleted' | null;
    created_at: string | null;
}

export interface DocumentList {
    session_id: string;
    items: DocumentItem[];
}

export interface DocumentContent {
    path: string;
    name: string;
    kind: DocumentKind;
    /** The page's source for an `html` document; line endings are LF here, and a save restores the file's own. */
    content: string;
    /** Names this content; a save sends it back as `base_version`. */
    version: string;
    size: number;
    modified: number;
    /** Why the pane may show the file but not save it. */
    read_only_reason: 'encoding' | 'hard_link' | null;
    /** For a page: whether it may use the internet, which follows the chat's Internet switch. */
    online?: boolean | null;
}

export interface PageData {
    path: string;
    /** Each key a page saved, with its value as the JSON text the page stored. */
    data: Record<string, string>;
}

export interface DocumentSaved {
    path: string;
    version: string;
    size: number;
    modified: number;
}

/** What the watcher pushes: the file's version now, or that it is gone. */
export type DocumentEvent =
    | { type: 'changed'; version: string; size: number }
    | { type: 'deleted' }
    /** The file can no longer be read; the watch ends. */
    | { type: 'error'; status: string };
