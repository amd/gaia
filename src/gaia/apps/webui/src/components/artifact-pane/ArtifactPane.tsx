// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The document pane: a docked, resizable view of a file the chat wrote or
 * used, beside the chat. A Markdown or text document fills in while GAIA writes
 * it, follows the file on disk afterwards, and saves the user's edits, never
 * over a version of the file the user has not seen. Any other file is shown by
 * `FileView`.
 */

import { useCallback, useDeferredValue, useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type RefObject } from 'react';
import { AlertTriangle, Check, Copy, ExternalLink, FolderOpen, X } from 'lucide-react';
import {
    clampDocWidth, documentName, dropUnsavedDocument, isDocumentPath, keepUnsavedDocument, samePath, takeUnsavedDocument, useArtifactStore, useChatDocuments,
    DOC_DEFAULT_WIDTH, DOC_MAX_WIDTH, DOC_MIN_WIDTH, DOC_OVERLAY_QUERY, type LiveDocument,
} from '../../stores/artifactStore';
import { useChatStore } from '../../stores/chatStore';
import * as documents from '../../services/artifactApi';
import * as api from '../../services/api';
import { ApiError } from '../../services/api';
import { useSidewaysWheel } from '../../hooks/useSidewaysWheel';
import { useDockedResize } from '../../hooks/useDockedResize';
import { useMediaQuery } from '../../hooks/useMediaQuery';
import { openLayerCount, useEscapeToClose } from '../../hooks/useEscapeToClose';
import { useFocusTrap } from '../../hooks/useFocusTrap';
import { useCopyFeedback } from '../../hooks/useCopyFeedback';
import { requestErrorParam } from '../../utils/requestErrors';
import { fileKind } from '../../utils/fileKind';
import { mergeText } from '../../utils/mergeText';
import { log } from '../../utils/logger';
import { ErrorBoundary } from '../ErrorBoundary';
import { ImageViewer } from '../ImageViewer';
import { RenderedContent, type MarkdownFile } from '../MessageBubble';
import { visibleName } from '../CalendarApproval';
import { useT } from '../../i18n/useT';
import type { MessageKey } from '../../i18n/registry';
import type { DocumentContent } from '../../types/artifact';
import { lazyPage } from '../../utils/lazyPage';
import { StatusEyes } from '../StatusEyes';
import { FileSteps, stepFile, useAnswerFiles } from './FileSteps';
import { KIND_ICON } from './DocumentCard';
import { reasonOf, refusalText } from './refusals';
import './ArtifactPane.css';

const FileView = lazyPage(async () => (await import('./FileView')).default, { warm: false });

/** How long after the last keystroke an edit is saved. */
export const AUTOSAVE_MS = 800;

type Loaded =
    | { state: 'loading' }
    | { state: 'ready'; doc: DocumentContent }
    | { state: 'deleted'; doc: DocumentContent }
    | { state: 'failed'; error: unknown };

type Saving = 'idle' | 'saving' | 'saved' | 'failed';

