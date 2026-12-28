// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { BookOpen, ChevronDown, ChevronRight, FileClock, FilePlus2, Files, FileText, FileWarning, X } from 'lucide-react';
import { Popover } from './Popover';
import { editInterrupted, editingDraft, forgetInterrupted, keepInterrupted, type Interrupted } from '../utils/interruptedDrafts';
import { AgentRecovery } from './AgentRecovery';
import { BrowserPaneToggle } from './browser-pane/BrowserPane';
import { Composer } from './Composer';
import { useDraftFolder } from './FolderChip';
import { InternetChip, useDraftInternetItem } from './InternetChip';
import { RunModeChip } from './RunModeChip';
import { NpuBackdrop } from './NpuBackdrop';
import { PermissionModeChip } from './PermissionModeChip';
import { DraftMemoryChip, PrivateChip, useDraftPrivateItem } from './PrivateChip';
import { readSkillsForResearch, researchNeedsSkills, ResearchChip, useResearchItem, useResearchMode, withResearch } from './ResearchChip';
import { expandDesktopCommands, hasGaiaBrowserCommand } from '../utils/builtinCommands';
import { browserPaneApi, useBrowserPaneStore } from '../stores/browserPaneStore';
import { useHoldComposer } from '../workspace/composer';
import { useWorkStore } from '../stores/workStore';
import { restoreProject, takeDraftProject, useRecoveryProject } from '../workspace/projectLink';
import { duplicateFolders, readyFile } from '../workspace/workModel';
import { isIndexing } from '../utils/documentLibrary.core';
import { DraftProject } from '../workspace/DraftProject';
import { DayCards } from '../workspace/DayCards';
import { QuickTour, type TourStop } from './QuickTour';
import { useAttachments } from '../hooks/useAttachments';
import { useCheckedSubmit, type FileReview } from '../hooks/useCheckedSubmit';
import { DraftReview } from './DraftReview';
import { useWarmUp, type WarmUpProgress } from '../hooks/useWarmUp';
import * as api from '../services/api';
import { mayBeStarting } from '../services/statusPoll';
import { type DraftBrowser, draftChoices, researchOn, restoreDraftChoices, startDocumentRead, useChatStore } from '../stores/chatStore';
import { usePickedElementsStore } from '../stores/pickedElementsStore';
import { displayModelName, useModelNames, useModelStore } from '../stores/modelStore';
import * as messageQueue from '../utils/messageQueue';
import { setVisibleInterval } from '../utils/visibleInterval';
import { log } from '../utils/logger';
import { requestErrorParam, requestErrorText } from '../utils/requestErrors';
import { FlagshipMissing } from '../utils/newTask';
import { durationMs, prefersReducedMotion } from '../utils/motion';
import { deviceLabel } from '../utils/modelLabels';
import type { AgentProblem, Document, StartScreen } from '../types';
import { StartEyes } from './StartEyes';
import './NewChat.css';
import { useSavedDraft } from '../hooks/useSavedDraft';
import { NEW_CHAT_DRAFT_KEY, isTemporaryDraft, type takeNewChatDraft, updateDraftChoices, writeSavedDraft } from '../utils/savedDraft';
import { ref, type MessageKey } from '../i18n/registry';
import { tEn, useT, type Translate } from '../i18n/useT';
import { visibleName } from './CalendarApproval';

/** Ties a pending creation to the box that requested it, even after navigation. */
export interface ChatOrigin extends DraftBrowser {
    readonly active: boolean;
    project?: string;
    /** Submitted while the first request waits, in the order entered. */
    readonly followUps: string[];
    departed?: ReturnType<typeof takeNewChatDraft>;
    sessionId?: string;
    memoryOnly?: boolean;
}

interface NewChatProps {
    /**
     * Creates the chat and sends the first message; rejects with the reason it could not.
     * Resolves false when the chat was made but the message was not sent (it says why itself).
     */
    onSend: (text: string, origin: ChatOrigin) => Promise<boolean | void>;
    onPrefillUsed?: () => void;
    onWorkChat?: (id: string) => void;
    onFilesAdded?: () => void;
    /** Text to start the message box with, e.g. a task picked at the end of setup. */
    initialText?: string;
    /** Changes each time New chat is chosen, so the box takes focus even when already shown. */
    focusRequest?: number;
    /** Changes each time New chat is chosen, so attached files clear without unmounting NewChat. */
    clearAttachmentsRequest?: number;
    /** The flagship isn't installed: the top notice offers it, and a refused send points there while it shows. */
    agentMissing?: boolean;
    /** The box opens holding a first message the missing agent refused elsewhere (Personalize, setup, files). */
    agentRefused?: boolean;
    /** Supplied once when the user asks for the tour at the end of setup. */
    tourRequest?: () => void;
}

/** How often the start screen is asked for again while the assistant is unavailable. */
export const START_RETRY_MS = 15_000;
/** How long the starter row waits, unseen, for this PC's tasks before it shows the examples instead. */
export const STARTERS_WAIT_MS = 3_000;

/** A warm-up shorter than this finishes unseen, rather than flashing "0s". */
export const WARM_UP_SHOWN_AFTER_S = 2;

export function greeting(now: Date = new Date(), t: Translate = tEn): string {
    const h = now.getHours();
    const part = h < 5 ? 'evening' : h < 12 ? 'morning' : h < 18 ? 'afternoon' : 'evening';
    return t(`newChat.greeting.${part}`);
}

