// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Which files the library can take, and what to tell the person when an upload fails; no DOM. */

import type { Translate } from '../i18n/translator';
import type { MessageKey } from '../i18n/types';
import { failureHint } from './documentLibrary.core';
import { DISK_FULL, localizeDiskFull } from './diskFull.core';
import { serverFailureText, serverNotAddedText } from './documentFailure';
import { DOCUMENTS_OFF } from './requestErrors.core';
import { AUDIO_EXTENSIONS, VIDEO_EXTENSIONS } from './mediaFiles';

export interface FileTypeCategory {
    label: string;
    extensions: Set<string>;
    message: string;
    titleKey: MessageKey;
    messageKey: MessageKey;
    alternatives: string[];
    /** Null when the file already works another way, so there is nothing to request. */
    featureTitle: string | null;
}

const UNSUPPORTED_FILE_CATEGORIES: FileTypeCategory[] = [
    {
        label: 'Image',
        titleKey: 'docs.uploadError.image',
        messageKey: 'docs.uploadError.imageDetail',
        extensions: new Set(['.ico', '.heic', '.heif']),
        message: 'This image format cannot be indexed.',
        alternatives: [
            'Convert it to PNG or JPEG — GAIA reads the text in those images',
        ],
        featureTitle: 'Support HEIC and ICO image indexing',
    },
    {
        label: 'Video',
        titleKey: 'docs.uploadError.video',
        messageKey: 'docs.uploadError.videoDetail',
        extensions: VIDEO_EXTENSIONS,
        message: 'Video files can\'t go in the document library.',
        alternatives: [
            'Attach the video to a chat, and GAIA will transcribe it',
        ],
        featureTitle: null,
    },
    {
        label: 'Audio',
        titleKey: 'docs.uploadError.audio',
        messageKey: 'docs.uploadError.audioDetail',
        extensions: AUDIO_EXTENSIONS,
        message: 'Audio files can\'t go in the document library.',
        alternatives: [
            'Attach the recording to a chat, and GAIA will transcribe it',
        ],
        featureTitle: null,
    },
    {
        label: 'Archive',
        titleKey: 'docs.uploadError.archive',
        messageKey: 'docs.uploadError.archiveDetail',
        extensions: new Set(['.zip', '.rar', '.7z', '.tar', '.gz', '.bz2', '.xz', '.tgz']),
        message: 'Archive files must be extracted before indexing.',
        alternatives: [
            'Extract the archive contents to a folder',
            'Then index the folder or individual files from the Document Library',
        ],
        featureTitle: 'Support automatic archive extraction for indexing',
    },
    {
        label: 'Executable',
        titleKey: 'docs.uploadError.executable',
        messageKey: 'docs.uploadError.executableDetail',
        extensions: new Set(['.exe', '.msi', '.dll', '.so', '.app', '.dmg', '.bin', '.com']),
        message: 'Executable and binary files cannot be indexed.',
        alternatives: [
            'Index source code files (.py, .js, .ts, .java, etc.) instead',
            'Index documentation or README files from the project',
        ],
        featureTitle: 'Support binary file analysis',
    },
    {
        label: 'Database',
        titleKey: 'docs.uploadError.database',
        messageKey: 'docs.uploadError.databaseDetail',
        extensions: new Set(['.sqlite', '.db', '.mdb', '.accdb', '.dbf']),
        message: 'Database files are not supported for direct indexing.',
        alternatives: [
            'Export data to CSV or JSON format, then index those files',
            'Use SQL queries to extract relevant data to a text file',
        ],
        featureTitle: 'Support database file indexing',
    },
    {
        label: 'Microsoft Office',
        titleKey: 'docs.uploadError.office',
        messageKey: 'docs.uploadError.officeDetail',
        extensions: new Set(['.doc', '.ppt', '.xls']),
        message:
            'Legacy Office formats (.doc, legacy PowerPoint .ppt, legacy Excel ' +
            '.xls) are not supported — GAIA reads only the modern XML-based ' +
            'formats. Modern Word (.docx), PowerPoint (.pptx), and Excel (.xlsx) ' +
            'are supported.',
        alternatives: [
            'Re-save as .docx — GAIA indexes modern Word documents directly',
            'Save modern PowerPoint as .pptx — GAIA indexes .pptx directly',
            'Re-save legacy .xls workbooks as .xlsx — GAIA supports modern Excel files',
        ],
        featureTitle: 'Support legacy Microsoft Office (doc, ppt, xls) indexing',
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
 * Mirrors ``ALLOWED_EXTENSIONS`` in ``src/gaia/ui/utils.py``, which takes the
 * reader's own list (``src/gaia/utils/document_formats.py``).
 * ``test_markdown_extensions.py`` fails when the two differ.
 */
export const SUPPORTED_EXTENSIONS = new Set([
    '.pdf', '.pptx', '.docx', '.epub',
    '.png', '.jpg', '.jpeg', '.webp', '.bmp', '.gif', '.tif', '.tiff',
    '.txt', '.md', '.mdx', '.markdown', '.rst', '.csv', '.tsv', '.json', '.xlsx',
    '.html', '.htm', '.xml', '.svg',
    '.yaml', '.yml', '.toml', '.ini', '.cfg', '.conf', '.properties', '.log',
    '.py', '.pyw', '.java', '.c', '.cc', '.cpp', '.cxx', '.h', '.hpp', '.cs',
    '.go', '.rs', '.rb', '.php', '.swift', '.kt', '.kts', '.scala', '.r', '.sql',
    '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.vue', '.svelte', '.astro',
    '.css', '.scss', '.sass', '.less', '.styl', '.stylus',
    '.sh', '.bash', '.bat', '.ps1', '.gradle', '.cmake', '.mk', '.make',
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
    return getUnsupportedCategory(ext)?.message ?? `The file type "${ext}" is not supported for indexing.`;
}

export interface UploadErrorInput {
    filename: string;
    /** The backend's message. */
    error: string;
    /** HTTP status of the failed request, when there was one. */
    status?: number;
    /** The backend's error kind (`detail.status`), e.g. `corrupted`. */
    kind?: string | null;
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
export function describeUploadError(t: Translate, { filename, error, status, kind }: UploadErrorInput): UploadErrorView {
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
    // A folder job's own refusals and endings: the folder is fine, so nothing to report.
    if (kind === 'folder_job_running') {
        return { title: t('docs.job.busy'), detail: t('docs.job.busyDetail'), icon: 'warning', report: null };
    }
    if (kind === 'folder_job_interrupted') {
        return { title: t('docs.job.interrupted', { name: filename }), detail: t('docs.job.interruptedDetail'), icon: 'warning', report: null };
    }
    if (kind === 'folder_job_expired') {
        return { title: t('docs.job.expired', { name: filename }), detail: t('docs.job.expiredDetail'), icon: 'warning', report: null };
    }
    // The file is in the library; only the chat doesn't have it, and the sentence says why.
    if (kind === 'attach_failed') {
        return { title: error, detail: '', icon: 'warning', report: null };
    }
    // The detail already carries the reason; matching words in it must not retitle it.
    if (kind === 'folder_job_failed') {
        return { title: t('docs.uploadError.failed', { name: filename }), detail: error, icon: 'bug', report: { kind: 'bug', title: 'Folder indexing job failed' } };
    }
    // A wrong path, a file outside the readable folders or a damaged file is the user's to fix, not a bug to report.
    if (permanentHint) {
        return { title: t('docs.cantBeRead', { name: filename }), detail: permanentHint, icon: 'warning', report: null };
    }
    const serverReason = serverFailureText(kind, t);
    if (serverReason) {
        if (kind === 'embedder_missing') {
            return { title: t('docs.uploadError.failed', { name: filename }), detail: serverReason, icon: 'warning', report: null };
        }
        return { title: serverNotAddedText(kind, filename, t) ?? t('docs.notAddedServer', { name: filename }), detail: serverReason, icon: 'warning', report: null };
    }
    if (kind === DISK_FULL) {
        return { title: t('docs.uploadError.failed', { name: filename }), detail: localizeDiskFull(t, error), icon: 'warning', report: null };
    }
    if (kind === 'too_large') {
        return { title: t('docs.tooLarge', { name: filename }), detail: error, icon: 'warning', report: null };
    }
    if (status === 404) {
        return { title: t('docs.notFound', { name: filename }), detail: t('docs.notFoundDetail'), icon: 'warning', report: null };
    }
    if (status === 403) {
        return {
            title: t('docs.uploadError.forbidden'),
            detail: `${error} ${t('docs.uploadError.forbiddenDrop')}`,
            icon: 'warning',
            report: null,
        };
    }
    if (isFileTypeError && category) {
        return {
            title: t(category.titleKey),
            detail: t(category.messageKey),
            icon: 'warning',
            report: category.featureTitle ? { kind: 'feature', title: category.featureTitle } : null,
        };
    }
    if (isFileTypeError && !ext) {
        return {
            title: t('docs.uploadError.noExtension', { name: filename }),
            detail: t('docs.uploadError.noExtensionDetail'),
            icon: 'warning',
            report: null,
        };
    }
    if (isFileTypeError) {
        return {
            title: t('docs.uploadError.unsupportedType', { ext }),
            detail: t('docs.uploadError.unsupportedTypeDetail'),
            icon: 'warning',
            report: { kind: 'feature', title: `Support ${ext} file indexing` },
        };
    }
    if (isConnectionError) {
        return {
            title: t('docs.uploadError.connection'),
            detail: t('docs.uploadError.connectionDetail'),
            icon: 'alert',
            report: { kind: 'bug', title: `Upload connection error for ${filename}` },
        };
    }
    return {
        title: t('docs.uploadError.failed', { name: filename }),
        detail: error || t('docs.uploadError.failedDetail'),
        icon: 'bug',
        report: { kind: 'bug', title: `Indexing error: ${error.slice(0, 80)}` },
    };
}