/** One document: what is on disk, what the user has typed over it, and how the two stand. */
function useDocument(
    chat: string,
    path: string,
    editorRef: RefObject<HTMLTextAreaElement | null>,
    writing: boolean,
) {
    const refresh = useArtifactStore((s) => s.refresh);
    const flush = useArtifactStore((s) => s.flush);
    const [loaded, setLoadedState] = useState<Loaded>({ state: 'loading' });
    /** The user's text while it differs from the file's. */
    const [draft, setDraftState] = useState<string | null>(null);
    const [saving, setSaving] = useState<Saving>('idle');
    const [saveError, setSaveError] = useState<unknown>(null);
    /** The file's version on disk once it has moved past the one being edited. */
    const [conflict, setConflictState] = useState<string | null>(null);
    /** The newer version on disk was just folded into what the user is typing. */
    const [merged, setMerged] = useState(false);
    /** Where the caret belongs once a merge has changed the text under it. */
    const caretAfterMerge = useRef<{ start: number; end: number } | null>(null);

    // Refs hold what an async callback must read at the time it runs, not when it was made.
    const loadedRef = useRef(loaded);
    const draftRef = useRef(draft);
    const conflictRef = useRef(conflict);
    const setLoaded = (next: Loaded) => { loadedRef.current = next; setLoadedState(next); };
    const setDraft = (next: string | null) => { draftRef.current = next; setDraftState(next); };
    const setConflict = (next: string | null) => { conflictRef.current = next; setConflictState(next); };
    /** The text of the save in flight; one save runs at a time. */
    const inFlight = useRef<string | null>(null);
    const saveAgain = useRef(false);
    /** The newest version the watcher reported while a save was in flight. */
    const seenWhileSaving = useRef<string | null>(null);
    const mounted = useRef(true);
    const writingRef = useRef(writing);
    writingRef.current = writing;

    /** Read the file again. Unsaved text survives unless *discard* says the user gave it up. */
    const load = useCallback((discard = false) => {
        let current = true;
        documents.readDocument(chat, path)
            .then((doc) => {
                if (!current) return;
                const shown = loadedRef.current;
                const mine = draftRef.current;
                if (!discard && mine !== null && shown.state === 'ready') {
                    if (shown.doc.version === doc.version) return;
                    // The file changed under unsaved text. Edits to different lines both stand;
                    // edits to the same lines are the user's to settle, on the version they saw.
                    const both = mergeText(shown.doc.content, mine, doc.content);
                    if (both === null) {
                        setConflict(doc.version);
                        return;
                    }
                    const editor = editorRef.current;
                    caretAfterMerge.current = editor ? { start: both.locate(editor.selectionStart), end: both.locate(editor.selectionEnd) } : null;
                    setLoaded({ state: 'ready', doc });
                    setDraft(both.text === doc.content ? null : both.text);
                    setConflict(null);
                    setMerged(true);
                    return;
                }
                setLoaded({ state: 'ready', doc });
                if (discard || mine === null) {
                    setDraft(null);
                    setConflict(null);
                    setSaving('idle');
                    setSaveError(null);
                }
            })
            .catch((error) => {
                if (!current) return;
                log.ui.warn(`Could not open the document ${path}`, error);
                setLoaded({ state: 'failed', error });
            });
        return () => { current = false; };
    }, [chat, path, editorRef]);

    // Open: the file, plus anything typed here earlier that never reached the disk.
    useEffect(() => {
        mounted.current = true;
        // A live draft is not on disk yet; reading now only 404s until the tool finishes.
        if (writingRef.current) return;
        let current = true;
        const kept = takeUnsavedDocument(chat, path);
        documents.readDocument(chat, path)
            .then((doc) => {
                if (!current) return;
                setLoaded({ state: 'ready', doc });
                if (kept && kept.text !== doc.content) {
                    setDraft(kept.text);
                    if (kept.base !== doc.version) setConflict(doc.version);
                }
            })
            .catch((error) => {
                if (!current) return;
                log.ui.warn(`Could not open the document ${path}`, error);
                // A document still being written has no file yet; what was typed is kept for the retry.
                if (kept) keepUnsavedDocument(chat, path, kept);
                setLoaded({ state: 'failed', error });
            });
        return () => { current = false; };
    }, [chat, path]);

    // A tool wrote files, or a turn ended: what is on disk may be newer than what is shown.
    useEffect(() => {
        if (refresh === 0 || writing) return;
        // A read that failed, such as one made before the file existed, starts over without its error.
        if (loadedRef.current.state === 'failed') setLoaded({ state: 'loading' });
        return load();
    }, [refresh, writing, load]);

    const save = useCallback((baseVersion?: string) => {
        const text = draftRef.current;
        const cur = loadedRef.current;
        if (text === null || cur.state !== 'ready') return;
        // Only the user's answer to the conflict bar saves over a file that moved on.
        if (baseVersion === undefined && conflictRef.current !== null) return;
        if (inFlight.current !== null) {
            saveAgain.current = true;
            return;
        }
        inFlight.current = text;
        seenWhileSaving.current = null;
        if (mounted.current) {
            setSaving('saving');
            setSaveError(null);
        }
        documents.saveDocument(chat, path, text, baseVersion ?? cur.doc.version)
            .then((saved) => {
                dropUnsavedDocument(chat, path);
                if (!mounted.current) return;
                setLoaded({ state: 'ready', doc: { ...cur.doc, content: text, version: saved.version, size: saved.size, modified: saved.modified } });
                // Typing went on while the save was in flight: that text is still unsaved.
                if (draftRef.current === text) setDraft(null);
                setConflict(null);
                setSaving('saved');
                // Something other than this save changed the file meanwhile.
                if (seenWhileSaving.current !== null && seenWhileSaving.current !== saved.version) load();
            })
            .catch((error) => {
                if (!mounted.current) {
                    log.ui.error(`Could not save the document ${path} while leaving it; the text is kept for when it is reopened`, error);
                    return;
                }
                const reason = reasonOf(error);
                if (reason === 'conflict' && error instanceof ApiError && typeof error.body?.version === 'string') {
                    setConflict(error.body.version);
                    setSaving('idle');
                } else {
                    log.ui.error(`Could not save the document ${path}`, error);
                    setSaveError(error);
                    setSaving('failed');
                }
            })
            .finally(() => {
                inFlight.current = null;
                const again = saveAgain.current;
                saveAgain.current = false;
                if (again && mounted.current && draftRef.current !== null && conflictRef.current === null) save();
            });
    }, [chat, path, load]);

    const watched = loaded.state === 'ready' || loaded.state === 'deleted';
    useEffect(() => {
        if (!watched) return;
        return documents.watchDocument(chat, path, (event) => {
            const cur = loadedRef.current;
            if (cur.state !== 'ready' && cur.state !== 'deleted') return;
            if (event.type === 'deleted') {
                setLoaded({ state: 'deleted', doc: cur.doc });
                return;
            }
            if (event.type === 'error') {
                // The file can't be read any more; reading it again says why.
                if (draftRef.current === null) load();
                return;
            }
            if (inFlight.current !== null) {
                // Probably this save landing; settled against its version when it answers.
                seenWhileSaving.current = event.version;
                return;
            }
            if (cur.state === 'ready' && event.version === cur.doc.version) return;
            load();
        });
    }, [chat, path, watched, load]);

    // Autosave: once typing pauses, unless the file moved on in a way the user must settle.
    const doc = loaded.state === 'ready' ? loaded.doc : null;
    const version = doc?.version;
    useEffect(() => {
        if (draft === null || conflict !== null || version === undefined) return;
        const timer = setTimeout(() => save(), AUTOSAVE_MS);
        return () => clearTimeout(timer);
    }, [draft, conflict, version, save]);

    // A message was just sent: GAIA should start from what the user typed, not from a second ago.
    useEffect(() => {
        if (flush !== 0) save();
    }, [flush, save]);

    // Leaving with unsaved text: save it if that is allowed now, and keep it for the next open either way.
    useEffect(() => () => {
        mounted.current = false;
        const text = draftRef.current;
        const cur = loadedRef.current;
        if (text === null || cur.state !== 'ready') return;
        keepUnsavedDocument(chat, path, { text, base: cur.doc.version });
        save();
    }, [chat, path, save]);

    return {
        loaded,
        doc,
        draft,
        setDraft: (text: string) => { setDraft(doc && text === doc.content ? null : text); setSaving('idle'); setMerged(false); },
        saving,
        saveError,
        conflict,
        merged,
        caretAfterMerge,
        saveNow: () => save(),
        keepMine: () => { if (conflictRef.current) save(conflictRef.current); },
        useTheirs: () => { dropUnsavedDocument(chat, path); load(true); },
        retry: () => { setLoaded({ state: 'loading' }); load(); },
    };
}

