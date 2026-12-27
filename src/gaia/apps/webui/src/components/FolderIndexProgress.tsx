// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from 'react';
import { CheckCircle } from 'lucide-react';
import type { IndexJob, IndexJobFile } from '../types';
import { useT } from '../i18n/useT';
import type { Translate } from '../i18n/translator';
import { isolate, type MessageKey } from '../i18n/registry';
import { localizeDiskFull } from '../utils/diskFull.core';
import { splitFailureReason } from '../utils/documentLibrary.core';
import { StatusEyes } from './StatusEyes';

/** Folder-summary reasons for the backend's error kinds, so the reason reads in the UI's language. */
export const FOLDER_FAILURE_REASONS: Record<string, MessageKey> = {
    corrupted: 'docs.folder.reason.corrupted',
    encrypted: 'docs.folder.reason.encrypted',
    empty: 'docs.folder.reason.empty',
    empty_file: 'docs.folder.reason.emptyFile',
    unsupported_workbook: 'docs.folder.reason.unsupportedWorkbook',
    workbook_too_large: 'docs.folder.reason.workbookTooLarge',
    model_server_down: 'docs.folder.reason.serverDown',
    model_server_busy: 'docs.folder.reason.serverBusy',
    model_server_failed: 'docs.folder.reason.serverFailed',
    embedder_missing: 'docs.notAddedEmbedderMissing',
};

/** The folder's own name, from the path the server reports. */
export function folderNameOf(folder: string): string {
    return folder.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || folder;
}

const normalPath = (path: string) => path.replace(/\\/g, '/').replace(/\/+$/, '');

/** A running job's files by full path, to match the library rows it made for them. */
export function folderJobFiles(job: IndexJob): Map<string, IndexJobFile> {
    const folder = normalPath(job.folder);
    return new Map(job.files.map((f) => [`${folder}/${f.file}`, f]));
}

/** The file of a running job that a library row at *filepath* stands for, if any. */
export function folderJobFileAt(files: Map<string, IndexJobFile> | null, filepath: string | null | undefined): IndexJobFile | undefined {
    return files && filepath ? files.get(normalPath(filepath)) : undefined;
}

// One digit style in both halves of a label.
const fmt = (n: number) => n.toLocaleString('en-US');

/** What a file of a folder job is doing, in a word or a count. */
export function folderFileState(t: Translate, file: IndexJobFile): string {
    switch (file.state) {
        case 'queued':
            return t('docs.job.queued');
        case 'extracting':
            if (file.pages_total != null && file.pages_done != null) {
                return t('docs.progress.reading', { done: fmt(file.pages_done), total: fmt(file.pages_total) });
            }
            if (file.pages_done) return t('docs.progress.readingCount', { done: fmt(file.pages_done) });
            return t('docs.job.extracting');
        case 'embedding':
            if (file.chunks_total != null && file.chunks_done != null) {
                return t('docs.progress.embedding', { done: fmt(file.chunks_done), total: fmt(file.chunks_total) });
            }
            if (file.chunks_done != null) return t('docs.progress.embeddingCount', { done: fmt(file.chunks_done) });
            return t('docs.job.embedding');
        case 'done':
            return t('docs.job.done');
        case 'failed':
            return t('docs.job.failed');
        default:
            return t('docs.job.cancelled');
    }
}

/** Why a file of a folder job failed, in the UI's language where the kind is known; null unless it failed. */
export function folderFileReason(t: Translate, file: IndexJobFile): string | null {
    if (file.state !== 'failed') return null;
    const key = file.error_kind ? FOLDER_FAILURE_REASONS[file.error_kind] : undefined;
    if (key) return t(key, { name: file.file.split('/').pop() ?? file.file });
    return file.error ? splitFailureReason(localizeDiskFull(t, file.error)).summary : null;
}

const SETTLED = new Set(['done', 'failed', 'cancelled']);

/** A folder being added: one line per file with its state, and a button to stop the rest. */
export function FolderIndexProgress({ job, onCancel }: { job: IndexJob; onCancel: (jobId: string) => Promise<boolean> }) {
    const t = useT();
    // One Stop per job; it comes back only if the request failed.
    const [stopping, setStopping] = useState<string | null>(null);
    const stop = () => {
        setStopping(job.job_id);
        void onCancel(job.job_id).then((ok) => { if (!ok) setStopping(null); });
    };
    const settled = job.files.filter((f) => SETTLED.has(f.state)).length;
    const running = job.state === 'running';
    return (
        <div className="doc-folder-job" role="status" aria-live="polite">
            <div className="doc-folder-job-head">
                {running ? <StatusEyes act="read" /> : <CheckCircle size={14} />}
                <span className="doc-folder-job-title">
                    {t('docs.job.progress', {
                        done: isolate(fmt(settled), 'ltr'),
                        total: isolate(fmt(job.total), 'ltr'),
                        name: folderNameOf(job.folder),
                    })}
                </span>
                {running && (
                    <button type="button" className="btn-secondary doc-folder-job-cancel" onClick={stop} disabled={stopping === job.job_id}>
                        {t('docs.job.cancel')}
                    </button>
                )}
            </div>
            <ul className="doc-folder-job-files">
                {job.files.map((file) => {
                    const reason = folderFileReason(t, file);
                    return (
                        <li key={file.file} className={`doc-folder-job-file is-${file.state}`}>
                            <bdi className="doc-folder-job-name">{file.file}</bdi>
                            <span className="doc-folder-job-state">{folderFileState(t, file)}</span>
                            {reason && <span className="doc-folder-job-reason">{reason}</span>}
                        </li>
                    );
                })}
            </ul>
        </div>
    );
}
