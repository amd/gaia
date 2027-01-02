// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { ensureSearchModel } from '../utils/ensureSearchModel';
import { useEffect, useState, useCallback, useId, useRef } from 'react';
import { X, Upload, Trash2, FileText, FolderOpen, Search, StopCircle, CheckCircle, AlertCircle, MessageSquarePlus, RefreshCcw, Undo2 } from 'lucide-react';
import { startDocumentRead, useChatStore } from '../stores/chatStore';
import { useEscapeToClose } from '../hooks/useEscapeToClose';
import { useFocusTrap } from '../hooks/useFocusTrap';
import { useDialogFocus } from '../hooks/useDialogFocus';
import * as api from '../services/api';
import { log } from '../utils/logger';
import { requestErrorParam } from '../utils/requestErrors';
import { attachDocuments, attachFailureText, trackDocumentRemoval, uploadAfterRemovals, watchIndexingDocuments } from '../utils/chatDocuments';
import { formatSize } from '../utils/format';
import { examplePath } from '../utils/platform';
import { cleanPastedPath } from '../utils/pastedPath';
import { INDEX_POLL_MS, REMOVE_UNDO_MS, countText, elapsed, failureHint, formatFullTimestamp, formatTimestamp, isIndexing, splitFailureReason } from '../utils/documentLibrary.core';

export { INDEX_POLL_MS, REMOVE_UNDO_MS };
import { UploadErrorToast } from './UnsupportedFeature';
import { fileExtension, unsupportedTypeMessage } from '../utils/uploadErrors.core';
import type { Document, IndexFolderResponse, IndexJob } from '../types';
import { useT, type Translate } from '../i18n/useT';
import { pluralKey } from '../i18n/registry';
import { shownTitle } from '../utils/sessionTitle';
import { IndexingProgress } from './IndexingProgress';
import { describeSkippedFiles, folderJobFailure } from './folderIndexResult';
import { FOLDER_FAILURE_REASONS, FolderIndexProgress, folderFileState, folderJobFileAt, folderJobFiles, folderNameOf } from './FolderIndexProgress';
import { localizeDiskFull } from '../utils/diskFull.core';
import { needsRetry, serverFailureText, serverNotAddedText, waitsForServerReturn } from '../utils/documentFailure';
import { setVisibleInterval } from '../utils/visibleInterval';
import './DocumentLibrary.css';
import { visibleName } from './CalendarApproval';
import { StatusEyes } from './StatusEyes';

/** A folder's first indexing error as one sentence: "empty.txt: File is empty." */
function folderErrorSentence(error: string): string {
    let line = error.split('\n')[0].replace(/RAG indexing failed for [^:]+:\s*/, '').trim();
    const name = line.split(':')[0];
    // "broken.pdf: Could not read PDF: broken.pdf" names the file once.
    if (name !== line && line.endsWith(`: ${name}`)) line = line.slice(0, -(name.length + 2));
    return /[.!?]$/.test(line) ? line : `${line}.`;
}

/** One sentence on what folder indexing added, skipped and couldn't read. */
function describeFolderResult(t: Translate, folderName: string, result: IndexFolderResponse | IndexJob, recursive: boolean): string {
    const skipped = result.skipped ?? 0;
    return t.compose((say) => {
        const parts: string[] = [];
        if ('state' in result && result.state === 'cancelled') {
            parts.push(say('docs.folder.stopped', { done: result.indexed + result.failed, total: result.total }));
        }
        if (result.indexed > 0) {
            parts.push(say(pluralKey('docs.folder.indexed', result.indexed), { n: result.indexed, name: folderName }));
        } else if (result.failed === 0) {
            parts.push(say('docs.folder.none', { name: folderName }));
        }
        if (skipped > 0) {
            parts.push(say(pluralKey('docs.folder.skipped', skipped), { n: skipped }));
        }
        parts.push(...describeSkippedFiles(say, result));
        const images = result.skipped_images ?? 0;
        if (images > 0) {
            parts.push(say(pluralKey('docs.folder.images', images), { n: images }));
        }
        if (result.failed > 0) {
            parts.push(say(pluralKey('docs.folder.failed', result.failed), { n: result.failed }));
            const first = result.failures?.[0];
            const reasonKey = first?.kind ? FOLDER_FAILURE_REASONS[first.kind] : undefined;
            if (first && reasonKey) parts.push(say(reasonKey, { name: first.file }));
            else if (result.errors[0]) parts.push(folderErrorSentence(result.errors[0]));
        }
        if (!recursive) parts.push(say('docs.folder.noSubfolders'));
        return parts.join(' ');
    });
}

/** A library longer than this gets a filter box. */
const FILTER_AFTER = 5;
const LIBRARY_PAGE = 30;

function folderOf(doc: Document): string {
    const path = doc.filepath || '';
    return path.slice(0, Math.max(0, path.lastIndexOf('/'), path.lastIndexOf('\\')));
}

interface PendingRemoval {
    id: string;
    name: string;
    uploads: Promise<Document>[];
    expired?: boolean;
}

/** The progress map with `id` set to `progress`, or dropped once there is none. */
function withProgress(map: Record<string, api.IndexProgress>, id: string, progress: api.IndexProgress | null | undefined) {
    if (progress) return { ...map, [id]: progress };
    if (!(id in map)) return map;
    const { [id]: _gone, ...rest } = map;
    return rest;
}

/** Characters a long name keeps at its end, so the extension and any version suffix stay in view. */
export const NAME_TAIL_CHARS = 14;

/** A file name that, when it doesn't fit, is cut in the middle rather than at the end. */
function DocName({ name }: { name: string }) {
    // Code points, so an emoji at the cut isn't split into two broken halves.
    const chars = Array.from(name);
    if (chars.length <= NAME_TAIL_CHARS * 2) {
        // Left to right, so the extension stays last whatever the script.
        return <span className="doc-name" dir="ltr">{name}</span>;
    }
    // dir="auto" picks the direction from the first strong letter; the CSS needs to know it too.
    const firstStrong = name.match(/\p{L}/u)?.[0] ?? '';
    const rtlText = /[֐-ࣿיִ-﷿ﹰ-﻿]/.test(firstStrong);
    if (rtlText) {
        const ext = name.match(/\.[^.\s]{1,10}$/)?.[0] ?? '';
        // Splitting inside right-to-left words puts "docx." at the front; cut only the base name instead.
        return (
            <span className="doc-name doc-name-split is-rtl-text" dir="auto" title={name}>
                <span className="doc-name-head">{name.slice(0, name.length - ext.length)}</span>
                {ext && <span className="doc-name-tail" dir="ltr">{ext}</span>}
            </span>
        );
    }
    return (
        <span className="doc-name doc-name-split" dir="auto" title={name}>
            <span className="doc-name-head">{chars.slice(0, -NAME_TAIL_CHARS).join('')}</span>
            <span className="doc-name-tail">{chars.slice(-NAME_TAIL_CHARS).join('')}</span>
        </span>
    );
}

type FolderJobReport = (job: IndexJob) => void;