/** The pictures the backend serves, which the full-size viewer steps through. */
const PICTURE = /\.(svg|png|jpe?g|gif|webp|bmp|ico|avif)$/i;

type View = 'preview' | 'edit';

function statusOf(doc: ReturnType<typeof useDocument>, writing: boolean, live: LiveDocument | undefined): { key: MessageKey; tone: 'live' | 'warn' | 'ok' | 'quiet' } | null {
    // An append's draft is only the new part, so say it is being added, not that the file is being rewritten.
    if (writing) return { key: live?.append ? 'docPane.status.appending' : 'docPane.status.writing', tone: 'live' };
    if (live?.status === 'stopped' && doc.loaded.state !== 'ready') return { key: 'docPane.status.stopped', tone: 'warn' };
    if (live?.status === 'declined' && doc.loaded.state !== 'ready') return { key: 'docPane.status.declined', tone: 'quiet' };
    if (doc.loaded.state === 'deleted') return { key: 'docPane.status.deleted', tone: 'warn' };
    if (doc.conflict) return { key: 'docPane.status.changedOnDisk', tone: 'warn' };
    if (doc.saving === 'failed') return { key: 'docPane.status.notSaved', tone: 'warn' };
    if (doc.saving === 'saving') return { key: 'docPane.status.saving', tone: 'quiet' };
    if (doc.merged) return { key: 'docPane.status.merged', tone: 'ok' };
    if (doc.draft !== null) return { key: 'docPane.status.unsaved', tone: 'quiet' };
    if (doc.saving === 'saved') return { key: 'docPane.status.saved', tone: 'ok' };
    return null;
}