const DEVICE_KEYS: Record<string, MessageKey> = { gpu: 'device.gpu', npu: 'device.npu', cpu: 'device.cpu' };

export function warmUpLine({ seconds, model, device }: WarmUpProgress, t: Translate = tEn): string {
    if (!model) return t('newChat.warmup.ready', { s: seconds });
    const name = displayModelName(model);
    const where = device ? DEVICE_KEYS[device] : undefined;
    if (where) return t('newChat.warmup.loadingOn', { model: name, where: ref(where), s: seconds });
    // A device the labels don't know yet still reads in English rather than vanishing.
    const raw = deviceLabel(device);
    return raw
        ? t('newChat.warmup.loadingOn', { model: name, where: raw, s: seconds })
        : t('newChat.warmup.loading', { model: name, s: seconds });
}

/** The assistant didn't start: one plain sentence, a retry, and the full error behind Details. */
function AssistantUnavailable({ detail, onRetry }: { detail: string; onRetry: () => void }) {
    const t = useT();
    const [open, setOpen] = useState(false);
    return (
        <div className="new-chat-note">
            <p>
                {t('newChat.assistantUnavailable')}{' '}
                <button type="button" className="link-btn" onClick={onRetry}>{t('newChat.tryAgain')}</button>
            </p>
            <button type="button" className="new-chat-details" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
                <ChevronRight size={12} className={open ? 'is-open' : ''} aria-hidden="true" /> {t('newChat.details')}
            </button>
            {open && <pre className="new-chat-details-text">{detail}</pre>}
        </div>
    );
}

/** Hold every indexed library document for the chat about to be created. */
function attachWholeLibrary() {
    const { documents, draftDocumentIds, addDraftDocuments } = useChatStore.getState();
    const held = new Set(draftDocumentIds);
    addDraftDocuments(documents
        .filter((d) => d.indexing_status === 'complete' && !held.has(d.id))
        .map((d) => d.id));
}

// The library stays in the composer. Show counts and "Attach all" only on request.
const LibraryChoice = memo(function LibraryChoice({ disabled }: { disabled: boolean }) {
    const t = useT();
    const documents = useChatStore((s) => s.documents);
    const ids = useChatStore((s) => s.draftDocumentIds);
    const openLibrary = useChatStore((s) => s.setShowDocLibrary);
    const [open, setOpen] = useState(false);
    const anchor = useRef<HTMLButtonElement>(null);
    const close = useCallback(() => setOpen(false), []);
    const held = new Set(ids);
    const available = documents.filter((d) => d.indexing_status === 'complete' && !held.has(d.id));
    const n = available.length;
    if (!n) return null;
    return <span className="day-library">
        <button type="button" className="day-library-button" ref={anchor} title={t('work.libraryMenu')}
            aria-expanded={open} disabled={disabled} onClick={() => setOpen(!open)}>
            <Files size={14} />{t.bare('work.inLibrary')}<ChevronDown size={13} />
        </button>
        <Popover open={open && !disabled} onClose={close} anchor={anchor} label={t('work.libraryMenu')} placement="below" align="end">
            <p className="day-library-detail">
                {ids.length ? t.plural('newChat.docs.more', n) : t.plural('newChat.docs.library', n)}
            </p>
            <button type="button" className="popover-item" onClick={() => { close(); openLibrary(true); }}>
                <Files size={15} />{t('work.libraryMenu')}
            </button>
            <button type="button" className="popover-item" onClick={() => { close(); attachWholeLibrary(); }}>
                <FilePlus2 size={15} />
                {n === 1 ? <bdi>{t('newChat.docs.attachIt')} · {available[0].filename}</bdi> : t('newChat.docs.attachAll', { n })}
            </button>
        </Popover>
    </span>;
});

/** Attached documents shown before the rest fold behind "+N more". */
export const DOCS_SHOWN = 5;

/**
 * A chat searches only the documents attached to it: show what this one will
 * get, and offer the rest of the library.
 */
