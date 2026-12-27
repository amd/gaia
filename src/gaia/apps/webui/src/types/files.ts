// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** File browser and folder indexing types (/api/files/browse, /api/documents/index-folder). */

import type { Document } from './index';

/** A single file or folder entry returned by the browse endpoint. */
export interface FileEntry {
    name: string;
    path: string;
    type: 'file' | 'folder';
    size: number;
    extension: string | null;
    modified: string | null;
}

/** A quick-access link (Desktop, Documents, Downloads, etc.). */
export interface QuickLink {
    name: string;
    path: string;
    icon: string;
}

/** Machine-readable reason a browsed folder cannot be granted to a chat. */
export type FolderRefusalCode =
    | 'filesystem_root'
    | 'home_directory'
    | 'contains_protected'
    | 'inside_protected';

/** Structured reason a chat cannot be given a browsed folder. */
export interface FolderRefusal {
    code: FolderRefusalCode;
    target: string;
    protected_path?: string | null;
}

/** Response from the /files/browse endpoint. */
export interface BrowseResponse {
    current_path: string;
    parent_path: string | null;
    entries: FileEntry[];
    quick_links: QuickLink[];
    /** Why a chat can't be given this folder; absent when it can. */
    folder_refusal?: string | null;
    /** Structured version of `folder_refusal` for localized rendering; absent when allowed. */
    folder_refusal_detail?: FolderRefusal | null;
}

/** Why folder indexing left a file out. Keep in sync with the backend model. */
export type SkippedFileReason = 'unsupported_type' | 'credential_file';

/** One skipped file from folder indexing and the reason it was left out. */
export interface SkippedFile {
    file: string;
    reason: SkippedFileReason;
}

/** Response from the /documents/index-folder endpoint. */
export interface IndexFolderResponse {
    indexed: number;
    failed: number;
    /** Files in the folder of a type GAIA doesn't index. */
    skipped?: number;
    /** Named skipped files. ``reason`` is ``unsupported_type`` or ``credential_file``. */
    skipped_files?: SkippedFile[];
    /** Whether the server stopped recording skipped filenames at its cap. */
    skipped_files_truncated?: boolean;
    /** Images in the folder; GAIA reads an image only when it is added on its own. */
    skipped_images?: number;
    documents: Document[];
    errors: string[];
    /** One entry per ``errors`` entry, with the error kind the UI can translate. */
    failures?: FolderFailure[];
}

/** A file folder indexing couldn't add; ``kind`` is null when only ``errors`` explains it. */
export interface FolderFailure {
    file: string;
    kind?: string | null;
}

export type IndexJobFileState = 'queued' | 'extracting' | 'embedding' | 'done' | 'failed' | 'cancelled';

/** One file of a folder being added, and how far it has got. */
export interface IndexJobFile {
    /** The path relative to the folder, as shown to the user. */
    file: string;
    state: IndexJobFileState;
    /** The library row, once the file is indexed. */
    doc_id?: string | null;
    chunk_count?: number;
    /** While embedding: chunks embedded so far, and how many there are. */
    chunks_done?: number | null;
    chunks_total?: number | null;
    /** While reading a PDF: pages read so far, and the page count. */
    pages_done?: number | null;
    pages_total?: number | null;
    /** Why the file failed, in words, and the kind the UI translates. */
    error?: string | null;
    error_kind?: string | null;
}

/**
 * A folder being added to the library as a background job. The counts of
 * `IndexFolderResponse` are those so far; `documents` lists the files indexed
 * so far, and the library lists each as it finishes.
 */
export interface IndexJob extends IndexFolderResponse {
    job_id: string;
    state: 'running' | 'done' | 'cancelled' | 'failed';
    /** Why the job as a whole failed; each file's failure is in `errors`. */
    error?: string | null;
    folder: string;
    recursive?: boolean;
    files: IndexJobFile[];
    total: number;
}