function Body({ kind, text: latest, streaming, file }: { kind: 'markdown' | 'text'; text: string; streaming: boolean; file: MarkdownFile }) {
    // A draft arrives whole several times a second; rendering may lag a beat behind it.
    const deferred = useDeferredValue(latest);
    const text = streaming ? deferred : latest;
    if (kind === 'text') return <pre className="dp-plain" dir="auto">{text}{streaming && <span className="cursor" />}</pre>;
    return <RenderedContent content={text} sessionId={file.chat} showCursor={streaming} isStreaming={streaming} file={file} />;
}

/** Reasons a document can't be edited here that don't stop it from being read. */
const READ_INSTEAD = ['not_in_chat', 'too_large', 'not_text'];

function OpenFile({ chat, path, overlay, files, onFullSize }: { chat: string; path: string; overlay: boolean; files: readonly string[]; onFullSize: () => void }) {
    const [readInstead, setReadInstead] = useState<string | null>(null);
    const page = useArtifactStore((s) => (s.page && samePath(s.page.path, path) ? s.page.page : undefined));
    const writing = useArtifactStore((s) => !!s.turn[chat]?.some((d) => samePath(d.path, path)));
    // A document the chat only used becomes its own once this turn writes it.
    const edits = isDocumentPath(path) && (readInstead === null || (readInstead === 'not_in_chat' && writing));
    return edits
        ? <OpenDocument chat={chat} path={path} overlay={overlay} files={files} onReadInstead={setReadInstead} />
        : <FileView chat={chat} path={path} files={files} page={page} onFullSize={onFullSize} />;
}

interface OpenDocumentProps {
    chat: string;
    path: string;
    overlay: boolean;
    files: readonly string[];
    /** The document can only be read, for this reason. */
    onReadInstead: (reason: string) => void;
}