const LibraryDocuments = memo(function LibraryDocuments({ hideOffer, missing }: { hideOffer: boolean; missing: WaitingFile[] }) {
    const t = useT();
    const [expanded, setExpanded] = useState(false);
    const documents = useChatStore((s) => s.documents);
    const draftIds = useChatStore((s) => s.draftDocumentIds);
    const library = useWorkStore(s => missing.length ? s.library : 'ready');
    const uploadNames = useChatStore(s => missing.length ? s.draftUploadNames : null);
    const removeDraftDocument = useChatStore((s) => s.removeDraftDocument);
    const setShowDocLibrary = useChatStore((s) => s.setShowDocLibrary);
    const held = new Set(draftIds);
    const selected = documents.filter((d) => held.has(d.id));
    const attached = selected.filter(readyFile);
    const labels = selected.length ? duplicateFolders(documents) : new Map<string, string>();
    // Keep selected files visible. Defer the unrelated library offer during a tour.
    const n = hideOffer ? 0 : documents.filter((d) => d.indexing_status === 'complete' && !held.has(d.id)).length;
    // Names are only kept for the attached files in this mounted composer.
    // If the library changes, keep a removable chip until the user decides.
    const lastNames = useRef(new Map<string, string>());
    const label = (d: Document) => {
        const suffix = labels.get(d.id);
        return visibleName(d.filename) + (suffix ? ' · ' + visibleName(suffix) : '');
    };
    useLayoutEffect(() => {
        for (const id of lastNames.current.keys()) if (!held.has(id)) lastNames.current.delete(id);
        for (const d of selected) lastNames.current.set(d.id, label(d));
    });
    if (!draftIds.length && !n) return null;
    const hint = missing.length && library === 'ready' ? fileHint(missing) : null;
    const hidden = draftIds.length - DOCS_SHOWN;
    const missingShown = expanded ? missing : missing.slice(0, DOCS_SHOWN);
    const shown = expanded || hidden <= 0 ? attached : attached.slice(0, DOCS_SHOWN - missingShown.length);
    return (
        <div className="new-chat-docs">
            {hint && hint !== 'work.waitForFiles' && <p className="new-chat-error" role="alert">
                {t(hint)}
                {hint === 'work.fixAttachments' && <> <button type="button" className="link-btn"
                    onClick={() => setShowDocLibrary(true)}>{t('sidebar.documents')}</button></>}
            </p>}
            {draftIds.length > 0 && (
                <ul
                    id="new-chat-doc-list"
                    className={`new-chat-doc-list${expanded ? ' is-expanded' : ''}`}
                    aria-label={t('newChat.docs.forChat')}
                >
                    {missingShown.map(({ id, file }, i) => {
                        const name = file ? label(file) : lastNames.current.get(id) ?? visibleName(uploadNames?.get(id) ?? '#' + (i + 1));
                        const status = file?.indexing_status;
                        const message = library === 'checking' ? 'work.state.checking' : isIndexing(status) ? 'docs.indexingLabel' :
                            status === 'failed' ? 'docs.indexingFailed' : status === 'cancelled' ?
                                'docs.cancelled' : 'work.missingAttachment';
                        const Icon = message === 'docs.indexingLabel' || message === 'work.state.checking' ? FileClock : FileWarning;
                        return <li key={id} className="new-chat-doc is-missing" title={name}>
                            <Icon size={14} aria-hidden="true" />
                            <span>{library !== 'failed' && <>{t(message)} · </>}<bdi>{name}</bdi></span>
                            <button type="button" className="new-chat-doc-remove"
                                onClick={() => removeDraftDocument(id)} aria-label={t('newChat.docs.dontAttach', { name })}>
                                <X size={12} aria-hidden="true" />
                            </button>
                        </li>;
                    })}
                    {shown.map((d) => (
                        <li key={d.id} className="new-chat-doc" title={visibleName(d.filepath)}>
                            <FileText size={12} aria-hidden="true" />
                            <span dir="ltr">{label(d)}</span>
                            <button
                                type="button"
                                className="new-chat-doc-remove"
                                onClick={() => removeDraftDocument(d.id)}
                                aria-label={t('newChat.docs.dontAttach', { name: visibleName(d.filename) }) +
                                    (labels.has(d.id) ? ' · ' + visibleName(labels.get(d.id)!) : '')}
                            >
                                <X size={12} aria-hidden="true" />
                            </button>
                        </li>
                    ))}
                </ul>
            )}
            {hidden > 0 && (
                <button
                    type="button"
                    className="link-btn new-chat-doc-toggle"
                    aria-expanded={expanded}
                    aria-controls="new-chat-doc-list"
                    onClick={() => setExpanded((v) => !v)}
                >
                    {expanded ? t('newChat.docs.fewer') : t('newChat.docs.hidden', { n: hidden })}
                </button>
            )}
            {n > 0 && (
                <p className="new-chat-note">
                    {attached.length
                        ? t.plural('newChat.docs.more', n)
                        : t.plural('newChat.docs.library', n)}{' '}
                    <button type="button" className="link-btn" onClick={attachWholeLibrary}>
                        {n === 1 ? t('newChat.docs.attachIt') : t('newChat.docs.attachAll', { n })}
                    </button>
                    {n > 1 && (
                        <>
                            {' · '}
                            <button type="button" className="link-btn" onClick={() => setShowDocLibrary(true)}>
                                {t('newChat.docs.choose')}
                            </button>
                        </>
                    )}
                </p>
            )}
        </div>
    );
});

/** First-run setup failed: say so before the first message fails with the same error. */
function SetupFailed({ error }: { error: string }) {
    const t = useT();
    const openSettings = useChatStore((s) => s.openSettings);
    return (
        <div className="new-chat-setup-failed" role="alert">
            <p className="new-chat-setup-failed-title">{t('newChat.setupFailed.title')}</p>
            <p className="new-chat-setup-failed-error">{error}</p>
            <p>
                {t('newChat.setupFailed.hint')}{' '}
                <button type="button" className="link-btn" onClick={() => openSettings('model')}>{t('newChat.setupFailed.choose')}</button>
            </p>
        </div>
    );
}

/** Only a complete, current list can prove deletion. The composer, chat
 * and Documents all share this list, including replies still in flight. */