/** Folder jobs a watcher in this window polls, so a reopen doesn't start a second poller. */
const watchedFolderJobs = new Set<string>();
/** Every open dialog that shows a job: one poller's reports fan out to all of them. */
const folderJobFollowers = new Map<string, Set<FolderJobReport>>();

function reportFolderJob(job: IndexJob): void {
    folderJobFollowers.get(job.job_id)?.forEach((report) => report(job));
}

function followFolderJob(jobId: string, report: FolderJobReport): () => void {
    let followers = folderJobFollowers.get(jobId);
    if (!followers) {
        followers = new Set();
        folderJobFollowers.set(jobId, followers);
    }
    followers.add(report);
    return () => {
        followers?.delete(report);
        if (followers?.size === 0) folderJobFollowers.delete(jobId);
    };
}

/** Forget the watched jobs and their followers: for tests, which render the library many times. */
export function resetFolderJobWatchers(): void {
    watchedFolderJobs.clear();
    folderJobFollowers.clear();
}

export function DocumentLibrary() {
    const t = useT();
    const { documents, setDocuments, setShowDocLibrary, openFileBrowserFromLibrary, openSettings,
            currentSessionId, sessions, updateSessionInList,
            draftDocumentIds, addDraftDocuments, removeDraftDocument } = useChatStore();
    // Document search off under Settings › Abilities: the server refuses adds, so don't offer them.
    const [docsOff, setDocsOff] = useState(false);
    useEffect(() => {
        let live = true;
        void (async () => {
            try {
                const view = await api.getHarness();
                if (live) setDocsOff(view.parts.document_search === false);
            } catch (err) {
                // The server still refuses an add with features_documents_off, which the toast explains.
                log.doc.warn('Could not read Features for the document library', err);
            }
        })();
        return () => { live = false; };
    }, []);
    const currentSession = sessions.find(s => s.id === currentSessionId) ?? null;
    // A chat searches only its own attachments, so the user picks where new documents go.
    const [target, setTarget] = useState<'chat' | 'next'>(currentSessionId ? 'chat' : 'next');
    const targetSessionId = target === 'chat' ? currentSessionId : null;
    const targetChatName = `“${shownTitle(t, currentSession) || t('docs.untitledChat')}”`;
    const [notice, setNotice] = useState('');
    const [filter, setFilter] = useState('');
    const filterText = documents.length > FILTER_AFTER ? filter.trim().toLowerCase() : '';
    const [limits, setLimits] = useState<Record<string, number>>({});
    const matchesFilter = (doc: Document) => !filterText || doc.filename.toLowerCase().includes(filterText)
        || folderOf(doc).toLowerCase().includes(filterText);
    /** The document the notice is about, so removing it takes the notice with it. */
    const noticeDocId = useRef<string | null>(null);
    const closeLibrary = useCallback(() => setShowDocLibrary(false), [setShowDocLibrary]);
    useEscapeToClose(true, closeLibrary);
    const dialogRef = useRef<HTMLDivElement>(null);
    const fileInputRef = useRef<HTMLInputElement>(null);
    useFocusTrap(dialogRef, true);
    useDialogFocus(dialogRef, true);
    const [isDragOver, setIsDragOver] = useState(false);
    const [isUploading, setIsUploading] = useState(false);
    const [uploadStatus, setUploadStatus] = useState('');
    const [folderPath, setFolderPath] = useState('');
    const [includeSubfolders, setIncludeSubfolders] = useState(false);
    const pathInputId = useId();
    // Upload error state for rich error toasts
    const [uploadError, setUploadError] = useState<{ filename: string; error: string; status?: number; kind?: string | null } | null>(null);
    // Outcome of indexing a folder typed into the path box
    const [folderNotice, setFolderNotice] = useState<string | null>(null);
    // The folder being added right now, file by file; null when none is
    const [folderJob, setFolderJob] = useState<IndexJob | null>(null);
    // The library rows of a running folder say what the job is doing; they aren't polled one by one.
    const jobFiles = folderJob?.state === 'running' ? folderJobFiles(folderJob) : null;
    const jobFilesRef = useRef(jobFiles);
    jobFilesRef.current = jobFiles;
    // Why the last remove, cancel or open-folder failed
    const [actionError, setActionError] = useState<string | null>(null);
    // A removed document stays on the server until its Undo runs out
    const [pendingRemoval, setPendingRemoval] = useState<PendingRemoval | null>(null);
    const pendingRemovalRef = useRef<PendingRemoval | null>(null);
    const removalTimer = useRef<number | null>(null);
    // The library couldn't be listed: an empty list would look like the documents are gone
    const [loadError, setLoadError] = useState<{ err: unknown } | null>(null);
    // Documents with a reindex in flight — guards double-click and shows progress
    const [reindexingIds, setReindexingIds] = useState<Set<string>>(new Set());
    // Pages read / chunks embedded, per document being indexed right now
    const [progressById, setProgressById] = useState<Record<string, api.IndexProgress>>({});
    // Track indexing start times for elapsed display
    const indexingStartTimes = useRef<Map<string, number>>(new Map());
    // Force re-render for elapsed time updates
    const [, setTick] = useState(0);

    const loadDocuments = useCallback(() => {
        log.doc.info('Loading document library...');
        const timer = log.doc.time();
        setLoadError(null);
        const read = startDocumentRead();
        api.listDocuments()
            .then((data) => {
                const docs = data.documents || [];
                if (!setDocuments(docs, read)) return;
                log.doc.timed(`Loaded ${docs.length} document(s), ${data.total_chunks || 0} chunks, ${data.total_size_bytes || 0} bytes total`, timer);
            })
            .catch((err) => {
                log.doc.error('Failed to load documents', err);
                setLoadError({ err });
            });
    }, [setDocuments]);

    // Load documents on mount
    useEffect(loadDocuments, [loadDocuments]);

    // Poll for indexing status on documents that are still 'indexing'
    const hasIndexingDocs = documents.some(
        (d) => isIndexing(d.indexing_status)
    );

    useEffect(() => {
        if (!hasIndexingDocs) return;

        // Set start times for new indexing docs (use fresh state)
        const currentDocs = useChatStore.getState().documents;
        for (const doc of currentDocs) {
            if ((doc.indexing_status === 'indexing' || doc.indexing_status === 'pending')
                && !indexingStartTimes.current.has(doc.id)) {
                indexingStartTimes.current.set(doc.id, Date.now());
            }
        }

        return watchIndexingDocuments({
            include: (doc) => isIndexing(doc.indexing_status) && !folderJobFileAt(jobFilesRef.current, doc.filepath),
            onTick: () => setTick((n) => n + 1),
            onProgress: (id, progress) => setProgressById((m) => withProgress(m, id, progress)),
        });
    }, [hasIndexingDocs]);

    // Clean up start times for docs that are no longer indexing
    useEffect(() => {
        const activeIds = new Set(
            documents
                .filter((d) => isIndexing(d.indexing_status))
                .map((d) => d.id)
        );
        for (const id of indexingStartTimes.current.keys()) {
            if (!activeIds.has(id)) {
                indexingStartTimes.current.delete(id);
            }
        }
        setProgressById((m) => Object.keys(m).reduce((acc, id) => (activeIds.has(id) ? acc : withProgress(acc, id, null)), m));
    }, [documents]);

    // Periodic refresh to pick up server-side re-indexing and update timestamps
    useEffect(() => {
        return setVisibleInterval(async () => {
            try {
                const read = startDocumentRead();
                const data = await api.listDocuments();
                const freshDocs = data.documents || [];
                // Only update if something changed (avoid unnecessary re-renders)
                const currentDocs = useChatStore.getState().documents;
                const changed = freshDocs.length !== currentDocs.length ||
                    freshDocs.some((d, i) => {
                        const cur = currentDocs.find((c) => c.id === d.id);
                        return !cur ||
                            cur.indexing_status !== d.indexing_status ||
                            cur.indexed_at !== d.indexed_at ||
                            cur.chunk_count !== d.chunk_count;
                    });
                if (changed) {
                    if (!setDocuments(freshDocs, read)) return;
                    log.doc.debug('Document list refreshed (server-side changes detected)');
                }
                setLoadError(null);
            } catch (err) {
                // The next refresh asks again; the list keeps what it last showed.
                log.doc.warn('Document list refresh failed', err);
            }
        }, 15000); // Refresh every 15 seconds
    }, [setDocuments]);

    // The row waiting on Undo is already gone from the list, so from the count too.
    const shownDocs = documents.filter((d) => d.id !== pendingRemoval?.id);
    const shownCount = shownDocs.length;
    const failedDocs = shownDocs.filter((d) => d.indexing_status === 'failed');
    // A file that failed only because the model server was down isn't unreadable.
    const serverWaitCount = failedDocs.filter((d) => waitsForServerReturn(d.error_kind)).length;
    const retryCount = failedDocs.filter((d) => needsRetry(d.error_kind)).length;
    const unreadableCount = failedDocs.length - serverWaitCount - retryCount;

    /** Attach a document where the user chose, and say where it went. */
    const attachToTarget = useCallback(async (docId: string, filename: string) => {
        noticeDocId.current = docId;
        if (!targetSessionId) {
            addDraftDocuments([docId]);
            setNotice(t('docs.willAttach', { name: visibleName(filename) }));
            log.doc.info(`"${filename}" will be attached to the next new chat`);
            return;
        }
        await api.attachDocument(targetSessionId, docId);
        const freshSession = useChatStore.getState().sessions.find(s => s.id === targetSessionId);
        const existing = freshSession?.document_ids ?? [];
        if (!existing.includes(docId)) {
            updateSessionInList(targetSessionId, {
                document_ids: [...existing, docId],
            });
            // The listed count predates this attach; without it the row says one chat too few.
            const store = useChatStore.getState();
            store.setDocuments(store.documents.map((d) => (
                d.id === docId ? { ...d, sessions_using: (d.sessions_using ?? 0) + 1 } : d
            )));
        }
        setNotice(t('docs.attached', { name: visibleName(filename), chat: targetChatName }));
        log.doc.info(`Attached "${filename}" to session ${targetSessionId}`);
    }, [targetSessionId, targetChatName, updateSessionInList, addDraftDocuments, t]);

    /** Attach a folder's newly indexed documents where the user chose. */
    const attachIndexed = useCallback(async (docs: Document[], label: string) => {
        const docIds = docs.map((d) => d.id).filter(Boolean);
        if (docIds.length === 0) return;
        if (!targetSessionId) {
            addDraftDocuments(docIds);
            log.doc.info(`"${label}" will be attached to the next new chat`);
            return;
        }
        const failures = await attachDocuments(targetSessionId, docIds);
        if (failures.length > 0) {
            const nameOf = (id: string) => docs.find((d) => d.id === id)?.filename || id;
            setActionError(attachFailureText(t, failures, nameOf, targetChatName));
            return;
        }
        log.doc.info(`Attached "${label}" to session ${targetSessionId}`);
    }, [targetSessionId, targetChatName, addDraftDocuments, t]);

    const undoRemoval = useCallback(() => {
        if (removalTimer.current !== null) clearTimeout(removalTimer.current);
        removalTimer.current = null;
        pendingRemovalRef.current = null;
        setPendingRemoval(null);
    }, []);

    // Shared upload state-machine: preflight extension check, set UI state,
    // run the caller-provided uploader, attach the result where the user
    // chose, and refresh the document list. Used by both path-based and
    // blob-based upload flows.
    const runUpload = useCallback(async (
        filename: string,
        uploader: () => Promise<Document>,
        onFolder?: () => Promise<boolean>,
    ): Promise<boolean> => {
        if (!(await ensureSearchModel())) return false;
        const ext = fileExtension(filename);
        const unsupportedMessage = unsupportedTypeMessage(filename);
        // A typed path may be a dotted folder name (notes.v2), so only the server can rule it out.
        if (unsupportedMessage && !onFolder) {
            log.doc.warn(`Unsupported file type: ${filename} (${ext})`);
            setUploadError({ filename, error: unsupportedMessage });
            return false;
        }

        log.doc.info(`Indexing document: ${filename}`);
        const timer = log.doc.time();
        setIsUploading(true);
        setUploadStatus(t('docs.indexingFile', { name: filename }));
        setUploadError(null);
        setActionError(null);
        setFolderNotice(null);
        setNotice('');
        try {
            // Only the returned ID can tell whether the server reused a hidden row.
            const pending = pendingRemovalRef.current;
            const upload = uploadAfterRemovals(uploader);
            pending?.uploads.push(upload);
            const doc = await upload;
            if (pending && pendingRemovalRef.current === pending && doc?.id === pending.id) undoRemoval();
            log.doc.timed(`Indexed "${filename}": ${doc?.chunk_count || '?'} chunks`, timer);
            const failed = doc?.indexing_status === 'failed';
            if (failed) {
                // Its row carries the reason and Retry; attaching it would promise a chat a file it can't search.
                log.doc.warn(`"${filename}" couldn't be added (${doc.error_kind ?? 'unreadable'}); not attaching it`);
                const name = doc.filename || filename;
                setActionError(serverNotAddedText(doc.error_kind, name, t) ?? t('docs.notAdded', { name }));
            } else if (doc?.id) {
                // The server matches by content, so a renamed copy comes back as the file already there.
                const picked = visibleName(filename);
                const existingName = visibleName(doc.filename || filename);
                const sameAs = picked !== existingName
                    && useChatStore.getState().documents.some((d) => d.id === doc.id)
                    ? existingName : null;
                try {
                    await attachToTarget(doc.id, doc.filename || filename);
                    if (sameAs) setNotice((prev) => `${t('docs.sameContents', { name: picked, existing: sameAs })} ${prev}`);
                } catch (attachErr) {
                    log.doc.error(`Could not attach "${filename}" to ${targetChatName}`, attachErr);
                    setUploadError({
                        filename,
                        error: `Indexed, but not attached to ${targetChatName}: ${
                            attachErr instanceof Error ? attachErr.message : attachErr}`,
                    });
                }
            }
            // Refresh document list
            const read = startDocumentRead();
            const data = await api.listDocuments();
            setDocuments(data.documents || [], read);
            setUploadStatus('');
            // A failed add keeps the typed path, so Retry is one click.
            return !failed;
        } catch (err) {
            // ApiError's fields, read by shape: the class itself is mocked in tests.
            const { httpStatus, reason, body } = (err ?? {}) as { httpStatus?: number; reason?: string | null; body?: Record<string, unknown> | null };
            if (reason === 'is_folder' && onFolder) {
                return await onFolder();
            }
            log.doc.error(`Failed to index "${filename}"`, err);
            const errMsg = reason === 'too_large'
                ? t('docs.tooLargeDetail', { max: String(body?.max_mb) })
                : serverFailureText(reason, t) ?? (httpStatus === 400 && unsupportedMessage
                    ? unsupportedMessage
                    : err instanceof Error ? err.message : 'Upload failed');
            setUploadError({ filename, error: errMsg, status: httpStatus, kind: reason });
            setUploadStatus('');
            return false;
        } finally {
            setIsUploading(false);
        }
    }, [attachToTarget, targetChatName, setDocuments, undoRemoval, t]);

    /** Each report of a running folder job: show it, and list the files it has added so far. */
    const showFolderJob = useCallback(() => {
        let listed = -1;
        return (job: IndexJob) => {
            setFolderJob(job);
            // A failed file changes its row too, not only an added one.
            const settled = job.files.filter((f) => f.state === 'done' || f.state === 'failed').length;
            if (job.state === 'running' && settled !== listed) {
                listed = settled;
                const read = startDocumentRead();
                api.listDocuments()
                    .then((data) => setDocuments(data.documents || [], read))
                    .catch((err) => log.doc.warn('Could not list the documents a folder added so far', err));
            }
        };
    }, [setDocuments]);

    /**
     * A folder job ended: attach what it added, sum it up, and list the library
     * again. A dialog that only follows a job another one started skips the
     * attach, which that one does.
     */
    const finishFolderJob = useCallback(async (result: IndexJob | IndexFolderResponse, folderName: string, recursive: boolean, attach = true) => {
        setFolderJob(null);
        if (attach) await attachIndexed(result.documents, folderName);
        const jobFailure = folderJobFailure(t, result);
        if (jobFailure) {
            setUploadError({ filename: folderName, error: jobFailure, kind: 'folder_job_failed' });
        } else {
            setFolderNotice(describeFolderResult(t, folderName, result, recursive));
        }
        const read = startDocumentRead();
        const data = await api.listDocuments();
        setDocuments(data.documents || [], read);
    }, [attachIndexed, setDocuments, t]);

    // The jobs this dialog shows; it stops following them when it closes.
    const unfollowRef = useRef(new Map<string, () => void>());
    const followJob = useCallback((jobId: string, report: FolderJobReport) => {
        if (unfollowRef.current.has(jobId)) return;
        unfollowRef.current.set(jobId, followFolderJob(jobId, report));
    }, []);
    useEffect(() => {
        const unfollow = unfollowRef.current;
        return () => {
            unfollow.forEach((stop) => stop());
            unfollow.clear();
        };
    }, []);

    const reportFolderError = useCallback((err: unknown, folder: string, folderName: string, endsShownJob = true) => {
        log.doc.error(`Failed to index folder "${folder}"`, err);
        if (endsShownJob) setFolderJob(null);
        const errMsg = err instanceof Error ? err.message : 'Folder indexing failed';
        const { httpStatus, reason } = (err ?? {}) as { httpStatus?: number; reason?: string | null };
        setUploadError({ filename: folderName, error: errMsg, status: httpStatus, kind: reason });
    }, []);

    /**
     * Index the documents directly inside a folder typed into the path box.
     * Resolves once the server has taken the folder; the job then runs on,
     * shown file by file, and closing the dialog doesn't stop it.
     */
    const indexFolderPath = useCallback(async (folder: string, folderName: string): Promise<boolean> => {
        log.doc.info(`"${folder}" is a folder; indexing its documents`);
        setUploadStatus(t('docs.indexingFolder', { name: folderName }));
        let onStarted: () => void = () => {};
        const started = new Promise<void>((resolve) => { onStarted = resolve; });
        const show = showFolderJob();
        let jobId: string | null = null;
        // Subfolders only when asked: a typed home folder would otherwise index everything below it.
        const finished = api.indexFolder(folder, includeSubfolders, (job) => {
            jobId = job.job_id;
            watchedFolderJobs.add(job.job_id);
            // This dialog owns the job's end; a follower only shows it running.
            followJob(job.job_id, (j) => { if (j.state === 'running') show(j); });
            reportFolderJob(job);
            onStarted();
        });
        try {
            await Promise.race([started, finished]);
        } catch (err) {
            // Refused to start: a folder already shown (the one being added) stays on screen.
            reportFolderError(err, folder, folderName, false);
            return false;
        } finally {
            setUploadStatus('');
        }
        finished.then(
            (result) => finishFolderJob(result, folderName, includeSubfolders),
            (err) => reportFolderError(err, folder, folderName),
        ).finally(() => { if (jobId) watchedFolderJobs.delete(jobId); });
        return true;
    }, [finishFolderJob, followJob, includeSubfolders, reportFolderError, showFolderJob, t]);

    // A folder still being added shows here whoever started it: on open, and
    // when waiting rows of a job this dialog doesn't show yet turn up. A job
    // this window already polls is shown from that poller's reports; any
    // other gets a poller of its own here.
    const pickingUp = useRef(false);
    const pickUpAgain = useRef(false);
    const mounted = useRef(true);
    useEffect(() => {
        mounted.current = true;
        return () => { mounted.current = false; };
    }, []);
    const followRunningJob = useCallback(async () => {
        const jobs = (await api.listIndexJobs())?.jobs ?? [];
        const job = jobs.find((j) => j.state === 'running');
        if (!job || !mounted.current) return;
        const name = folderNameOf(job.folder);
        const show = showFolderJob();
        const recursive = job.recursive ?? true;
        if (watchedFolderJobs.has(job.job_id)) {
            followJob(job.job_id, (j) => {
                if (j.state === 'running') show(j);
                else void finishFolderJob(j, name, recursive, false);
            });
            show(job);
            return;
        }
        watchedFolderJobs.add(job.job_id);
        followJob(job.job_id, (j) => { if (j.state === 'running') show(j); });
        // Started elsewhere (another window, the MCP tool): nothing to attach to this chat.
        api.watchIndexJob(job, reportFolderJob).then(
            (result) => finishFolderJob(result, name, recursive, false),
            (err) => reportFolderError(err, job.folder, name),
        ).finally(() => watchedFolderJobs.delete(job.job_id));
    }, [finishFolderJob, followJob, reportFolderError, showFolderJob]);
    const pickUpRunningJob = useCallback(async () => {
        // One ask at a time; one asked for meanwhile runs after it.
        if (pickingUp.current) {
            pickUpAgain.current = true;
            return;
        }
        pickingUp.current = true;
        try {
            do {
                pickUpAgain.current = false;
                try {
                    await followRunningJob();
                } catch (err) {
                    log.doc.warn('Could not ask which folders are being added', err);
                }
            } while (pickUpAgain.current);
        } finally {
            pickingUp.current = false;
        }
    }, [followRunningJob]);
    useEffect(() => { void pickUpRunningJob(); }, [pickUpRunningJob]);
    const waitingWithoutJob = !folderJob && documents.some((d) => d.indexing_status === 'pending');
    useEffect(() => {
        if (waitingWithoutJob) void pickUpRunningJob();
    }, [waitingWithoutJob, pickUpRunningJob]);

    /** Stop a folder job: the file it is on and the rest are left; what it added stays. */
    const cancelFolderJob = useCallback(async (jobId: string): Promise<boolean> => {
        try {
            await api.cancelIndexJob(jobId);
            return true;
        } catch (err) {
            log.doc.error(`Could not cancel folder job ${jobId}`, err);
            setActionError(t('docs.job.cancelFailed', { error: requestErrorParam(err) }));
            return false;
        }
    }, [t]);

    /** Index a document by a server-side filesystem path (used by the file browser and path input). */
    const uploadFile = useCallback(async (filepath: string, filename: string) => {
        return runUpload(
            filename,
            () => api.uploadDocumentByPath(filepath),
            () => indexFolderPath(filepath, filename),
        );
    }, [runUpload, indexFolderPath]);

    /**
     * Index a document by uploading its bytes directly (used by drag-and-drop).
     *
     * We can't use the path-based endpoint for drag-drop because browser File
     * objects don't expose an absolute filesystem path — and in Electron 32+
     * the File.path augmentation was removed as well. Streaming the blob is
     * the only reliable cross-platform approach. See issue #728.
     */
    const uploadFileBlob = useCallback(async (file: File) => {
        await runUpload(file.name, () => api.uploadDocumentBlob(file));
    }, [runUpload]);

    const handleDrop = useCallback(async (e: React.DragEvent) => {
        e.preventDefault();
        setIsDragOver(false);
        if (docsOff) return;
        const files = Array.from(e.dataTransfer.files);
        log.doc.info(`Dropped ${files.length} file(s) into Document Library`);
        for (const file of files) {
            await uploadFileBlob(file);
        }
    }, [uploadFileBlob, docsOff]);

    const handlePickedFiles = useCallback(async (e: React.ChangeEvent<HTMLInputElement>) => {
        const files = Array.from(e.target.files ?? []);
        e.target.value = '';
        for (const file of files) {
            await uploadFileBlob(file);
        }
    }, [uploadFileBlob]);

    const commitRemoval = useCallback(async (pending: PendingRemoval) => {
        const { id, name } = pending;
        // The timer or closing the library can beat a slow upload's response.
        if (pending.uploads.length) {
            const results = await Promise.allSettled(pending.uploads);
            if (results.some((r) => r.status === 'fulfilled' && r.value?.id === id)) {
                setPendingRemoval((p) => p === pending ? null : p);
                return;
            }
        }
        log.doc.info(`Deleting document: ${name}`);
        try {
            await api.deleteDocument(id);
        } catch (err) {
            log.doc.error(`Failed to delete document: ${name}`, err);
            setPendingRemoval((p) => p === pending ? null : p);
            setActionError(t('docs.deleteFailed', { name: visibleName(name), error: requestErrorParam(err) }));
            return;
        }
        indexingStartTimes.current.delete(id);
        removeDraftDocument(id);
        if (noticeDocId.current === id) setNotice('');
        // The list now, not when the click happened: a poll may have refreshed it meanwhile.
        setDocuments(useChatStore.getState().documents.filter((d) => d.id !== id));
        setPendingRemoval((p) => p === pending ? null : p);
        log.doc.info(`Deleted document: ${name}`);
    }, [setDocuments, removeDraftDocument, t]);

    /** Deletes the removal waiting on Undo now, if there is one. */
    const flushRemoval = useCallback(() => {
        if (removalTimer.current !== null) clearTimeout(removalTimer.current);
        removalTimer.current = null;
        const pending = pendingRemovalRef.current;
        pendingRemovalRef.current = null;
        if (pending) {
            const expired = { ...pending, expired: true };
            setPendingRemoval(expired);
            void trackDocumentRemoval(commitRemoval(expired));
        }
    }, [commitRemoval]);

    const handleDeleteDoc = useCallback((id: string) => {
        const name = documents.find((d) => d.id === id)?.filename || id;
        setActionError(null);
        setUploadError(null);
        setFolderNotice(null);
        setNotice('');
        flushRemoval();
        const pending: PendingRemoval = { id, name, uploads: [] };
        pendingRemovalRef.current = pending;
        setPendingRemoval(pending);
        removalTimer.current = window.setTimeout(flushRemoval, REMOVE_UNDO_MS);
    }, [documents, flushRemoval]);

    // Closing the library doesn't cancel a removal; only Undo does.
    const flushOnClose = useRef(flushRemoval);
    flushOnClose.current = flushRemoval;
    useEffect(() => () => flushOnClose.current(), []);

    const handleOpenFolder = useCallback(async (filepath: string, filename: string) => {
        log.doc.info(`Opening folder for: ${filepath}`);
        setActionError(null);
        try {
            await api.openFileOrFolder(filepath, true);
        } catch (err) {
            log.doc.error(`Failed to open folder for: ${filename}`, err);
            setActionError(t('docs.openFolderFailed', { name: visibleName(filename), error: requestErrorParam(err) }));
        }
    }, [t]);

    const handleCancelIndexing = useCallback(async (id: string) => {
        const name = documents.find((d) => d.id === id)?.filename || id;
        log.doc.info(`Cancelling indexing for: ${name}`);
        setActionError(null);
        try {
            await api.cancelIndexing(id);
        } catch (err) {
            log.doc.error(`Failed to cancel indexing: ${name}`, err);
            const reason = (err as { reason?: string | null } | null)?.reason;
            setActionError(reason === 'folder_job_file_running'
                ? t('docs.job.fileRunning', { name: visibleName(name) })
                : t('docs.cancelFailed', { name: visibleName(name), error: requestErrorParam(err) }));
            return;
        }
        indexingStartTimes.current.delete(id);
        log.doc.info(`Cancelled indexing for: ${name}`);
        try {
            const read = startDocumentRead();
            const data = await api.listDocuments();
            setDocuments(data.documents || [], read);
        } catch (err) {
            // The periodic refresh shows the cancelled row on its next pass.
            log.doc.warn('Could not refresh the documents after cancelling', err);
        }
    }, [documents, setDocuments, t]);

    const handleReindex = useCallback(async (id: string) => {
        if (reindexingIds.has(id)) return; // guard against double-click
        const doc = documents.find((d) => d.id === id);
        log.doc.info(`Reindexing document: ${doc?.filename || id}`);
        if (doc?.error_kind === 'embedder_missing') {
            setUploadError(null);
            setActionError(null);
        }
        setReindexingIds((s) => new Set(s).add(id));
        try {
            await api.reindexDocument(id);
            log.doc.info(`Reindex complete for: ${doc?.filename || id}`);
        } catch (err) {
            const msg = err instanceof Error ? err.message : String(err);
            log.doc.error(`Reindex failed for: ${doc?.filename || id}`, err);
            const kind = (err as { reason?: string } | null)?.reason;
            setUploadError({ filename: doc?.filename || id, error: msg, kind });
        } finally {
            // Refresh regardless of outcome so the updated status / last_error
            // shows even when the retry failed again.
            try {
                const read = startDocumentRead();
                const data = await api.listDocuments();
                setDocuments(data.documents || [], read);
            } catch (e) {
                log.doc.error('Failed to refresh documents after reindex', e);
            }
            setReindexingIds((s) => {
                const next = new Set(s);
                next.delete(id);
                return next;
            });
        }
    }, [documents, setDocuments, reindexingIds]);

    const handleAttachDoc = useCallback(async (docId: string) => {
        const name = documents.find((d) => d.id === docId)?.filename || docId;
        setNotice('');
        try {
            await attachToTarget(docId, name);
        } catch (err) {
            log.doc.error(`Failed to attach ${name} to ${targetChatName}`, err);
            setUploadError({
                filename: name,
                error: `Not attached to ${targetChatName}: ${err instanceof Error ? err.message : err}`,
            });
        }
    }, [documents, attachToTarget, targetChatName]);

    const handleFolderSubmit = useCallback(async (e: React.FormEvent) => {
        e.preventDefault();
        const typed = cleanPastedPath(folderPath);
        if (!typed) return;
        log.doc.info(`Indexing from path input: ${typed}`);
        const added = await uploadFile(typed, typed.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || 'file');
        if (added) setFolderPath('');
    }, [folderPath, uploadFile]);

    const renderDocStatus = (doc: Document) => {
        const status = doc.indexing_status || 'complete';
        const startTime = indexingStartTimes.current.get(doc.id);
        const indexedTime = doc.indexed_at ? formatTimestamp(doc.indexed_at, t) : '';
        const indexedTimeFull = doc.indexed_at ? formatFullTimestamp(doc.indexed_at, t) : '';

        switch (status) {
            case 'indexing':
            case 'pending': {
                const jobFile = folderJobFileAt(jobFiles, doc.filepath);
                if (jobFile) {
                    // Stop adding in the folder's list stops it; this row only says where it is.
                    return (
                        <div className="doc-indexing-status">
                            <span className="doc-indexing-label">
                                <StatusEyes act="read" />
                                {folderFileState(t, jobFile)}
                            </span>
                        </div>
                    );
                }
                const progress = progressById[doc.id];
                return (
                    <div className="doc-indexing-status">
                        {progress ? <IndexingProgress progress={progress} /> : (
                        <div className="doc-indexing-bar">
                            <div className="doc-indexing-bar-track">
                                <div className="doc-indexing-bar-fill" />
                            </div>
                            <span className="doc-indexing-label">
                                <StatusEyes act="read" />
                                {startTime ? t.hint(t('docs.indexingLabel'), elapsed(startTime)) : t('docs.indexing')}
                            </span>
                        </div>
                        )}
                        <button
                            className="btn-cancel"
                            onClick={(e) => { e.stopPropagation(); handleCancelIndexing(doc.id); }}
                            title={t('docs.cancelIndexing')}
                            aria-label={t('docs.cancelIndexingAria', { name: accessibleName(doc) })}
                        >
                            <StopCircle size={14} />
                            {t('docs.cancel')}
                        </button>
                    </div>
                );
            }
            case 'failed': {
                const hint = failureHint(t, doc.error_kind);
                const serverReason = serverFailureText(doc.error_kind, t);
                const waiting = waitsForServerReturn(doc.error_kind);
                const lastError = serverReason ?? (doc.last_error && localizeDiskFull(t, doc.last_error));
                const reason = lastError ? splitFailureReason(lastError) : null;
                return (
                    <div className="doc-failure">
                        <div className="doc-indexing-status">
                            <span
                                className={waiting ? 'doc-status-badge doc-status-waiting' : 'doc-status-badge doc-status-failed'}
                                title={lastError || undefined}
                                aria-label={lastError ? t(waiting ? 'docs.waitingAria' : 'docs.failedAria', { error: lastError }) : t('docs.indexingFailed')}
                            >
                                <AlertCircle size={12} /> {hint ? t('docs.cantRead') : waiting ? t('docs.waiting') : t('docs.failed')}
                            </span>
                            <button
                                className={hint ? 'btn-retry btn-retry-quiet' : 'btn-retry'}
                                onClick={(e) => { e.stopPropagation(); handleReindex(doc.id); }}
                                title={hint ? t('docs.retryTitleFix') : t('docs.retryTitle')}
                                aria-label={t('docs.retryAria', { name: accessibleName(doc) })}
                                disabled={reindexingIds.has(doc.id) || docsOff}
                            >
                                <RefreshCcw size={hint ? 12 : 14} />
                                {reindexingIds.has(doc.id) ? t('docs.retrying') : t('docs.retry')}
                            </button>
                        </div>
                        {hint && <p className="doc-failure-hint">{hint}</p>}
                        {/* The hint already says what's wrong; the raw reason is for whoever asks. */}
                        {hint && reason && (
                            <details className="doc-failure-reason">
                                <summary>{t('docs.technicalDetails')}</summary>
                                <p>{[reason.summary, reason.more].filter(Boolean).join('\n')}</p>
                            </details>
                        )}
                        {!hint && reason && (reason.more ? (
                            <details className="doc-failure-reason">
                                <summary>{reason.summary}</summary>
                                <p>{reason.more}</p>
                            </details>
                        ) : (
                            <p className="doc-failure-reason">{reason.summary}</p>
                        ))}
                        {!reason && !hint && (
                            <p className="doc-failure-reason">{t('docs.noReason')}</p>
                        )}
                    </div>
                );
            }
            case 'cancelled':
                return (
                    <span className="doc-status-badge doc-status-cancelled">
                        <StopCircle size={12} /> {t('docs.cancelled')}
                    </span>
                );
            case 'missing':
                return (
                    <span className="doc-status-badge doc-status-missing">
                        <AlertCircle size={12} /> {t('docs.missing')}
                    </span>
                );
            default: {
                const usage = usageText(doc);
                return (
                    <span className="doc-meta">
                        <span className="doc-meta-items">
                            {/* The span, not the bdi, carries the dot, so it sits on the UI's own side. */}
                            <span><bdi dir="ltr">{formatSize(doc.file_size)}</bdi></span>
                            {indexedTime && (
                                <span className="doc-timestamp" title={t('docs.indexedAt', { time: indexedTimeFull })}>
                                    {indexedTime}
                                </span>
                            )}
                            {usage && <span className="doc-usage">{usage}</span>}
                        </span>
                    </span>
                );
            }
        }
    };

    const inThisChat = (doc: Document) => (currentSession
        ? !!currentSession.document_ids?.includes(doc.id)
        : draftDocumentIds.includes(doc.id));

    /** Which other chats a readable document is in; its group already says whether it's in this one. */
    const usageText = (doc: Document): string => {
        const here = !!currentSession?.document_ids?.includes(doc.id);
        const others = Math.max((doc.sessions_using ?? 0) - (here ? 1 : 0), 0);
        if (here) return others > 0 ? t.plural('docs.meta.alsoIn', others) : '';
        if (others > 0) return t.plural('docs.meta.inChats', others);
        if (draftDocumentIds.includes(doc.id)) return currentSession ? t('docs.meta.next') : '';
        return t('docs.meta.none');
    };

    // What this chat searches first, then the rest of the library.
    const names = new Set<string>();
    const duplicates = new Set<string>();
    for (const doc of shownDocs) {
        const name = doc.filename.toLowerCase();
        if (names.has(name)) duplicates.add(name);
        names.add(name);
    }
    const folderHint = (doc: Document) => duplicates.has(doc.filename.toLowerCase()) ||
        (filterText && !doc.filename.toLowerCase().includes(filterText)) ? visibleName(folderOf(doc)) : '';
    const accessibleName = (doc: Document) => [visibleName(doc.filename), folderHint(doc)].filter(Boolean).join(' · ');

    const hereDocs = shownDocs.filter(inThisChat);
    const otherDocs = shownDocs.filter((d) => !inThisChat(d));
    const groups = [
        { key: 'here', title: currentSession ? t('docs.group.here') : t('docs.group.next'), docs: hereDocs },
        { key: 'other', title: hereDocs.length > 0 ? t('docs.group.other') : t('docs.group.all'), docs: otherDocs },
    ].filter((group) => group.docs.length > 0).map((group) => {
        const matching = group.docs.filter(matchesFilter);
        const limit = limits[group.key] ?? LIBRARY_PAGE;
        // Keep failed and in-progress files reachable while the library updates.
        let firstHidden = -1;
        let nextLimit = limit;
        let more = 0;
        const visible = matching.filter((doc, i) => {
            if (i < limit || isIndexing(doc.indexing_status) || doc.indexing_status === 'failed') return true;
            if (firstHidden < 0) firstHidden = i;
            if (more < LIBRARY_PAGE) {
                more++;
                nextLimit = i + 1;
            }
            return false;
        });
        return { ...group, docs: visible, total: matching.length, more, firstHidden, nextLimit };
    });

    return (
        <div ref={dialogRef} className="modal-overlay" onClick={() => setShowDocLibrary(false)} role="dialog" aria-modal="true" aria-label={t('docs.title')}>
            <div className="modal-panel doc-modal" onClick={(e) => e.stopPropagation()}>
                <div className="modal-header">
                    <h3>{t('docs.title')}</h3>
                    <button className="btn-icon" onClick={() => setShowDocLibrary(false)} aria-label={t('docs.close')}>
                        <X size={18} />
                    </button>
                </div>

                <div className="modal-body">
                    {docsOff && (
                        <div className="doc-features-off" role="status">
                            <p>{t('docs.offInFeatures')}</p>
                            <button
                                type="button"
                                className="btn-secondary"
                                onClick={() => { setShowDocLibrary(false); openSettings('features'); }}
                            >
                                {t('docs.openFeatures')}
                            </button>
                        </div>
                    )}
                    {currentSessionId ? (
                        <div className="doc-target">
                            <label className="doc-target-choice">
                                {t('docs.addTo')}
                                <select
                                    value={target}
                                    onChange={(e) => { setTarget(e.target.value as 'chat' | 'next'); setNotice(''); }}
                                >
                                    <option value="chat">{t.bare('docs.thisChat', { chat: targetChatName })}</option>
                                    <option value="next">{t.bare('docs.nextChat')}</option>
                                </select>
                            </label>
                        </div>
                    ) : hereDocs.length === 0 && (
                        <div className="doc-target">{t('docs.group.next')}</div>
                    )}

                    {/* Drop zone: the one primary way in. Supported formats live in its tooltip. */}
                    <div
                        className={`drop-zone ${isDragOver ? 'drag-over' : ''} ${isUploading ? 'uploading' : ''} ${documents.length > 0 ? 'drop-zone-compact' : ''} ${docsOff ? 'is-off' : ''}`}
                        title={t('docs.dropHint')}
                        onDragOver={(e) => { e.preventDefault(); if (!docsOff) setIsDragOver(true); }}
                        onDragLeave={() => setIsDragOver(false)}
                        onDrop={handleDrop}
                        onClick={() => { if (!isUploading && !docsOff) fileInputRef.current?.click(); }}
                    >
                        <input ref={fileInputRef} type="file" multiple hidden onClick={(e) => e.stopPropagation()} onChange={handlePickedFiles} />
                        <div
                            className="drop-zone-target"
                            role="button"
                            aria-description={t('docs.dropHint')}
                            tabIndex={isUploading || docsOff ? -1 : 0}
                            aria-disabled={docsOff || isUploading || undefined}
                            onKeyDown={(e) => {
                                if (!isUploading && !docsOff && (e.key === 'Enter' || e.key === ' ')) {
                                    e.preventDefault();
                                    fileInputRef.current?.click();
                                }
                            }}
                        >
                            {isUploading ? (
                                <>
                                    <StatusEyes act="read" />
                                    <p>{uploadStatus}</p>
                                </>
                            ) : (
                                <>
                                    <Upload size={28} strokeWidth={1.5} aria-hidden="true" />
                                    <p>{t('docs.drop')}</p>
                                </>
                            )}
                        </div>
                        <button
                            type="button"
                            className="btn-primary drop-zone-browse"
                            disabled={docsOff || isUploading}
                            onClick={(e) => { e.stopPropagation(); openFileBrowserFromLibrary(); }}
                            title={t('docs.browseTitle')}
                        >
                            <Search size={14} />
                            {t('docs.browse')}
                        </button>
                    </div>

                    {/* By path: the secondary way in, and the only one that takes a folder's subfolders. */}
                    <form className="path-input-form" onSubmit={handleFolderSubmit}>
                        <label className="path-label" htmlFor={pathInputId}>{t('docs.pathLabel')}</label>
                        <div className="path-input-row">
                            <FolderOpen size={16} className="path-icon" aria-hidden="true" />
                            <input
                                id={pathInputId}
                                type="text"
                                className="path-input"
                                value={folderPath}
                                onChange={(e) => setFolderPath(e.target.value)}
                                placeholder={examplePath()}
                                dir="auto"
                                disabled={docsOff}
                            />
                            <button type="submit" className="btn-secondary" disabled={!folderPath.trim() || isUploading || docsOff}>
                                {t('docs.index')}
                            </button>
                            <label className="path-subfolders">
                                <input
                                    type="checkbox"
                                    checked={includeSubfolders}
                                    onChange={(e) => setIncludeSubfolders(e.target.checked)}
                                    disabled={docsOff}
                                />
                                {t('docs.includeSubfolders')}
                            </label>
                        </div>
                    </form>

                    {notice && <p className="doc-target-notice" role="status">{notice}</p>}

                    {folderJob && <FolderIndexProgress job={folderJob} onCancel={cancelFolderJob} />}

                    {/* Upload error toast */}
                    {uploadError && (
                        <UploadErrorToast
                            filename={uploadError.filename}
                            error={uploadError.error}
                            status={uploadError.status}
                            kind={uploadError.kind}
                            onDismiss={() => setUploadError(null)}
                        />
                    )}

                    {loadError && documents.length > 0 && (
                        <div className="doc-folder-notice doc-action-error" role="alert">
                            <AlertCircle size={14} />
                            <span>{t('docs.loadFailed', { error: requestErrorParam(loadError.err) })}</span>
                            <button type="button" className="btn-secondary" onClick={loadDocuments}>
                                {t('docs.loadRetry')}
                            </button>
                        </div>
                    )}

                    {actionError && (
                        <div className="doc-folder-notice doc-action-error" role="alert">
                            <AlertCircle size={14} />
                            <span>{actionError}</span>
                            <button className="btn-icon-sm" onClick={() => setActionError(null)} aria-label={t('docs.dismissError')}>
                                <X size={12} />
                            </button>
                        </div>
                    )}

                    {pendingRemoval && !pendingRemoval.expired && (
                        <div key={pendingRemoval.id} className="doc-folder-notice doc-removed-notice" role="status">
                            <Trash2 size={14} />
                            <span>{t('docs.removed', { name: pendingRemoval.name })}</span>
                            {/* The Remove button just left with its row; keep keyboard focus in the dialog. */}
                            <button type="button" className="doc-undo" onClick={undoRemoval} autoFocus>
                                <Undo2 size={12} /> {t('docs.undo')}
                            </button>
                        </div>
                    )}

                    {folderNotice && (
                        <div className="doc-folder-notice" role="status">
                            <CheckCircle size={14} />
                            <span>{folderNotice}</span>
                            <button className="btn-icon-sm" onClick={() => setFolderNotice(null)} aria-label={t('docs.dismissFolder')}>
                                <X size={12} />
                            </button>
                        </div>
                    )}

                    {/* Only files that need attention earn a summary line. */}
                    {failedDocs.length > 0 && (
                        <div className="doc-stats">
                            <span>{countText(t, 'docs.count', shownCount - failedDocs.length)}</span>
                            {unreadableCount > 0 && (
                                <span className="doc-stats-failed">{countText(t, 'docs.unreadable', unreadableCount)}</span>
                            )}
                            {serverWaitCount > 0 && (
                                <span className="doc-stats-failed doc-stats-server">{t.plural('docs.serverWaiting', serverWaitCount)}</span>
                            )}
                            {retryCount > 0 && (
                                <span className="doc-stats-failed">{t.plural('docs.needsRetry', retryCount)}</span>
                            )}
                        </div>
                    )}

                    {documents.length > FILTER_AFTER && (
                        <div className="doc-filter">
                            <Search size={14} className="doc-filter-icon" aria-hidden="true" />
                            <input
                                type="search"
                                className="doc-filter-input"
                                value={filter}
                                onChange={(e) => { setFilter(e.target.value); setLimits({}); }}
                                placeholder={t('docs.filterPlaceholder')}
                                aria-label={t('docs.filterAria')}
                            />
                        </div>
                    )}
                    {filterText && shownDocs.length > 0 && groups.every((group) => group.total === 0) && (
                        <p className="doc-filter-empty">{t('docs.filterNone', { text: filter.trim() })}</p>
                    )}

                    {/* Document list */}
                    <div className="doc-list">
                        {loadError && documents.length === 0 && (
                            <div className="empty-docs doc-load-error" role="alert">
                                <AlertCircle size={32} strokeWidth={1} />
                                <p>{t('docs.loadFailed', { error: requestErrorParam(loadError.err) })}</p>
                                <button type="button" className="btn-secondary" onClick={loadDocuments}>
                                    {t('docs.loadRetry')}
                                </button>
                            </div>
                        )}
                        {documents.length === 0 && !isUploading && !loadError && (
                            <div className="empty-docs">
                                <FileText size={32} strokeWidth={1} />
                                <p>{t('docs.empty')}</p>
                                <span>{t('docs.emptyHint')}</span>
                            </div>
                        )}
                        {groups.map((group) => (
                            <section key={group.key} className="library-group" hidden={group.total === 0} aria-label={group.title}>
                                <h4 className="library-group-title">{group.title}{group.total > LIBRARY_PAGE && <> · <bdi dir="ltr">{group.total}</bdi></>}</h4>
                                {group.docs.map((doc) => (
                                    <div key={doc.id} className={`doc-row ${doc.indexing_status === 'indexing' ? 'doc-row-indexing' : ''}`}>
                                        <div className="doc-row-head">
                                            <FileText size={16} strokeWidth={1.75} className="doc-row-icon" aria-hidden="true" />
                                            <div className="doc-info">
                                                <DocName name={visibleName(doc.filename)} />
                                                {folderHint(doc) && <bdi className="doc-folder-hint">{folderHint(doc)}</bdi>}
                                            </div>
                                            <div className="doc-row-actions">
                                                {doc.filepath && (
                                                    <button
                                                        className="btn-icon-sm doc-open-folder"
                                                        onClick={() => handleOpenFolder(doc.filepath, doc.filename)}
                                                        title={t('docs.openFolder', { path: visibleName(doc.filepath) })}
                                                        aria-label={t('docs.openFolderAria', { name: accessibleName(doc) })}
                                                    >
                                                        <FolderOpen size={14} />
                                                    </button>
                                                )}
                                                {doc.indexing_status === 'complete' &&
                                                 !(targetSessionId
                                                    ? currentSession?.document_ids?.includes(doc.id)
                                                    : draftDocumentIds.includes(doc.id)) && (
                                                    <button
                                                        className="btn-icon-sm doc-attach"
                                                        disabled={docsOff}
                                                        onClick={() => handleAttachDoc(doc.id)}
                                                        title={targetSessionId ? t('docs.useIn', { chat: targetChatName }) : t('docs.useNext')}
                                                        aria-label={targetSessionId
                                                            ? t('docs.attachAria', { name: accessibleName(doc), chat: targetChatName })
                                                            : t('docs.attachNextAria', { name: accessibleName(doc) })}
                                                    >
                                                        <MessageSquarePlus size={14} />
                                                    </button>
                                                )}
                                                {doc.indexing_status !== 'indexing' && doc.indexing_status !== 'pending' && (
                                                    <button
                                                        className="btn-icon-sm doc-delete"
                                                        onClick={() => handleDeleteDoc(doc.id)}
                                                        title={t('docs.remove')}
                                                        aria-label={t('docs.removeAria', { name: accessibleName(doc) })}
                                                    >
                                                        <Trash2 size={14} />
                                                    </button>
                                                )}
                                            </div>
                                        </div>
                                        {/* Under the name and the actions both, so the muted line gets the row's full width. */}
                                        {renderDocStatus(doc)}
                                    </div>
                                ))}
                                {group.more > 0 && (
                                    <button type="button" className="btn-secondary library-more" onClick={(event) => {
                                        const section = event.currentTarget.parentElement;
                                        setLimits((prev) => ({ ...prev, [group.key]: group.nextLimit }));
                                        requestAnimationFrame(() => {
                                            section?.querySelectorAll<HTMLElement>('.doc-row')[group.firstHidden]
                                                ?.querySelector<HTMLButtonElement>('button:enabled')?.focus();
                                        });
                                    }}>
                                        {t('out.more', { n: group.more })}
                                    </button>
                                )}
                            </section>
                        ))}
                    </div>
                </div>
            </div>
        </div>
    );
}