function OpenDocument({ chat, path, overlay, files, onReadInstead }: OpenDocumentProps) {
    const t = useT();
    const live = useArtifactStore((s) => {
        const cur = s.live[chat];
        return cur && samePath(cur.path, path) ? cur : undefined;
    });
    const editorRef = useRef<HTMLTextAreaElement>(null);
    const writing = live?.status === 'writing';
    const doc = useDocument(chat, path, editorRef, writing);
    const [view, setView] = useState<View>('preview');
    const [copyState, copy] = useCopyFeedback();
    const [actionError, setActionError] = useState<string | null>(null);
    const scrollRef = useRef<HTMLDivElement>(null);
    const stickRef = useRef(true);

    const kind = doc.doc?.kind ?? (/\.txt$/i.test(path) ? 'text' : 'markdown');
    const readOnlyReason = doc.doc?.read_only_reason ?? null;
    const editable = doc.loaded.state === 'ready' && readOnlyReason === null;
    // A draft that never reached the disk is shown as it was left, under its notice.
    const unsavedDraft = live && !writing && doc.loaded.state !== 'ready' ? live.text : null;
    const shown: string | null = writing ? live.text : unsavedDraft ?? doc.draft ?? doc.doc?.content ?? (doc.loaded.state === 'deleted' ? doc.loaded.doc.content : null);
    const status = statusOf(doc, writing, live);
    const name = visibleName(documentName(path));

    // Follow the text as it is written, unless the reader scrolled up to read.
    useLayoutEffect(() => {
        const el = scrollRef.current;
        if (el && writing && stickRef.current) el.scrollTop = el.scrollHeight;
    }, [writing, live?.text]);
    const onScroll = () => {
        const el = scrollRef.current;
        if (el) stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
    };

    // A merge changed the text under the caret: put the caret back where the user was typing.
    useLayoutEffect(() => {
        const caret = doc.caretAfterMerge.current;
        const editor = editorRef.current;
        if (!caret || !editor) return;
        doc.caretAfterMerge.current = null;
        editor.setSelectionRange(caret.start, caret.end);
    }, [doc.draft, doc.doc?.version, doc.caretAfterMerge]);

    // Leave Edit when it stops being possible, so nothing typed is silently dropped.
    useEffect(() => {
        if (view === 'edit' && !editable && doc.draft === null) setView('preview');
    }, [view, editable, doc.draft]);

    const onEditorKey = (e: ReactKeyboardEvent<HTMLTextAreaElement>) => {
        if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
            e.preventDefault();
            doc.saveNow();
        } else if (e.key === 'Escape' && !overlay) {
            e.stopPropagation();
            setView('preview');
        }
    };

    const reveal = () => {
        setActionError(null);
        api.openFileOrFolder(path, true).catch((err) => setActionError(t('sp.couldntOpen', { name, error: requestErrorParam(err) })));
    };

    const openInApp = () => {
        setActionError(null);
        api.openFileInApp(path, chat).catch((err) => setActionError(t('sp.couldntOpen', { name, error: requestErrorParam(err) })));
    };

    const failure = doc.loaded.state === 'failed' && !live ? reasonOf(doc.loaded.error) : null;
    useEffect(() => {
        if (failure !== null && READ_INSTEAD.includes(failure)) onReadInstead(failure);
    }, [failure, onReadInstead]);

    const failed = doc.loaded.state === 'failed' && !writing && live?.status !== 'stopped' && live?.status !== 'declined';
    return (
        <>
            <div className="dp-bar">
                <FileSteps chat={chat} path={path} files={files} />
                {status && (
                    <span className={`dp-status is-${status.tone}`}>
                        {status.tone === 'live' && <StatusEyes act="tool" />}
                        {status.tone === 'ok' && <Check size={12} aria-hidden="true" />}
                        {status.tone === 'warn' && <AlertTriangle size={12} aria-hidden="true" />}
                        {t(status.key)}
                    </span>
                )}
                <span className="dp-bar-space" />
                <div className="dp-views" role="group" aria-label={t('docPane.view.label')}>
                    <button type="button" className={`dp-view${view === 'preview' ? ' active' : ''}`} aria-pressed={view === 'preview'} onClick={() => setView('preview')}>
                        {t('docPane.view.preview')}
                    </button>
                    <button
                        type="button"
                        className={`dp-view${view === 'edit' ? ' active' : ''}`}
                        aria-pressed={view === 'edit'}
                        onClick={() => setView('edit')}
                        disabled={!editable || writing}
                        title={readOnlyReason ? t(`docPane.readOnly.${readOnlyReason}`) : undefined}
                    >
                        {t('docPane.view.edit')}
                    </button>
                </div>
                <button
                    type="button"
                    className="btn-icon-sm"
                    onClick={() => shown !== null && copy(shown)}
                    disabled={shown === null}
                    aria-label={t(copyState === 'copied' ? 'docPane.copied' : copyState === 'failed' ? 'docPane.copyFailed' : 'docPane.copy')}
                    title={t(copyState === 'copied' ? 'docPane.copied' : copyState === 'failed' ? 'docPane.copyFailed' : 'docPane.copy')}
                >
                    {copyState === 'copied' ? <Check size={15} /> : <Copy size={15} />}
                </button>
                <button type="button" className="btn-icon-sm" onClick={openInApp} disabled={doc.loaded.state !== 'ready'} aria-label={t('filePreview.openInApp')} title={t('filePreview.openInApp')}>
                    <ExternalLink size={15} />
                </button>
                <button type="button" className="btn-icon-sm" onClick={reveal} disabled={doc.loaded.state !== 'ready'} aria-label={t('sp.showInFolder')} title={t('sp.showInFolder')}>
                    <FolderOpen size={15} />
                </button>
            </div>

            {doc.conflict && (
                <div className="dp-notice is-warn" role="alert">
                    <span>{t('docPane.conflict.message')}</span>
                    <span className="dp-notice-actions">
                        <button type="button" className="btn-secondary dp-notice-btn" onClick={doc.keepMine}>{t('docPane.conflict.keepMine')}</button>
                        <button type="button" className="btn-secondary dp-notice-btn" onClick={doc.useTheirs}>{t('docPane.conflict.useTheirs')}</button>
                    </span>
                </div>
            )}
            {doc.saving === 'failed' && (
                <div className="dp-notice is-warn" role="alert">
                    <span>{refusalText(t, doc.saveError)}</span>
                    <span className="dp-notice-actions">
                        <button type="button" className="btn-secondary dp-notice-btn" onClick={doc.saveNow}>{t('docPane.saveAgain')}</button>
                    </span>
                </div>
            )}
            {writing && view === 'edit' && <p className="dp-notice" role="status">{t('docPane.paused')}</p>}
            {live?.status === 'stopped' && <p className="dp-notice is-warn" role="status">{t('docPane.stoppedNote')}</p>}
            {live?.status === 'declined' && <p className="dp-notice" role="status">{t('docPane.declinedNote')}</p>}
            {doc.loaded.state === 'deleted' && <p className="dp-notice is-warn" role="status">{t('docPane.deletedNote')}</p>}
            {readOnlyReason && view === 'preview' && <p className="dp-notice" role="status">{t(`docPane.readOnly.${readOnlyReason}`)}</p>}
            {actionError && <p className="dp-notice is-warn" role="alert">{actionError}</p>}

            <div className="dp-scroll" ref={scrollRef} onScroll={onScroll}>
                {failed ? (
                    <div className="dp-empty" role="alert">
                        <p>{refusalText(t, doc.loaded.state === 'failed' ? doc.loaded.error : null)}</p>
                        <span className="dp-notice-actions">
                            <button type="button" className="btn-secondary dp-notice-btn" onClick={doc.retry}>{t('docPane.retry')}</button>
                            <button type="button" className="btn-secondary dp-notice-btn" onClick={reveal}>{t('sp.showInFolder')}</button>
                        </span>
                    </div>
                ) : shown === null ? (
                    <p className="dp-empty" role="status">{t('docPane.loading')}</p>
                ) : view === 'edit' && !writing ? (
                    <textarea
                        ref={editorRef}
                        className="dp-editor"
                        dir="auto"
                        spellCheck={false}
                        value={shown}
                        readOnly={!editable}
                        data-claims-escape=""
                        aria-label={t('docPane.editorLabel', { name })}
                        onChange={(e) => doc.setDraft(e.target.value)}
                        onBlur={(e) => { if (doc.draft !== null && !doc.conflict && !e.currentTarget.closest('.document-pane')?.contains(e.relatedTarget)) doc.saveNow(); }}
                        onKeyDown={onEditorKey}
                    />
                ) : shown.trim() === '' ? (
                    <p className="dp-empty">{t('docPane.emptyDocument')}</p>
                ) : (
                    <div className="dp-page" dir="auto">
                        <Body kind={kind} text={shown} streaming={writing} file={{ chat, path, version: doc.doc?.version }} />
                    </div>
                )}
            </div>
        </>
    );
}