function useDraftLibrary(check?: Interrupted) {
    const [attempt, setAttempt] = useState(0);
    const [result, setResult] = useState<{ item: Interrupted; snapshot?: { documents: Document[]; kept: string[] } }>();
    const documents = useChatStore((s) => check ? s.documents : null);
    const loaded = useRef(false);
    useEffect(() => {
        setResult(undefined);
        if (!check && loaded.current) return;
        let active = true;
        const before = useChatStore.getState().documents;
        const read = startDocumentRead();
        api.listDocuments()
            .then(({ documents, total }) => {
                if (!active) return;
                if (useChatStore.getState().documents !== before) {
                    if (check) setAttempt(n => n + 1);
                    return;
                }
                if (!Array.isArray(documents) || (check && documents.length !== total)) {
                    throw new Error('Incomplete document list');
                }
                if (!useChatStore.getState().setDocuments(documents, read)) {
                    if (check) setAttempt(n => n + 1);
                    return;
                }
                loaded.current = true;
                if (check) {
                    const available = new Set(documents.map(d => d.id));
                    const kept = check.choices.draftDocumentIds.filter(id => available.has(id));
                    setResult({ item: check, snapshot: { documents, kept } });
                }
            })
            .catch((err) => {
                if (!active) return;
                log.api.warn('Could not verify the document library', err);
                if (check) setResult({ item: check });
            });
        return () => { active = false; };
    }, [check, attempt]);
    const snapshot = check && result?.item === check ? result.snapshot : undefined;
    const stale = !!snapshot && snapshot.documents !== documents;
    useEffect(() => {
        if (stale) setAttempt(n => n + 1);
    }, [stale]);
    const waiting = !!check && (result?.item !== check || stale);
    const failed = !!check && !waiting && !snapshot;
    const kept = !stale ? snapshot?.kept : undefined;
    const missing = kept && kept.length !== check?.choices.draftDocumentIds.length;
    return { waiting, failed, kept, missing, retry: () => setAttempt(n => n + 1) };
}

type WaitingFile = { id: string; file?: Document };

function unavailableFiles(ids: string[], documents: Document[] | null) {
    const waiting: WaitingFile[] = [];
    if (!ids.length) return waiting;
    const library = new Map(documents?.map(d => [d.id, d]));
    for (const id of ids) {
        const file = library.get(id);
        if (!file || !readyFile(file)) waiting.push({ id, file });
    }
    return waiting;
}

function fileHint(waiting: WaitingFile[]) {
    if (waiting.some(({ file }) => file?.indexing_status === 'failed')) return 'work.fixAttachments';
    if (waiting.some(({ file }) => !isIndexing(file?.indexing_status))) return 'work.checkAttachments';
    return 'work.waitForFiles';
}

