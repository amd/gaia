// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Which files the library can take, and what to tell the person when an upload fails; no DOM. */

import { isolate, type MessageKey } from '../i18n/registry';
import { tEn, type Translate } from '../i18n/translator';
import { failureHint } from './documentLibrary.core';
import { DOCUMENTS_OFF } from './requestErrors.core';
import { serverFailureText, serverNotAddedText } from './documentFailure';
import { AUDIO_EXTENSIONS, VIDEO_EXTENSIONS } from './mediaFiles';

export interface FileTypeCategory {
    label: string;
    extensions: Set<string>;
    /** English, as the backend words it; an upload error carries it to `describeUploadError`. */
    message: string;
    /** What a person reads: the category's title and `message`, translated. */
    titleKey: MessageKey;
    detailKey: MessageKey;
    /** Null when the file already works another way, so there is nothing to request. */
    featureTitle: string | null;
}

const UNSUPPORTED_FILE_CATEGORIES: FileTypeCategory[] = [
    {
        label: 'Image', // english: category id, never shown
        titleKey: 'docs.unsupported.image',
        detailKey: 'docs.unsupported.imageDetail',
        extensions: new Set(['.ico', '.heic', '.heif']),
        message: tEn('docs.unsupported.imageDetail'),
        featureTitle: 'Support HEIC and ICO image indexing', // english: GitHub issue title, filed in English
    },
    {
        label: 'Video', // english: category id, never shown
        titleKey: 'docs.unsupported.video',
        detailKey: 'docs.unsupported.videoDetail',
        extensions: VIDEO_EXTENSIONS,
        message: tEn('docs.unsupported.videoDetail'),
        featureTitle: null,
    },
    {
        label: 'Audio', // english: category id, never shown
        titleKey: 'docs.unsupported.audio',
        detailKey: 'docs.unsupported.audioDetail',
        extensions: AUDIO_EXTENSIONS,
        message: tEn('docs.unsupported.audioDetail'),
        featureTitle: null,
    },
    {
        label: 'Archive', // english: category id, never shown
        titleKey: 'docs.unsupported.archive',
        detailKey: 'docs.unsupported.archiveDetail',
        extensions: new Set(['.zip', '.rar', '.7z', '.tar', '.gz', '.bz2', '.xz', '.tgz']),
        message: tEn('docs.unsupported.archiveDetail'),
        featureTitle: 'Support automatic archive extraction for indexing', // english: GitHub issue title, filed in English
    },
    {
        label: 'Executable', // english: category id, never shown
        titleKey: 'docs.unsupported.executable',
        detailKey: 'docs.unsupported.executableDetail',
        extensions: new Set(['.exe', '.msi', '.dll', '.so', '.app', '.dmg', '.bin', '.com']),
        message: tEn('docs.unsupported.executableDetail'),
        featureTitle: 'Support binary file analysis', // english: GitHub issue title, filed in English
    },
    {
        label: 'Database', // english: category id, never shown
        titleKey: 'docs.unsupported.database',
        detailKey: 'docs.unsupported.databaseDetail',
        extensions: new Set(['.sqlite', '.db', '.mdb', '.accdb', '.dbf']),
        message: tEn('docs.unsupported.databaseDetail'),
        featureTitle: 'Support database file indexing', // english: GitHub issue title, filed in English
    },
    {
        label: 'Microsoft Office',
        titleKey: 'docs.unsupported.office',
        detailKey: 'docs.unsupported.officeDetail',
        extensions: new Set(['.doc', '.ppt', '.xls']),
        message: tEn('docs.unsupported.officeDetail'),
        featureTitle: 'Support legacy Microsoft Office (doc, ppt, xls) indexing', // english: GitHub issue title, filed in English
    },
];

/**
 * Look up the unsupported file category for a given extension.
 * Returns null if the extension is in the supported set.
 */
export function getUnsupportedCategory(extension: string): FileTypeCategory | null {
    const ext = extension.toLowerCase().startsWith('.') ? extension.toLowerCase() : `.${extension.toLowerCase()}`;
    for (const cat of UNSUPPORTED_FILE_CATEGORIES) {
        if (cat.extensions.has(ext)) return cat;
    }
    return null;
}

/**
 * Set of all supported extensions for document indexing.
 *
 * Keep this in sync with ``ALLOWED_EXTENSIONS`` in
 * ``src/gaia/ui/utils.py``. Only list extensions that have a real extractor
 * in ``src/gaia/rag/sdk.py::_extract_text_from_file`` — listing one without
 * a backend handler causes the RAG pipeline to index binary garbage.
 * .pptx and .docx ARE supported (python-pptx / python-docx ship with GAIA);
 * legacy .doc/.ppt/.xls are intentionally excluded. Raster images are read by
 * the vision model.
 */
export const SUPPORTED_EXTENSIONS = new Set([
    '.pdf', '.pptx', '.docx', '.epub',
    '.png', '.jpg', '.jpeg', '.webp', '.bmp', '.gif', '.tif', '.tiff',
    '.txt', '.md', '.mdx', '.markdown', '.rst', '.csv', '.tsv', '.json', '.xlsx',
    '.html', '.htm', '.xml', '.svg',
    '.yaml', '.yml', '.py', '.js', '.ts', '.java', '.c', '.cpp',
    '.h', '.rs', '.go', '.rb', '.sh', '.bat', '.ps1', '.log',
    '.cfg', '.ini', '.toml',
]);

