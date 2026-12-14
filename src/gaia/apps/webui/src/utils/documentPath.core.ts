// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Which files are documents the pane can show, and how their paths compare. Shared by the web pane and the phone. */

const DOCUMENT_SUFFIX = /\.(md|markdown|mdx|txt)$/i;

/** Whether the pane shows *path*: the backend's document types, by suffix. */
export function isDocumentPath(path: string | null | undefined): path is string {
    return !!path && DOCUMENT_SUFFIX.test(path);
}

export function documentName(path: string): string {
    return path.split(/[\\/]/).pop() || path;
}

/** Windows paths differ only by case and slash; everything else is exact. */
export function samePath(a: string, b: string): boolean {
    if (a === b) return true;
    return /^[A-Za-z]:[\\/]/.test(a) && a.replace(/\\/g, '/').toLowerCase() === b.replace(/\\/g, '/').toLowerCase();
}

/** A tool whose result may have put a document on disk. */
export const WRITES_FILES = /write|edit|append|replace|create|update|save/i;