/** An empty chat: a greeting and the composer over the NPU backdrop. Created on the first message. */
export function NewChat({ onSend, onWorkChat, onPrefillUsed, onFilesAdded, initialText = '', focusRequest = 0, clearAttachmentsRequest = 0, agentMissing = false, agentRefused: heldRefused = false, tourRequest }: NewChatProps) {
    const t = useT();
    const researchMode = useResearchMode(null);
    const starting = useChatStore(mayBeStarting);
    const download = useChatStore((s) => s.systemStatus?.download_progress ?? null);
    // Moot once chats run in the cloud or a local model has loaded after all.
    const setupError = useChatStore((s) => (s.systemStatus?.model_loaded ? null : s.systemStatus?.setup_error ?? null));
    const remote = useModelStore((s) => !!s.active?.remote);
    const draftPrivate = useChatStore((s) => s.draftPrivate);
    const interrupted = useChatStore((s) => s.unsentDrafts[0]);
    const compactLibrary = useWorkStore((s) => s.desk?.mode === 'personal' || s.desk?.mode === 'hidden');
    const selected = useChatStore((s) => s.draftDocumentIds);
    const hasLibraryFiles = selected.length > 0;
    const checking = useWorkStore(s => hasLibraryFiles ? s.library : 'ready');
    const draftLibrary = useChatStore(s => hasLibraryFiles ? s.documents : null);
    const missing = useMemo(() => unavailableFiles(selected, draftLibrary), [selected, draftLibrary]);
    // Always ask before restoring an earlier message and its file or browser context.
    const [text, setText] = useSavedDraft(NEW_CHAT_DRAFT_KEY, initialText, draftPrivate);
    useEffect(() => useChatStore.subscribe((now, prev) => {
        const active = editingDraft();
        if (!active || now.draftPrivate) return;
        if (now.draftPermissionMode !== prev.draftPermissionMode ||
            now.draftPermissionModeChosen !== prev.draftPermissionModeChosen ||
            now.draftInternet !== prev.draftInternet || now.draftFolder !== prev.draftFolder ||
            now.draftDocumentIds !== prev.draftDocumentIds || researchOn(now, null) !== researchOn(prev, null)) {
            updateDraftChoices(draftChoices());
        }
    }), []);
    const textNowRef = useRef(text);
    textNowRef.current = text;
    const [error, setError] = useState<string | null>(null);
    const [review, setReview] = useState<FileReview | null>(null);
    const [agentRefused, setAgentRefused] = useState(heldRefused);
    const [sending, setSending] = useState(false);
    const [start, setStart] = useState<StartScreen | null>(null);
    const [startError, setStartError] = useState<string | null>(null);
    // A start screen that never answers must not leave the starter row blank for good.
    const [startSlow, setStartSlow] = useState(false);
    const [agentProblem, setAgentProblem] = useState<AgentProblem | null>(null);
    // A message sent while the chosen agent can't start: it stays in the box.
    const [keptForAgent, setKeptForAgent] = useState(false);
    const inputRef = useRef<HTMLTextAreaElement | null>(null);
    const [tour, setTour] = useState<TourStop | null>(tourRequest ? 'prompt' : null);
    // Setup opens New chat and the tour in one action. Only a later request
    // to start a new chat should dismiss that tour.
    const seenFocus = useRef(tourRequest ? focusRequest : 0);
    useEffect(() => { tourRequest?.(); }, [tourRequest]);
    const changeTour = (step: TourStop | null) => {
        setTour(step);
        if (!step) inputRef.current?.focus();
    };
    const innerRef = useRef<HTMLDivElement | null>(null);
    const moveFrom = useRef<number | undefined>(undefined);
    const moveComposer = useCallback((next: boolean) => {
        moveFrom.current = innerRef.current?.getBoundingClientRect().top;
        setSending(next);
    }, []);
    const composerRef = useRef<HTMLDivElement | null>(null);
    const attachments = useAttachments();
    const picked = usePickedElementsStore((s) => s.chips.length > 0);
    const hasLocalFiles = attachments.attachments.length > 0 || picked;
    useHoldComposer(hasLocalFiles || sending);
    const drafting = !!text;
    const hasProject = useWorkStore(s => !!s.draftProject);
    useEffect(() => {
        useWorkStore.setState({ drafting });
        if (!drafting || draftPrivate) takeDraftProject();
        return () => useWorkStore.setState({ drafting: false });
    }, [drafting, draftPrivate]);
    useLayoutEffect(() => {
        if (hasLocalFiles) onFilesAdded?.();
    }, [hasLocalFiles, onFilesAdded]);
    const warming = useWarmUp();
    useModelNames();

    const live = useRef(true);
    // A background retry leaves the current reason up until there is a new answer.
    const loadStart = useCallback((retrying = false) => {
        if (!retrying) setStartError(null);
        api.getStartScreen()
            .then((s) => {
                if (!live.current) return;
                setStart(s);
                setStartError(s.skills_error ?? null);
                setAgentProblem(s.agent_problem ?? null);
                if (!s.agent_problem) setKeptForAgent(false);
            })
            .catch((err) => {
                log.api.warn('New-chat start screen unavailable', err);
                if (live.current) setStartError(requestErrorText(err));
            });
    }, []);

    useEffect(() => {
        live.current = true;
        loadStart();
        return () => { live.current = false; };
    }, [loadStart]);

    useEffect(() => {
        const timer = window.setTimeout(() => setStartSlow(true), STARTERS_WAIT_MS);
        return () => window.clearTimeout(timer);
    }, []);

    // The assistant may still be starting: keep asking while the reason is on screen.
    useEffect(() => {
        if (!startError) return;
        return setVisibleInterval(() => loadStart(true), START_RETRY_MS);
    }, [startError, loadStart]);

    // Set before any re-render, so keypresses landing in the same tick are held too.
    const sendingRef = useRef(false);
    // Sent while the chat was still being created: they wait in its queue, never dropped.
    const heldRef = useRef<string[]>([]);
    useLayoutEffect(() => {
        if (!sending) return;
        usePickedElementsStore.setState({ opening: true });
        return () => usePickedElementsStore.setState({ opening: false });
    }, [sending]);
    const send = useCallback(async (message: string, draft = '') => {
        if (!message) return;
        if (sendingRef.current) {
            // As typed: the attachments still belong to the first message.
            if (!draft) return;
            heldRef.current.push(draft);
            setText('');
            return;
        }
        // A skill lookup can have finished after a cross-window deletion.
        const current = useChatStore.getState();
        if (current.draftDocumentIds.length && (useWorkStore.getState().library !== 'ready' ||
            unavailableFiles(current.draftDocumentIds, current.documents).length)) return;
        sendingRef.current = true;
        moveComposer(true);
        setError(null);
        setAgentRefused(false);
        const memoryOnly = isTemporaryDraft(NEW_CHAT_DRAFT_KEY);
        const recovery = editingDraft();
        // Cleared now, so anything typed while the chat is created is a new message.
        setText('');
        const choices = draftChoices();
        const origin: ChatOrigin = {
            memoryOnly,
            project: takeDraftProject(),
            get active() { return live.current; },
            followUps: heldRef.current,
            elements: usePickedElementsStore.getState().detach(),
        };
        const putBack = () => {
            // The first message already includes the upload links. Put back the
            // words alone so removing a chip also removes the file from the next send.
            const unsent = [draft, ...heldRef.current.splice(0), origin.departed?.text].filter(Boolean).join('\n\n');
            if (origin.active && !origin.departed) {
                if (origin.elements) usePickedElementsStore.getState().restore(null, origin.elements);
                if (recovery && unsent && !memoryOnly) editInterrupted(recovery);
                if (memoryOnly && unsent) writeSavedDraft(NEW_CHAT_DRAFT_KEY, unsent, true);
                if (origin.project && !origin.sessionId && unsent && !restoreProject(origin.project)) {
                    setError(error => [error, t('work.lostProject')].filter(Boolean).join(' '));
                }
                if (unsent) setText((current) => current ? `${unsent}\n\n${current}` : unsent);
            } else {
                // Never mix text from a departed composer into a replacement draft.
                const item = {
                    text: unsent, privateChat: draftPrivate || memoryOnly || !!origin.departed?.memoryOnly,
                    files: attachments.uploadedFiles(), pane: origin.pane, elements: origin.elements, choices,
                    project: !origin.sessionId && !memoryOnly && !draftPrivate ? origin.project : undefined,
                };
                const kept = keepInterrupted(item);
                useChatStore.setState((s) => ({ unsentDrafts: [...s.unsentDrafts, kept] }));
            }
        };
        try {
            const sent = await onSend(message, origin);
            const sessionId = origin.sessionId ?? (live.current ? useChatStore.getState().currentSessionId : null);
            if (sent === false && !sessionId) {
                // A model prompt was cancelled before there was a chat or queue.
                putBack();
                return;
            }
            attachments.clear();
            const held = heldRef.current.splice(0);
            if (held.length > 0 && sessionId) {
                // The chat is open now; if its first message never went out, the rest wait for Send again.
                const add = (items: messageQueue.QueuedMessage[], text: string) => sent === false
                    ? [...items, { ...messageQueue.item(text, 'failed'), error: messageQueue.FIRST_NOT_SENT_ERROR }]
                    : messageQueue.enqueue(items, text, 'queued');
                useChatStore.getState().updateQueue(sessionId, (q) => held.reduce(add, q));
            }
        } catch (err) {
            if (err instanceof FlagshipMissing) setAgentRefused(true);
            else setError(requestErrorText(err));
            putBack();
        } finally {
            sendingRef.current = false;
            moveComposer(false);
        }
    }, [attachments, onSend, t, draftPrivate, moveComposer]);

    const readingSkillsRef = useRef(false);
    const submit = useCallback(async (valid?: () => boolean) => {
        // It would only fail: the box keeps the message until the agent is back.
        if (agentProblem) {
            setKeptForAgent(true);
            return;
        }
        const typed = text.trim();
        const command = browserPaneApi() ? expandDesktopCommands(typed) : typed;
        if (browserPaneApi() && hasGaiaBrowserCommand(command)) {
            useBrowserPaneStore.getState().setOpen(true);
        }
        if (readingSkillsRef.current) return;
        if (researchNeedsSkills(typed, null)) {
            readingSkillsRef.current = true;
            setError(null);
            try {
                await readSkillsForResearch(typed, null);
            } catch (err) {
                setError(t('composer.researchSkillsUnavailable', { error: requestErrorParam(err) }));
                return;
            } finally {
                readingSkillsRef.current = false;
            }
            // Edited during the wait: the box now holds the message the user means, so it stays unsent.
            if (!live.current || textNowRef.current !== text || (valid && !valid())) return;
        }
        await send(attachments.compose(withResearch(command, null)), typed);
    }, [agentProblem, attachments, send, text, t]);

    useEffect(() => {
        if (focusRequest !== seenFocus.current) {
            seenFocus.current = focusRequest;
            setReview(null);
            setTour(null);
            inputRef.current?.focus();
        }
    }, [focusRequest]);

    const clearAttachments = attachments.clear;
    useEffect(() => {
        if (clearAttachmentsRequest) clearAttachments();
    }, [clearAttachmentsRequest, clearAttachments]);

    // A prompt put in the box (Try in a new chat) is added to, so typing starts after it.
    useEffect(() => {
        const el = inputRef.current;
        if (!initialText || !el) return;
        onPrefillUsed?.();
        el.focus();
        el.setSelectionRange(el.value.length, el.value.length);
    }, [initialText, onPrefillUsed]);

    // Read the two positions only when the composer moves. Routine edits
    // should neither flush the layout here nor interrupt a send in flight.
    const docked = sending;
    useLayoutEffect(() => {
        const el = innerRef.current;
        const before = moveFrom.current;
        moveFrom.current = undefined;
        if (!el || before === undefined || prefersReducedMotion() || typeof el.animate !== 'function') return;
        if (typeof el.getAnimations === 'function') el.getAnimations().forEach((a) => a.cancel());
        const dy = before - el.getBoundingClientRect().top;
        if (!dy) return;
        const easing = getComputedStyle(document.documentElement).getPropertyValue('--ease').trim();
        if (!easing) throw new Error('Motion token --ease is not set; check styles/index.css.');
        el.animate(
            [{ transform: `translateY(${dy}px)` }, { transform: 'none' }],
            { duration: durationMs('--duration-slow'), easing },
        );
    }, [docked]);

    const lastExample = useRef('');
    const fillPrompt = useCallback((prompt: string) => {
        const prev = lastExample.current;
        lastExample.current = prompt;
        setText((current) => {
            const draft = (prev && current.endsWith(prev) ? current.slice(0, -prev.length) : current).trimEnd();
            return draft ? `${draft}\n\n${prompt}` : prompt;
        });
        inputRef.current?.focus();
    }, [setText]);

    const downloading = download?.state === 'starting' || download?.state === 'downloading';
    const activity = sending ? 'sending' : downloading ? 'download' : starting || warming !== null ? 'loading' : 'idle';
    const setDraftPrivate = useChatStore((s) => s.setDraftPrivate);
    const folder = useDraftFolder(start?.working_folder, starting || sending);
    const research = useResearchItem(null, sending);
    const internet = useDraftInternetItem(sending);
    const privacy = useDraftPrivateItem(sending);
    const checkingMemory = !draftPrivate && privacy.checking && privacy.lastChecked !== null;
    // Removing a chip also forgets its old path. Reattaching that file later
    // starts a new selection, even if the library reused the same ID.
    useLayoutEffect(() => {
        if (!review) return;
        const held = new Set(selected);
        const remaining = new Map(review.versions);
        for (const id of remaining.keys()) if (!held.has(id)) remaining.delete(id);
        if (!remaining.size && (draftPrivate || review.memory === privacy.lastChecked)) setReview(null);
        else if (remaining.size !== review.versions.size) setReview({ ...review, versions: remaining });
    }, [review, selected, draftPrivate, privacy.lastChecked]);
    const submission = useCheckedSubmit({
        submit, text, uploads: attachments.attachments, focusRequest,
        checking: !sending && (checking === 'checking' || checkingMemory),
        blocked: !sending && (missing.length > 0 || checking === 'failed'),
        memory: draftPrivate ? null : privacy.lastChecked,
        review: (original) => {
            setReview(original);
            if (original) setError(null);
        },
    });
    const makePrivate = useCallback(() => {
        setDraftPrivate(true);
        inputRef.current?.focus();
    }, [setDraftPrivate]);
    const controls = useMemo(() => <>
        <PermissionModeChip sessionId={null} disabled={sending} /><RunModeChip />
        <DraftMemoryChip memory={privacy.memory} checking={privacy.checking} disabled={sending} />
        {compactLibrary && !tour && <LibraryChoice disabled={sending} />}
    </>, [compactLibrary, privacy.memory, privacy.checking, sending, tour]);
    const [reviewing, setReviewing] = useState(false);
    const library = useDraftLibrary(reviewing && interrupted?.choices.draftDocumentIds.length ? interrupted : undefined);
    const check = useRecoveryProject(reviewing && !!interrupted?.project && !draftPrivate && !interrupted.privateChat);
    const occupied = !!text || hasLocalFiles || hasLibraryFiles || hasProject;
    const cannotRestore = occupied || library.waiting || library.failed || check.waiting;
    const finishRecovery = (restore: boolean, withoutProject = false) => {
        if (!interrupted || sending || (restore && (cannotRestore || (check.failed && !withoutProject)))) return;
        if ((!restore || draftPrivate) && !forgetInterrupted(interrupted)) return setError(t('newChat.unsavedStorage'));
        if (restore) {
            const choices = library.kept ? { ...interrupted.choices, draftDocumentIds: library.kept } : interrupted.choices;
            restoreDraftChoices(choices, interrupted.privateChat);
            const link = withoutProject || draftPrivate || interrupted.privateChat ? undefined : interrupted.project;
            const project = restoreProject(link);
            if (!draftPrivate) editInterrupted({ ...interrupted, choices: draftChoices(), project });
            const warnings = [
                library.missing && t('newChat.unsentMissing'),
                link && !project && t('work.lostProject'),
            ].filter(Boolean);
            if (warnings.length) setError(warnings.join(' '));
            if (interrupted.privateChat) {
                writeSavedDraft(NEW_CHAT_DRAFT_KEY, interrupted.text, true);
            }
            if (interrupted.elements) usePickedElementsStore.getState().restore(null, interrupted.elements);
            attachments.restoreUploaded(interrupted.files);
            setText(interrupted.text);
        }
        if (interrupted.pane) useBrowserPaneStore.getState().finishDraft(interrupted.pane, restore ? null : undefined);
        setReviewing(false);
        useChatStore.setState((s) => ({ unsentDrafts: s.unsentDrafts.slice(1) }));
        inputRef.current?.focus();
    };

    return (
        <main className={`new-chat${docked ? ' is-docked' : ''}`} aria-label={t('newChat.label')} data-tour={tour ?? undefined}
            onKeyDown={(event) => {
                if (tour && event.key === 'Escape' && !event.defaultPrevented) {
                    event.stopPropagation();
                    changeTour(null);
                }
            }}>
            <NpuBackdrop
                activity={activity}
                progress={(download?.percent ?? 0) / 100}
                pulse={text.length}
                docked={docked}
                contentRef={innerRef}
                composerRef={composerRef}
            />
            <div className="new-chat-actions">
                {!docked && (
                    <button className="tour-open" type="button" aria-expanded={tour !== null} aria-label={t('tour.title')}
                        title={t('tour.title')} onClick={() => changeTour(tour ? null : 'prompt')}>
                        <BookOpen size={15} aria-hidden="true" /><span>{t('tour.title')}</span>
                    </button>
                )}
                <BrowserPaneToggle />
            </div>
            <div className="new-chat-inner" ref={innerRef}>
                <h1 className="new-chat-greeting" aria-hidden={docked}>
                    {!docked && <StartEyes text={text} />}
                    {greeting(new Date(), t)}
                </h1>
                {setupError && !remote && <SetupFailed error={setupError} />}
                {agentProblem && <AgentRecovery problem={agentProblem} onRetry={() => loadStart()} kept={keptForAgent} />}
                <div ref={composerRef}>
                    <Composer
                        value={text}
                        onChange={setText}
                        onSubmitStart={submission.onSubmitStart}
                        onSubmit={submission.onSubmit}
                        preparing={submission.preparing}
                        submitBlock={sending ? undefined : checking === 'failed' ? t('work.libraryFailed') :
                            missing.length ? t(fileHint(missing)) : submission.preparing ?
                                t(checkingMemory ? 'work.checkingMemory' : 'work.state.checking') : undefined}
                        creatingChat={sending}
                        attachments={attachments}
                        starting={starting}
                        autoFocus
                        inputRef={inputRef}
                        placeholder={researchMode ? t('composer.researchPlaceholder') : undefined}
                        centredIn={innerRef}
                        addItems={folder.item ? [folder.item] : undefined}
                        addSwitches={[research, internet, privacy]}
                        chips={(
                            <>
                                {folder.chips}
                                <ResearchChip sessionId={null} disabled={sending} />
                                <InternetChip disabled={sending} />
                                <PrivateChip on={draftPrivate} onOff={() => setDraftPrivate(false)} disabled={sending} />
                            </>
                        )}
                        status={controls}
                    />
                </div>
                {interrupted && !sending && (
                    <div className="new-chat-unsent">
                        <button type="button" aria-expanded={reviewing} onClick={() => setReviewing(!reviewing)}>
                            <ChevronRight size={14} aria-hidden="true" />{t('newChat.unsent')}
                            {interrupted.privateChat && <span>{t('composer.private')}</span>}
                        </button>
                        {reviewing && <>
                            <blockquote dir="auto">
                                {interrupted.text}
                                {interrupted.files.map((f) => <bdi key={f.id}><FileText size={14} aria-hidden="true" />{f.name}</bdi>)}
                            </blockquote>
                            {(interrupted.pane || interrupted.elements) && <p>{t('newChat.unsentBrowser')}</p>}
                            {!interrupted.saved && <p>{t('newChat.unsentWindow')}</p>}
                            {interrupted.choices.draftPermissionModeChosen && interrupted.choices.draftPermissionMode === 'full_access' &&
                                <p>{t('newChat.unsentFull')}</p>}
                            <p>{t(occupied ? 'newChat.unsentOccupied' : 'newChat.unsentHint')}</p>
                            {library.waiting && <p role="status">{t('newChat.unsentChecking')}</p>}
                            {library.failed && <p role="alert">{t('newChat.unsentFailed')}{' '}
                                <button type="button" className="link-btn" onClick={library.retry}>{t('agentNotice.retry')}</button>
                            </p>}
                            {library.missing && <p role="status">{t('newChat.unsentMissing')}</p>}
                            {check.waiting && <p role="status">{t('work.checkProject')}</p>}
                            {check.failed && <p role="alert">{t('work.checkFailed')}{' '}
                                <button type="button" className="link-btn" onClick={check.retry}>{t('agentNotice.retry')}</button>
                            </p>}
                            <div>
                                <button type="button" className="link-btn" disabled={cannotRestore} onClick={() => finishRecovery(true, check.failed)}>
                                    {t(check.failed ? 'work.withoutProject' : 'newChat.restoreDraft')}
                                </button>
                                <button type="button" className="link-btn" onClick={() => finishRecovery(false)}>{t('newChat.discardDraft')}</button>
                            </div>
                        </>}
                    </div>
                )}
                {folder.error && <p className="new-chat-error" role="alert">{folder.error}</p>}
                {folder.picker}
                <div className="day-attachments">
                    {!draftPrivate && <DraftProject />}
                    {checking === 'failed' && <p className="new-chat-error" role="alert">
                        {t('work.libraryFailed')}{' '}
                        <button type="button" className="link-btn"
                            onClick={() => window.dispatchEvent(new Event('gaia:check-work-files'))}>{t('agentNotice.retry')}</button>
                    </p>}
                    <LibraryDocuments hideOffer={tour !== null || compactLibrary} missing={missing} />
                </div>
                {review && <DraftReview original={review} memory={draftPrivate ? null : privacy.memory}
                    makePrivate={makePrivate} />}
                {warming !== null && !starting && warming.seconds >= WARM_UP_SHOWN_AFTER_S && (
                    <p className="new-chat-warmup" role="status">{warmUpLine(warming, t)}</p>
                )}
                {error && <p className="new-chat-error" role="alert">{error}</p>}
                {agentRefused && agentMissing && <p className="new-chat-error" role="alert">{t('agentNotice.sendRefused')}</p>}
                {/* Held unseen until the start screen answers, so examples don't flash up before this PC's tasks and nothing jumps. */}
                {tour && !docked ? (
                    <QuickTour stop={tour} onStep={changeTour} onExample={text || hasLocalFiles ? undefined : () => {
                        setText(t.bare('tour.prompt.example'));
                        changeTour('files');
                        inputRef.current?.focus();
                    }} />
                ) : (
                    <DayCards cards={start?.cards} pending={!start && !startError && !startSlow} onPick={fillPrompt}
                        disabled={sending} blocked={hasLocalFiles || hasLibraryFiles} personal={!draftPrivate && privacy.memory === 'on'}
                        checkingMemory={privacy.checking}
                        writing={hasLocalFiles || hasLibraryFiles || hasProject || !!review}
                        onOpen={onWorkChat ?? useChatStore.getState().setCurrentSession} />
                )}
                {!agentProblem && startError && <AssistantUnavailable detail={startError} onRetry={() => loadStart()} />}
            </div>
        </main>
    );
}
