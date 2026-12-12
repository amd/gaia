// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef } from 'react';
import { AlertTriangle, X, AlertCircle, Bug } from 'lucide-react';
import { AUDIO_EXTENSIONS, VIDEO_EXTENSIONS } from '../utils/mediaFiles';
import type { MessageKey } from '../i18n/types';
import { useT } from '../i18n/useT';
import { serverFailureText, serverNotAddedText } from '../utils/documentFailure';
import { DOCUMENTS_OFF } from '../utils/requestErrors';
import './UnsupportedFeature.css';

const GITHUB_NEW_ISSUE_URL = 'https://github.com/amd/gaia/issues/new';
const GITHUB_FEATURE_REQUEST_URL = `${GITHUB_NEW_ISSUE_URL}?template=feature_request.md`;
const GITHUB_BUG_REPORT_URL = `${GITHUB_NEW_ISSUE_URL}?template=bug_report.md`;

// ── Unsupported file type categories ─────────────────────────────────────

interface FileTypeCategory {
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

// ── Build a GitHub issue URL ─────────────────────────────────────────────

/** Gather environment info for pre-filling GitHub issues. */
function getEnvironmentInfo(): string {
    const version = typeof __APP_VERSION__ !== 'undefined' ? __APP_VERSION__ : 'unknown';
    const ua = navigator.userAgent;
    const platform = navigator.platform || 'unknown';
    return `**Environment:**\n- GAIA Version: ${version}\n- Platform: ${platform}\n- User Agent: ${ua}\n- Interface: Agent UI (Web)`;
}

/** Create a GitHub feature request URL with pre-filled title and body. */
export function featureRequestUrl(title: string, context?: string): string {
    const body = [
        '## Feature Description',
        '',
        context || `I would like GAIA to support: **${title}**`,
        '',
        '## Use Case',
        '',
        '_Describe how you would use this feature:_',
        '',
        '## Current Workaround',
        '',
        '_Is there a workaround you are currently using?_',
        '',
        '---',
        getEnvironmentInfo(),
        '',
        '_Submitted from GAIA Agent UI_',
    ].join('\n');

    const params = new URLSearchParams({
        title: `[Feature] ${title}`,
        body,
        labels: 'enhancement,agent-ui',
    });
    return `${GITHUB_NEW_ISSUE_URL}?${params.toString()}`;
}

/** Create a GitHub bug report URL with pre-filled title and body. */
export function bugReportUrl(title: string, errorDetail?: string): string {
    const body = [
        '## Bug Description',
        '',
        errorDetail || title,
        '',
        '## Steps to Reproduce',
        '',
        '1. Open GAIA Agent UI',
        '2. _Describe what you did:_',
        '3. ',
        '',
        '## Expected Behavior',
        '',
        '_What did you expect to happen?_',
        '',
        '## Actual Behavior',
        '',
        '_What happened instead?_',
        '',
        '---',
        getEnvironmentInfo(),
        '',
        '_Submitted from GAIA Agent UI_',
    ].join('\n');

    const params = new URLSearchParams({
        title: `[Bug] ${title}`,
        body,
        labels: 'bug,agent-ui',
    });
    return `${GITHUB_NEW_ISSUE_URL}?${params.toString()}`;
}

// ── Upload Error Toast ───────────────────────────────────────────────────

/** Failures retrying can't fix until the file changes (the backend's error kind), and what to do instead. */
export const PERMANENT_FAILURE_HINTS: Record<string, MessageKey> = {
    corrupted: 'docs.failureHint.corrupted',
    encrypted: 'docs.failureHint.encrypted',
    empty: 'docs.failureHint.empty',
    empty_file: 'docs.failureHint.emptyFile',
    unsupported_workbook: 'docs.failureHint.unsupportedWorkbook',
    workbook_too_large: 'docs.failureHint.workbookTooLarge',
};

interface UploadErrorToastProps {
    /** The filename that failed. */
    filename: string;
    /** The error message from the backend. */
    error: string;
    /** HTTP status of the failed request, when there was one. */
    status?: number;
    /** The backend's error kind (``detail.status``), e.g. ``corrupted``. */
    kind?: string | null;
    /** Called when the user dismisses the toast. */
    onDismiss: () => void;
    /** Auto-dismiss after this many ms. Off by default: an error stays until it is read and dismissed. */
    timeout?: number;
}

/**
 * A dismissible error toast for document upload failures.
 * Parses the backend error to show helpful context and a GitHub link.
 */
export function UploadErrorToast({ filename, error, status, kind, onDismiss, timeout = 0 }: UploadErrorToastProps) {
    const t = useT();
    const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

    useEffect(() => {
        if (timeout > 0) {
            timerRef.current = setTimeout(onDismiss, timeout);
        }
        return () => {
            if (timerRef.current) clearTimeout(timerRef.current);
        };
    }, [onDismiss, timeout]);

    // Extract extension from filename
    const ext = filename.includes('.') ? '.' + filename.split('.').pop()?.toLowerCase() : '';
    const category = ext ? getUnsupportedCategory(ext) : null;

    // Determine if it's a file type issue or a general error
    const isFileTypeError = error.toLowerCase().includes('unsupported file type') ||
        error.toLowerCase().includes('not supported for indexing') ||
        error.toLowerCase().includes('file type not allowed') ||
        category !== null;

    const isConnectionError = error.toLowerCase().includes('fetch') ||
        error.toLowerCase().includes('network') ||
        error.toLowerCase().includes('connect');

    let title: string;
    let detail: string;
    let issueUrl: string | null;
    let Icon = AlertCircle;

    const permanentHint = kind ? PERMANENT_FAILURE_HINTS[kind] : undefined;

    if (kind === DOCUMENTS_OFF) {
        // The sentence already says where to turn it back on.
        title = t('docs.offInFeatures');
        detail = '';
        issueUrl = null;
        Icon = AlertTriangle;
    // A wrong path, a file outside the readable folders or a damaged file is the user's to fix, not a bug to report.
    } else if (permanentHint) {
        title = t('docs.cantBeRead', { name: filename });
        detail = t(permanentHint);
        issueUrl = null;
        Icon = AlertTriangle;
    } else if (serverFailureText(kind, t)) {
        // The file is fine; the model server didn't answer.
        title = serverNotAddedText(kind, filename, t) ?? t('docs.notAddedServer', { name: filename });
        detail = serverFailureText(kind, t) ?? error;
        issueUrl = null;
        Icon = AlertTriangle;
    } else if (kind === 'too_large') {
        title = t('docs.tooLarge', { name: filename });
        detail = error;
        issueUrl = null;
        Icon = AlertTriangle;
    } else if (status === 404) {
        title = t('docs.notFound', { name: filename });
        detail = t('docs.notFoundDetail');
        issueUrl = null;
        Icon = AlertTriangle;
    } else if (status === 403) {
        title = t('docs.uploadError.forbidden');
        detail = `${error} ${t('docs.uploadError.forbiddenDrop')}`;
        issueUrl = null;
        Icon = AlertTriangle;
    } else if (isFileTypeError && category) {
        title = t(category.titleKey);
        detail = t(category.messageKey);
        issueUrl = category.featureTitle ? featureRequestUrl(category.featureTitle) : null;
        Icon = AlertTriangle;
    } else if (isFileTypeError && !ext) {
        title = t('docs.uploadError.noExtension', { name: filename });
        detail = t('docs.uploadError.noExtensionDetail');
        issueUrl = null;
        Icon = AlertTriangle;
    } else if (isFileTypeError) {
        title = t('docs.uploadError.unsupportedType', { ext });
        detail = t('docs.uploadError.unsupportedTypeDetail');
        issueUrl = featureRequestUrl(`Support ${ext} file indexing`);
        Icon = AlertTriangle;
    } else if (isConnectionError) {
        title = t('docs.uploadError.connection');
        detail = t('docs.uploadError.connectionDetail');
        issueUrl = bugReportUrl(`Upload connection error for ${filename}`);
        Icon = AlertCircle;
    } else {
        title = t('docs.uploadError.failed', { name: filename });
        detail = error || t('docs.uploadError.failedDetail');
        issueUrl = bugReportUrl(`Indexing error: ${error.slice(0, 80)}`);
        Icon = Bug;
    }

    return (
        <div className="upload-error-toast" role="alert">
            <Icon size={16} />
            <div className="upload-error-content">
                <div className="upload-error-title">{title}</div>
                {(detail || issueUrl) && (
                    <div className="upload-error-detail">
                        {detail}
                        {issueUrl && ' '}
                        {issueUrl === null ? null : isFileTypeError ? (
                            <a href={issueUrl} target="_blank" rel="noopener noreferrer">
                                {t('docs.uploadError.requestFeature')}
                            </a>
                        ) : (
                            <a href={issueUrl} target="_blank" rel="noopener noreferrer">
                                {t('docs.uploadError.reportIssue')}
                            </a>
                        )}
                    </div>
                )}
            </div>
            <button className="upload-error-dismiss" onClick={onDismiss} aria-label={t('docs.dismissError')}>
                <X size={14} />
            </button>
        </div>
    );
}