/** Says once when GAIA starts and finishes a document; the streaming text itself is never announced. */
function Announcer({ chat }: { chat: string }) {
    const t = useT();
    const live = useArtifactStore((s) => s.live[chat]);
    const [message, setMessage] = useState('');
    const lastRef = useRef<string | null>(null);
    useEffect(() => {
        if (live?.status === 'writing' && lastRef.current !== live.path) {
            lastRef.current = live.path;
            setMessage(t('docPane.announce.writing', { name: visibleName(documentName(live.path)) }));
        } else if (live?.status === 'stopped' || live?.status === 'declined') {
            lastRef.current = null;
        } else if (!live && lastRef.current) {
            setMessage(t('docPane.announce.ready', { name: visibleName(documentName(lastRef.current)) }));
            lastRef.current = null;
        }
    }, [live, t]);
    return <span className="dp-sr-only" role="status" aria-live="polite">{message}</span>;
}

/** Mounted beside the chat; renders the chat's pane while a document is open in it. */
export function ArtifactPane() {
    const t = useT();
    const chat = useChatStore((s) => s.currentSessionId);
    const docs = useChatDocuments(chat);
    const overlay = useMediaQuery(DOC_OVERLAY_QUERY);
    const overlayOpen = useArtifactStore((s) => s.overlayOpen);
    const width = useArtifactStore((s) => s.width);
    const setWidth = useArtifactStore((s) => s.setWidth);
    const paneRef = useRef<HTMLElement>(null);
    const closeRef = useRef<HTMLButtonElement>(null);
    const resize = useDockedResize({ width, setWidth, clamp: clampDocWidth, min: DOC_MIN_WIDTH, max: DOC_MAX_WIDTH, defaultWidth: DOC_DEFAULT_WIDTH });

    const open = !!chat && docs.active !== null && (overlay ? overlayOpen : docs.open);
    const close = useCallback(() => { if (chat) useArtifactStore.getState().close(chat); }, [chat]);
    useEscapeToClose(open && overlay, close);
    useFocusTrap(paneRef, open && overlay);
    // An overlay takes focus when it opens, as a dialog does, and hands it back.
    useEffect(() => {
        if (!(open && overlay)) return;
        const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
        closeRef.current?.focus();
        return () => { if (opener?.isConnected) opener.focus(); };
    }, [open, overlay]);

    const docked = open && !overlay;
    /** Set while a picture fills the window; kept here so stepping to the next one doesn't close it. */
    const [full, setFull] = useState<{ chat: string; stamp: number } | null>(null);
    const files = useAnswerFiles(chat ?? '', open ? docs.active : null);
    const asked = useArtifactStore((s) => s.asked);
    const seen = useRef(asked);
    const openerRef = useRef<HTMLElement | null>(null);
    // A file the user asked for takes the keyboard, so Esc closes it and the arrows step; one GAIA opens never does.
    useEffect(() => {
        if (seen.current === asked) return;
        seen.current = asked;
        const from = document.activeElement;
        if (!docked || paneRef.current?.contains(from) || from?.closest('.dp-toggle')) return;
        openerRef.current = from instanceof HTMLElement ? from : null;
        paneRef.current?.focus({ preventScroll: true });
    }, [asked, docked]);
    const onKeyDown = (e: ReactKeyboardEvent<HTMLElement>) => {
        if (e.defaultPrevented || !chat || docs.active === null) return;
        if (e.key === 'Escape' && docked && openLayerCount() === 0) {
            e.preventDefault();
            close();
            if (openerRef.current?.isConnected) openerRef.current.focus({ preventScroll: true });
        } else if ((e.key === 'ArrowLeft' || e.key === 'ArrowRight') && !e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey
            && openLayerCount() === (overlay ? 1 : 0)
            && !(e.target as Element).closest('input, textarea, audio, video, [role="separator"], .fv-source, .fv-table-wrap')) {
            if (files.length < 2) return;
            e.preventDefault();
            // Arrows point the way the layout runs: in a right-to-left page, left is "next".
            stepFile(chat, files, docs.active, (e.key === 'ArrowRight') !== (getComputedStyle(e.currentTarget).direction === 'rtl') ? 1 : -1);
        }
    };
    // Toasts and the update chip are fixed to the window; this keeps them clear of the pane.
    useEffect(() => {
        if (!docked) return;
        const root = document.documentElement;
        root.style.setProperty('--browser-pane-inset', `${resize.width}px`);
        return () => { root.style.removeProperty('--browser-pane-inset'); };
    }, [docked, resize.width]);

    const tabsRef = useRef<HTMLDivElement>(null);
    useSidewaysWheel(tabsRef, open && docs.active !== null);
    useEffect(() => {
        const row = tabsRef.current;
        if (!open || !row) return;
        const reveal = () => row.querySelector<HTMLElement>('.dp-tab.active')?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
        reveal();
        // Tabs settle after fonts load and the pane takes its width; keep the open one in view through that.
        if (typeof ResizeObserver === 'undefined') return;
        const observer = new ResizeObserver(reveal);
        observer.observe(row);
        for (const tab of Array.from(row.children)) observer.observe(tab);
        return () => observer.disconnect();
    }, [open, docs.active, docs.tabs.length]);

    if (!chat) return null;
    if (!open || docs.active === null) return <Announcer chat={chat} />;
    const active = docs.active;
    const pictures = files.includes(active) ? files.filter((p) => PICTURE.test(p)) : [active];
    return (
        <>
            {overlay && <div className="dp-backdrop" onClick={close} aria-hidden="true" />}
            <aside
                ref={paneRef}
                className={`document-pane ${overlay ? 'is-overlay' : 'is-docked'}`}
                style={overlay ? undefined : { width: resize.width }}
                aria-label={t('docPane.label')}
                role={overlay ? 'dialog' : 'complementary'}
                aria-modal={overlay ? true : undefined}
                tabIndex={-1}
                onKeyDown={onKeyDown}
            >
                {!overlay && <div className={`dp-resize${resize.dragging ? ' is-dragging' : ''}`} aria-label={t('docPane.resize')} {...resize.separatorProps} />}
                <header className="dp-header">
                    <div ref={tabsRef} className="dp-tabs" role="group" aria-label={t('docPane.tabs')}>
                        {docs.tabs.map((path) => {
                            const selected = samePath(path, active);
                            const name = visibleName(documentName(path));
                            const Icon = KIND_ICON[fileKind(path)];
                            return (
                                <span key={path} className={`dp-tab${selected ? ' active' : ''}`}>
                                    <button
                                        type="button"
                                        aria-current={selected ? 'true' : undefined}
                                        className="dp-tab-name"
                                        title={visibleName(path)}
                                        onClick={() => useArtifactStore.getState().show(chat, path)}
                                    >
                                        <Icon size={13} aria-hidden="true" />
                                        <span dir="ltr">{name}</span>
                                    </button>
                                    {docs.tabs.length > 1 && (
                                        <button type="button" className="dp-tab-close" onClick={() => useArtifactStore.getState().closeTab(chat, path)} aria-label={t('docPane.closeTab', { name })}>
                                            <X size={11} />
                                        </button>
                                    )}
                                </span>
                            );
                        })}
                    </div>
                    <button ref={closeRef} type="button" className="btn-icon-sm" onClick={close} aria-label={t('docPane.close')} title={t('docPane.close')}>
                        <X size={16} />
                    </button>
                </header>
                <ErrorBoundary area="document-pane" resetKey={`${chat}:${active}`}>
                    <OpenFile key={`${chat}:${active}`} chat={chat} path={active} overlay={overlay} files={files} onFullSize={() => setFull({ chat, stamp: Date.now() })} />
                </ErrorBoundary>
                <Announcer chat={chat} />
            </aside>
            {full?.chat === chat && PICTURE.test(active) && (
                <ImageViewer
                    images={pictures.map((p) => ({ src: documents.documentImageUrl(chat, p, full.stamp), name: visibleName(documentName(p)), drawing: /\.svg$/i.test(p) }))}
                    index={Math.max(0, pictures.indexOf(active))}
                    onIndex={(i) => useArtifactStore.getState().show(chat, pictures[i])}
                    onClose={() => setFull(null)}
                />
            )}
        </>
    );
}