/** Check if a file extension is supported for indexing. */
export function isExtensionSupported(extension: string): boolean {
    const ext = extension.toLowerCase().startsWith('.') ? extension.toLowerCase() : `.${extension.toLowerCase()}`;
    return SUPPORTED_EXTENSIONS.has(ext);
}


/** The extension of a file name with its dot, lower-cased; empty when it has none. */
export function fileExtension(filename: string): string {
    return filename.includes('.') ? '.' + filename.split('.').pop()?.toLowerCase() : '';
}

/** Why the extension rules out an upload before it is sent, or null when the server should decide. */
export function unsupportedTypeMessage(filename: string): string | null {
    const ext = fileExtension(filename);
    if (!ext || isExtensionSupported(ext)) return null;
    return getUnsupportedCategory(ext)?.message ?? `The file type "${ext}" is not supported for indexing.`; // english: matched against the backend's error text
}

export interface UploadErrorInput {
    filename: string;
    /** The backend's message. */
    error: string;
    /** HTTP status of the failed request, when there was one. */
    status?: number;
    /** The backend's error kind (`detail.status`), e.g. `corrupted`. */
    kind?: string | null;
    /** The person can drop a file into the window (the desktop, not the phone). */
    canDrop?: boolean;
}

export interface UploadErrorView {
    title: string;
    detail: string;
    /** `warning` is the person's to fix; `alert` and `bug` are GAIA's or the connection's. */
    icon: 'warning' | 'alert' | 'bug';
    /** What the web UI links to: a feature request, a bug report, or nothing. */
    report: { kind: 'feature' | 'bug'; title: string } | null;
}

/** The title, help and report link for a failed upload, by what went wrong. */
export function describeUploadError(t: Translate, { filename, error, status, kind, canDrop }: UploadErrorInput): UploadErrorView {
    const ext = fileExtension(filename);
    const category = ext ? getUnsupportedCategory(ext) : null;
    const isFileTypeError = error.toLowerCase().includes('unsupported file type') ||
        error.toLowerCase().includes('not supported for indexing') ||
        error.toLowerCase().includes('file type not allowed') ||
        category !== null;
    const isConnectionError = error.toLowerCase().includes('fetch') ||
        error.toLowerCase().includes('network') ||
        error.toLowerCase().includes('connect');
    const permanentHint = failureHint(t, kind);

    if (kind === DOCUMENTS_OFF) {
        // The sentence already says where to turn it back on.
        return { title: t('docs.offInFeatures'), detail: '', icon: 'warning', report: null };
    }
    // A wrong path, a file outside the readable folders or a damaged file is the user's to fix, not a bug to report.
    if (permanentHint) {
        return { title: t('docs.cantReadFile', { name: filename }), detail: permanentHint, icon: 'warning', report: null };
    }
    const serverReason = serverFailureText(kind, t);
    if (serverReason) {
        // The file is fine; the model server didn't answer.
        return { title: serverNotAddedText(kind, filename, t) ?? t('docs.notAddedServer', { name: filename }), detail: serverReason, icon: 'warning', report: null };
    }
    if (kind === 'too_large') {
        return { title: t('docs.tooLarge', { name: filename }), detail: error, icon: 'warning', report: null };
    }
    if (status === 404) {
        return { title: t('docs.notFound', { name: filename }), detail: t('docs.notFoundDetail'), icon: 'warning', report: null };
    }
    if (status === 403) {
        return {
            title: t('docs.locationRefused'),
            detail: canDrop ? `${error} ${t('docs.dropInstead')}` : error,
            icon: 'warning',
            report: null,
        };
    }
    if (isFileTypeError && category) {
        return {
            title: t(category.titleKey),
            detail: t(category.detailKey),
            icon: 'warning',
            report: category.featureTitle ? { kind: 'feature', title: category.featureTitle } : null,
        };
    }
    if (isFileTypeError && !ext) {
        return {
            title: t('docs.noExtension', { name: filename }),
            detail: t('docs.noExtensionDetail'),
            icon: 'warning',
            report: null,
        };
    }
    if (isFileTypeError) {
        return {
            title: t('docs.fileTypeUnsupported', { ext: isolate(ext, 'ltr') }),
            detail: t('docs.fileTypeUnsupportedDetail'),
            icon: 'warning',
            report: { kind: 'feature', title: `Support ${ext} file indexing` }, // english: GitHub issue title, filed in English
        };
    }
    if (isConnectionError) {
        return {
            title: t('docs.connectionError'),
            detail: t('docs.connectionErrorDetail'),
            icon: 'alert',
            report: { kind: 'bug', title: `Upload connection error for ${filename}` }, // english: GitHub issue title, filed in English
        };
    }
    return {
        title: t('docs.indexFailed', { name: filename }),
        detail: error || t('docs.indexFailedDetail'),
        icon: 'bug',
        report: { kind: 'bug', title: `Indexing error: ${error.slice(0, 80)}` }, // english: GitHub issue title, filed in English
    };
}
