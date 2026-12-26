// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A document a chat wrote, as the document pane's endpoints describe it. */

export type DocumentKind = 'markdown' | 'text';

export interface DocumentItem {
    path: string;
    name: string;
    kind: DocumentKind;
    /** The answer that last wrote it; null while that turn is still running. */
    message_id: number | null;
    change: 'created' | 'edited' | 'deleted' | null;
    created_at: string | null;
}

/** A file a chat wrote that the pane doesn't show: a picture, a workbook, a script. */
export type OtherFile = Omit<DocumentItem, 'kind'>;

export interface DocumentList {
    session_id: string;
    items: DocumentItem[];
    /** Absent from a server that lists only documents. */
    files?: OtherFile[];
}

export interface DocumentContent {
    path: string;
    name: string;
    kind: DocumentKind;
    /** Line endings are LF here; a save restores the file's own. */
    content: string;
    /** Names this content; a save sends it back as `base_version`. */
    version: string;
    size: number;
    modified: number;
    /** Why the pane may show the file but not save it. */
    read_only_reason: 'encoding' | 'hard_link' | null;
}

export interface DocumentPreview {
    path: string;
    /** `ok`, `gone`, or the reason the file can't be shown. */
    status: string;
    /** At most the first 2 KB of a document; empty for any other file. */
    text: string;
    /** Bytes on disk. */
    size?: number | null;
    modified?: number | null;
    /** Its own app may open it: not a script, a program or a web page. */
    openable?: boolean;
    /** `documentImageUrl` serves it. */
    picture?: boolean;
}

export interface DocumentPreviews {
    items: DocumentPreview[];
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
