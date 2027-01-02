// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Suspense, useEffect, useLayoutEffect, useRef, useCallback, useState, useMemo, type CSSProperties } from 'react';
import { Activity, Edit3, Download, EyeOff, Folder, Upload, ArrowDown, FolderSearch } from 'lucide-react';
import { TurnAnnouncer } from './TurnAnnouncer';
import { MessageBubble, cleanToolCallContent } from './MessageBubble';
import { toolRowText } from './AgentActivity';
import { agentEventToStep } from '../utils/streamSteps';
import { answerLatencies } from '../utils/answerLatency';
import { applyStatusEvent, selectToolStatus } from '../utils/statusEvents';
import { carryMessageKeys, fromApiMessages, isEchoOfFailedTool, keepFailedReply, lastTurnMessage, keptAfterFailedResend, onlyFailureAfter, persistedQuestion, policyReceiptAnchor, resendStart, stripStreamingEnvelope } from '../utils/chatStream';
import { useChatStore } from '../stores/chatStore';
import { endingMood } from '../utils/gaiaEyes';
import { useBackendStore } from '../stores/backendStore';
import { useModelStore } from '../stores/modelStore';
import { useReadAloudStore } from '../stores/readAloudStore';
import { readsAloudWhenDone } from '../utils/autoReadAloud';
import { useReadAloudSettings } from '../hooks/useReadAloudSettings';
import { RecordingProgress } from './RecordingProgress';
import { ensureModel, modelKnownReady } from '../stores/modelNeededStore';
import { ensureSearchModel } from '../utils/ensureSearchModel';
import { useNotificationStore, selectSessionPermissionPrompt } from '../stores/notificationStore';
import { policyAlertNotification, showPermissionRequest, toolArgsUpdates, toolResultUpdates } from '../utils/toolEvents';
import * as api from '../services/api';
import { isStarting, mayBeStarting } from '../services/statusPoll';
import { refreshActiveRuns } from '../services/activeRuns';
import { backendReady, claimView, dispatchNext, idleByPoll, isBusyError, markActivity, requeueRefused, type QueuedSend, type SendOutcome } from '../services/queueDispatch';
import { log } from '../utils/logger';
import { isMediaFile } from '../utils/mediaFiles';
import { bugReportUrl } from './UnsupportedFeature';
import { DISK_FULL, diskFullRef } from '../utils/diskFull.core';
import { classifyChatError, isStreamInterrupted, mayStillFinish, MAX_STREAM_RECONNECTS, RECONNECT_DELAYS_MS, RUN_LOST_TEXT } from '../utils/streamErrors';
import { isAuthRequiredMessage } from './email/EmailConnectCta';
import { connectCardAccounts, connectCardProviders, hasConnectCard } from './render/ConnectAccountCard';
import { ConnectorRetryBanner } from './ConnectorRetryBanner';
import { answerQuestion, NeedsInputCard, QuestionGoneError, resolveTypedAnswer, waitingQuestionId } from './render/NeedsInputCard';
import type { Message, StreamEvent, AgentStep, RenderCardData, ContextUsage, SystemStatus } from '../types';

import './ChatView.css';
import { Composer } from './Composer';
import { RunModeChip } from './RunModeChip';
import { SessionFolderChip } from './FolderChip';
import { PermissionModeChip } from './PermissionModeChip';
import { readSkillsForResearch, researchNeedsSkills, ResearchChip, useResearchItem, useResearchMode, withResearch } from './ResearchChip';
import { usePickedElementsStore } from '../stores/pickedElementsStore';
import { expandDesktopCommands, hasGaiaBrowserCommand } from '../utils/builtinCommands';
import { browserPaneApi, resumeBrowserForSend, useBrowserPaneStore } from '../stores/browserPaneStore';
import { HistoryNotice } from './ChatNotices';
import { PermissionPrompt } from './PermissionPrompt';
import { QueuedMessages } from './QueuedMessages';
import { ContextMeter, ContextWarning } from './ContextMeter';
import { SpendMeter } from './SpendMeter';
import { TranscriptRow } from './TranscriptRow';
import { UndoBar } from './UndoBar';
import * as messageQueue from '../utils/messageQueue';
import type { QueuedMessage } from '../utils/messageQueue';
import { SessionPanel, SessionPanelToggle } from './session-panel/SessionPanel';
import { MoreMenu } from './MoreMenu';
import { useHeaderFit } from '../hooks/useHeaderFit';
import { PrivateChatButton } from './PrivateChatButton';
import { PrivateChip } from './PrivateChip';
import { useChatInternetItem } from './InternetChip';
import type { AddItem } from './AddMenu';
import { SessionDocsBar } from './SessionDocsBar';
import { ResourceMonitor, lastAnswerPlace } from './ResourceMonitor';
import { OfflineNotice } from './session-panel/OfflineNotice';
import { ExportErrorBar } from './ExportErrorBar';
import { useSessionPanelStore } from '../stores/sessionPanelStore';
import { useResourceMonitorStore } from '../stores/resourceMonitorStore';
import { useLiveSpeedStore } from '../stores/liveSpeedStore';
import { useAttachments } from '../hooks/useAttachments';
import { useAnswerComparison } from '../hooks/useAnswerComparison';
import { useContextUsage } from '../hooks/useContextUsage';
import { useSendFlight, useTranscriptRows } from '../hooks/useTranscriptRows';
import { useFollowScroll } from '../hooks/useFollowScroll';
import { useChatExport } from '../hooks/useChatExport';
import { CLAIMS_ESCAPE, isEscapeClaimed } from '../hooks/useEscapeToClose';
import { usePolicyToast } from '../hooks/usePolicyToast';
import { FLAGSHIP_AGENT_ID } from '../utils/newTask';
import { isPlaceholderTitle, shownTitle } from '../utils/sessionTitle';
import { laterTurns, lastSentMessage } from '../utils/editLast';
import { addDroppedFiles, showAddedDocuments } from '../utils/chatDocuments';
import { CHAT_FAILURE_TITLES } from '../utils/documentFailure';
import { requestErrorParam } from '../utils/requestErrors';
import { MAX_SESSION_TITLE_CHARS, RECONNECTING_PHASE } from '../utils/constants';
import { scrollBehavior } from '../utils/motion';
import { Presence } from './motion';
import { setVisibleInterval } from '../utils/visibleInterval';
import { useChatDraft } from '../hooks/useSavedDraft';
import { followSlideEvent, leaveSlideDraft, settleSlideDraft } from '../stores/slideDraftStore';
import { beginDocumentTurn, followDocumentEvent, leaveDocumentTurn, settleDocumentTurn } from '../stores/artifactStore';
import { DocumentPaneToggle } from './artifact-pane/DocumentPaneToggle';
import { browserOpening, chatDraftKey, clearSavedDraft, writeSavedDraft } from '../utils/savedDraft';
import { stripToolCallJson } from '../utils/toolCallJson';
import { type BrowserOpening, useOpeningMessage } from '../hooks/useOpeningMessage';
import { useMessageDeletion } from '../hooks/useMessageDeletion';
import { getT, useT } from '../i18n/useT';
import { STOP_GRACE_MS } from '../utils/turnEnding.core';
import { withVoiceTap, type VoiceTurnTap } from '../voice/turnTap';
import { useVoiceMode } from '../hooks/useVoiceMode';
import { questionTyped } from '../voice/controller';
import { useTurnTiming } from '../hooks/useTurnTiming';
import { VoiceScreen } from './voice/VoiceScreen';
import { describeFailedTurn } from '../utils/failedTurn';
import { reportUnexpected } from '../utils/unexpectedErrors';
import { TerminalToggle, useTerminalShortcut } from './terminal/TerminalToggle';
import { useTerminalStore } from '../stores/terminalStore';
import { TerminalPanelPage } from './terminal/terminalPanelPage';
import { openMessages } from '../services/messagePrefetch';

/** Events that only come after the agent got past a permission prompt. */
const RESOLVES_PROMPTS = new Set(['tool_start', 'tool_end', 'tool_result', 'permission_resolved']);
/** Same as ANSWER_CHECK_PHASE in sse_handler.py: a check's reply replaces the draft answer. */
const ANSWER_CHECK_PHASE = 'answer_check';

export { STOP_GRACE_MS };
/** How long Try again waits on the status before saying GAIA is still starting. */
export const RESEND_STATUS_LIMIT_MS = 10_000;

export { QUEUE_BUSY_WAIT_MS } from '../services/queueDispatch';

const NO_QUEUE: QueuedMessage[] = [];
const NO_STEPS: AgentStep[] = [];
const NO_CARDS: RenderCardData[] = [];

/** Notices by server message id: a refetch replaces messages, so they cannot live on them alone. */
const historyNotices = new Map<number, string>();

interface ChatViewProps {
    sessionId: string;
}

interface SendOptions {
    /** Re-subscribe to a run already in flight server-side. */
    attach?: boolean;
    /** Ask a question again: this shown message and all after it give way to the new turn, and return if it gets no answer. */
    replace?: { shownId: number; serverId: number | null };
    /** A message from the queue: already composed, and the composer stays as the user left it. */
    queued?: boolean;
    /** For a queued message: told once whether the server took it. */
    onQueuedOutcome?: (outcome: SendOutcome) => void;
    /** Re-attach attempt number for a stream that went silent. */
    reconnect?: number;
    /** Opens the chat, so it goes ahead of anything queued. */
    opening?: boolean;
    /** A desktop page cannot follow a send into a background text queue. */
    browser?: BrowserOpening;
    /** A voice turn: sent with `reply_style: "voice"`, and its stream is read aloud. The composer is left alone. */
    voice?: VoiceTurnTap;
}

/** How long the note about the closed resource strip stays up. */
export const RESOURCES_NOTE_MS = 12_000;

export function ChatView({ sessionId }: ChatViewProps) {
    const t = useT();
    const researchMode = useResearchMode(sessionId);
    const {
        sessions, messages, setMessages, addMessage, removeMessage, removeMessagesFrom, updateSessionInList,
        isStreaming, streamingContent, setStreaming, setStreamContent, clearStreamContent,
        agentSteps, addAgentStep, updateLastAgentStep, appendThinkingContent, updateLastToolStep, clearAgentSteps,
        cards, appendCard, clearCards,
        setDocuments, setShowFileBrowser, isLoadingMessages, setLoadingMessages,
    } = useChatStore();

    const addNotification = useNotificationStore((s) => s.addNotification);
    const notificationPanelVisible = useNotificationStore((s) => s.showPanel);
    const setNotificationPanelVisible = useNotificationStore((s) => s.setShowPanel);
    const setNotificationTypeFilter = useNotificationStore((s) => s.setTypeFilter);
    const pendingPrompt = useChatStore((s) => (s.pendingPrompt?.sessionId === sessionId ? s.pendingPrompt : null));
    const liveStatus = useChatStore((s) => s.liveStatus);
    const toolStatus = useChatStore(selectToolStatus);
    // While GAIA waits on a question, the message box answers it instead of queueing a new message.
    const answeringId = useChatStore((s) => waitingQuestionId(s.liveQuestions, sessionId));
    const { turnStartedAt, waitingOnUser, waitedMsRef } = useTurnTiming(sessionId, messages, isStreaming);

    const session = sessions.find((s) => s.id === sessionId);
    const sessionKnown = session !== undefined;
    const [input, setInput, consumeOpening] = useChatDraft(sessionId, session?.private, browserOpening(pendingPrompt));
    const inputNowRef = useRef(input);
    inputNowRef.current = input;
    const [editingTitle, setEditingTitle] = useState(false);
    const [titleDraft, setTitleDraft] = useState('');
    const [isDragOver, setIsDragOver] = useState(false);
    const [showScrollBtn, setShowScrollBtn] = useState(false);
    // Store agent steps snapshot for completed messages
    const attach = useAttachments();
    const { policyToast, showPolicyToast, dismissPolicyToast } = usePolicyToast();
    const [pendingReceiptScroll, setPendingReceiptScroll] = useState<string | null>(null);
    const { exportChat, exportError, clearExportError } = useChatExport(sessionId, session?.title);
    // Why the last rename, private toggle, drop or detach failed.
    const [actionError, setActionError] = useState<string | null>(null);
    useEffect(() => setActionError(null), [sessionId]);
    const handleDetachFailed = useCallback((name: string, err: unknown) => {
        setActionError(t('chat.detachFailed', { name, error: requestErrorParam(err) }));
    }, [t]);
    // A chat made by a retired agent (chat/doc/file/email) can be read but not continued.
    const retiredAgent = session?.agent_type && session.agent_type !== FLAGSHIP_AGENT_ID ? session.agent_type : null;

    const [liveHistoryNotice, setLiveHistoryNotice] = useState<string | null>(null);
    // Render keys that outlive a message's temporary id, and answers already on screen as the live bubble.
    const messageKeysRef = useRef(new Map<number, number>());
    const temporaryRepliesRef = useRef(new WeakSet<Message>());
    const settledIdsRef = useRef(new Set<number>());
    // Auto-read needs the saved choice before the first reply finishes.
    useReadAloudSettings();
    // Leaving the chat ends its reading; the stop button lives only in this view.
    useEffect(() => () => useReadAloudStore.getState().stop(), []);
    const messagesEndRef = useRef<HTMLDivElement>(null);
    const messagesScrollRef = useRef<HTMLDivElement>(null);
    const inputRef = useRef<HTMLTextAreaElement>(null);

    useTerminalShortcut();
    const terminalShown = useTerminalStore((s) => s.available && s.open && s.tabs.length > 0);
    const terminalOutbox = useTerminalStore((s) => s.outbox);
    // A command's result sent from the terminal becomes an attachment on the next message.
    useEffect(() => {
        if (!terminalOutbox) return;
        useTerminalStore.getState().takeOutbox();
        attach.addFiles([terminalOutbox.file]);
        setInput((current) => current.trim()
            ? current
            : getT()(terminalOutbox.failed ? 'terminal.prompt.failed' : 'terminal.prompt.ok'));
        inputRef.current?.focus();
    }, [terminalOutbox, attach.addFiles, setInput]);
    // Custom-caret tracking removed (was a 10×18 red glowing block that
    // blinked once per second — too distracting for an always-visible
    // text input). Native browser caret is plenty.
    const abortRef = useRef<AbortController | null>(null);
    /** When this view's own stream last ended; gates re-attaching (#5247). */
    const streamEndedAtRef = useRef(0);
    /** The view closed a turn the server never confirmed stopping; don't reopen it. */
    const gaveUpOnRunRef = useRef(false);
    /** Reconnects spent on the current turn's stream. */
    const reconnectsRef = useRef(0);
    /** A re-attach waiting out its delay; cleared when the chat changes or the turn stops. */
    const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
    // Stop keeps the stream open until the server's closing `done` arrives.
    const [stopping, setStopping] = useState(false);
    const stopRequestedRef = useRef(false);
    const stopTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
    const closeStoppedTurnLocallyRef = useRef<(() => void) | null>(null);
    const stepIdRef = useRef(0);
    /** The agent's own step number for the live turn, from its `step` events. */
    const toolOccurredRef = useRef(false);
    const sendMessageRef = useRef<(text?: string, options?: SendOptions) => Promise<boolean>>(async () => false);
    const checkingModelRef = useRef(false);
    /** A send is waiting on a check; the message is still in the box. */
    const [preparing, setPreparing] = useState(false);
    /** Where the text just sent was, until its message is drawn and flies from there. */
    const sentFromRef = useRef<DOMRect | null>(null);
    const readingSkillsRef = useRef(false);
    // Messages typed while a reply runs, kept per chat in the store, and whether the user stopped that reply.
    const queue = useChatStore((s) => s.messageQueues[sessionId] ?? NO_QUEUE);
    const setQueue = useCallback(
        (fn: (items: QueuedMessage[]) => QueuedMessage[]) => useChatStore.getState().updateQueue(sessionId, fn),
        [sessionId],
    );
    const stoppedHereRef = useRef<string | null>(null);
    const queueReturningToDraft = useChatStore((s) => s.queuesReturningToDraft.includes(sessionId));
    /** The running reply said up front that it can't take a message mid-turn. */
    const [followupsUnavailable, setFollowupsUnavailable] = useState(false);
    /** This view saw its chat's last turn end, so the queue need not wait for a poll to say so. */
    const observedEndRef = useRef(false);
    /** A queued message's send that the server has not yet taken; leaving the chat must not abort it. */
    const queuedSendPendingRef = useRef(false);
    const streamingRef = useRef(isStreaming);
    streamingRef.current = isStreaming;
    // Set briefly after a queued send found the chat still busy, so it waits before trying again.
    const queueHold = useChatStore((s) => !!s.queueHolds[sessionId]);
    // A model picked during the reply is applied first, so the queued message runs on it.
    const modelSwitching = useModelStore((s) => !!s.queued);

    // ── Streaming chunk buffer ──────────────────────────────────────
    // Buffer SSE chunks in a ref and flush to the store via rAF.
    // This limits React re-renders to ~60fps instead of once per chunk
    // (which can be hundreds/sec), dramatically reducing DOM mutations
    // and eliminating extension-triggered "runtime.lastError" floods.
    const streamBufferRef = useRef('');
    const streamRafRef = useRef<number | null>(null);
    const scrollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
    /** Timestamp of the last auto-scroll (used for throttling). */
    const lastScrollRef = useRef(0);
    /** True when the user is at (or near) the bottom of the messages list.
     *  Auto-scroll only fires when this is true, so scrolling up to read
     *  earlier messages won't be interrupted by new streaming content. */
    const isNearBottomRef = useRef(true);
    const { userScrolling, clearUserScroll, listProps: followListProps } =
        useFollowScroll(messagesScrollRef, isNearBottomRef, (dist) => setShowScrollBtn(dist > 200));

    // True once the user has navigated to another session. The store's
    // currentSessionId flips synchronously on switch (the displayed view lags
    // ~220ms behind it), so an in-flight stream callback can detect it's now
    // writing for a background session and bail before mutating shared state
    // (#1580).
    const isStale = useCallback(
        () => useChatStore.getState().currentSessionId !== sessionId,
        [sessionId],
    );

    const flushStreamBuffer = useCallback(() => {
        streamRafRef.current = null;
        if (isStale()) return; // don't flush into the now-active session's store
        if (streamBufferRef.current) {
            setStreamContent(streamBufferRef.current);
        }
    }, [setStreamContent, isStale]);

    // Load messages on mount, then poll for external changes (MCP, API)
    const lastMsgCountRef = useRef<number>(0);
    const { deletedMessage, deletingMsgId, handleDeleteMessage, undoDeleteMessage, flushMessageDelete, hasDeletes, revision: deleteRevision, lastFailure: deleteFailure } =
        useMessageDeletion(sessionId, isStale, setActionError);
    // What the running resend took off the screen, until its answer is in.
    const replacedRef = useRef<{ sessionId: string; rows: Message[]; retryOf?: number } | null>(null);
    const restoreReplaced = useCallback(() => {
        const replaced = replacedRef.current;
        replacedRef.current = null;
        if (!replaced || replaced.sessionId !== sessionId) return;
        const shown = useChatStore.getState().messages;
        const ids = new Set(shown.map((m) => m.id));
        const rows = replaced.rows.filter((m) => !ids.has(m.id));
        const asked = shown.map((m) => m.role).lastIndexOf('user');
        const at = asked < 0 ? shown.length : asked;
        const after = shown.slice(at);
        if (asked >= 0) after[0] = { ...after[0], retryOf: after[0].retryOf ?? replaced.retryOf };
        setMessages([...shown.slice(0, at), ...rows, ...after]);
    }, [sessionId, setMessages]);
    // True once this chat's history has loaded, so a chat with no messages shows its empty state, not a flash of it.
    const [historyLoaded, setHistoryLoaded] = useState(false);
    // Messages sent from this view; a history load that started before one must not replace it.
    const sentRef = useRef<number>(0);

    useEffect(() => {
        log.chat.info(`ChatView mounted for session=${sessionId}, loading messages...`);
        const t = log.chat.time();
        setLoadingMessages(true);
        let cancelled = false;
        let loading = false;

        const loadMessages = async (isInitial = false) => {
            if (cancelled || loading || (!isInitial && hasDeletes())) return;
            const revision = deleteRevision.current;
            loading = true;
            const sentBefore = sentRef.current;
            try {
                if (!isInitial) {
                    if (useChatStore.getState().isStreaming) return;
                    const total = await api.getMessageCount(sessionId);
                    if (cancelled || total === lastMsgCountRef.current || useChatStore.getState().isStreaming) return;
                }
                const data = await (isInitial ? openMessages(sessionId) : api.getMessages(sessionId));
                if (cancelled) return;
                if (hasDeletes() || revision !== deleteRevision.current) {
                    // Reconcile even if the count is unchanged once Undo settles.
                    lastMsgCountRef.current = -1;
                    if (isInitial) setHistoryLoaded(true);
                    return;
                }
                const msgs = fromApiMessages(data.messages);
                if (isInitial && sentRef.current !== sentBefore) {
                    // A message went out while this loaded; the turn's refetch, or after an error the next poll, syncs the list.
                    lastMsgCountRef.current = msgs.length;
                } else if (isInitial) {
                    setMessages(msgs);
                    lastMsgCountRef.current = msgs.length;
                    log.chat.timed(`Loaded ${msgs.length} message(s) for session=${sessionId}`, t);
                } else if (msgs.length !== lastMsgCountRef.current && !useChatStore.getState().isStreaming) {
                    // New messages from external source (MCP, API) — refresh
                    log.chat.info(`Messages changed externally: ${lastMsgCountRef.current} -> ${msgs.length}`);
                    const shown = useChatStore.getState().messages;
                    carryMessageKeys(shown, msgs, messageKeysRef.current);
                    setMessages(keepFailedReply(shown, msgs));
                    lastMsgCountRef.current = msgs.length;
                }
                if (isInitial) setHistoryLoaded(true);
            } catch (err) {
                if (cancelled) return;
                if (isInitial) {
                    log.chat.error(`Failed to load messages for session=${sessionId}`, err);
                    setMessages([]);
                }
            } finally {
                loading = false;
                if (!cancelled && isInitial) setLoadingMessages(false);
            }
        };

        loadMessages(true);

        // Poll every 3s for messages added by external tools (MCP API, etc.); not while hidden.
        const stopPoll = setVisibleInterval(() => loadMessages(false), 3_000);
        return () => {
            cancelled = true;
            stopPoll();
        };
    }, [sessionId, setMessages, setLoadingMessages, hasDeletes, deleteRevision]);

    // Load indexed documents on mount (so context bar is always up to date)
    useEffect(() => {
        api.listDocuments()
            .then((data) => setDocuments(data.documents || []))
            .catch((err) => log.doc.error('Could not load the document list', err));
    }, [setDocuments]);

    const mountedRef = useRef(true);
    const initializing = useChatStore(mayBeStarting);
    const gaiaReady = useChatStore(backendReady);
    useEffect(() => {
        mountedRef.current = true;
        return () => { mountedRef.current = false; };
    }, []);
    const { openingRef, openingShown, rows, isUnsent, openingKey } = useOpeningMessage({
        sessionId, pendingPrompt, messages, messageCount: session?.message_count ?? 0,
        isLoadingMessages, initializing, mountedRef, send: sendMessageRef,
        keep: (text) => setInput((current) => (current.trim() ? `${text}\n\n${current}` : text)),
        isPrivate: session?.private, consumeOpening,
    });
    const { allRows, firstShown, shownRows, jumpToMessage } = useTranscriptRows(rows, messagesScrollRef, isNearBottomRef);

    const followToEnd = useCallback(() => {
        // Re-check: the user may have scrolled up since this was scheduled.
        if (!isNearBottomRef.current || userScrolling()) return;
        lastScrollRef.current = Date.now();
        // Instant: a smooth follow still in flight would override the reader's wheel.
        messagesEndRef.current?.scrollIntoView({ behavior: 'instant' });
    }, [userScrolling]);

    // Auto-scroll (throttled) — scrolls at most once per 100ms while
    // streaming, and also schedules a trailing scroll so the final chunk
    // is never missed.  Only fires when the user hasn't scrolled away.
    useLayoutEffect(() => {
        if (!isNearBottomRef.current) return;

        const now = Date.now();
        const elapsed = now - lastScrollRef.current;
        const THROTTLE_MS = 100;

        // A loaded history lands on its end before it paints; only streaming chunks wait.
        if (!isStreaming || elapsed >= THROTTLE_MS) followToEnd();

        // Always schedule a trailing scroll so the very last update is caught
        if (scrollTimerRef.current) clearTimeout(scrollTimerRef.current);
        scrollTimerRef.current = setTimeout(followToEnd, THROTTLE_MS);
    }, [messages, streamingContent, agentSteps, isStreaming, allRows]);

    useSendFlight(rows, openingShown, inputRef, messagesScrollRef, messagesEndRef, sentFromRef);

    // Focus input
    useEffect(() => { inputRef.current?.focus(); }, [sessionId]);

    const { contextUsage, refreshContext, showContextUsage } = useContextUsage(sessionId, isStale);
    const { comparison, comparing, comparingRef, handleRetryWith, handleKeepAnswer, handleCloseComparison, closeForNewTurn } =
        useAnswerComparison({ sessionId, isStreaming, isStale, setMessages, refreshContext, settleDeletes: flushMessageDelete });

    // Abort active stream and clean up timers when component unmounts / session changes
    useEffect(() => {
        return () => {
            // A turn left running keeps the chat busy until a later poll says otherwise.
            if (streamingRef.current) markActivity(sessionId);
            // Aborting a queued send the server has not answered could lose it; it finishes on its own.
            if (abortRef.current && !queuedSendPendingRef.current) {
                abortRef.current.abort();
            }
            if (abortRef.current) {
                abortRef.current = null;
            }
            if (stopTimerRef.current) {
                clearTimeout(stopTimerRef.current);
                stopTimerRef.current = null;
            }
            stopRequestedRef.current = false;
            closeStoppedTurnLocallyRef.current = null;
            setStopping(false);
            if (streamRafRef.current !== null) {
                cancelAnimationFrame(streamRafRef.current);
                streamRafRef.current = null;
            }
            if (scrollTimerRef.current) {
                clearTimeout(scrollTimerRef.current);
                scrollTimerRef.current = null;
            }
            if (reconnectTimerRef.current) {
                clearTimeout(reconnectTimerRef.current);
                reconnectTimerRef.current = null;
            }
            dismissPolicyToast();
            streamBufferRef.current = '';
            // Clear this view's live turn now, before the next view's effects re-attach theirs.
            leaveDocumentTurn(sessionId);
            leaveSlideDraft(sessionId);
            useChatStore.getState().resetStreaming();
        };
    }, [sessionId]);

    // Scroll to the receipt once the notification panel has rendered it.
    useEffect(() => {
        if (!pendingReceiptScroll || !notificationPanelVisible) return;
        document
            .getElementById(policyReceiptAnchor(pendingReceiptScroll))
            ?.scrollIntoView({ behavior: scrollBehavior(), block: 'center' });
        setPendingReceiptScroll(null);
    }, [pendingReceiptScroll, notificationPanelVisible]);

    const panelWidth = useSessionPanelStore((s) => s.width);
    const revealPanelSection = useSessionPanelStore((s) => s.reveal);
    const showResources = useResourceMonitorStore((s) => s.visible);
    const setShowResources = useResourceMonitorStore((s) => s.setVisible);
    const headerTitle = isPlaceholderTitle(session?.title) ? t('sidebar.newChat') : shownTitle(t, session);
    const { header, fit } = useHeaderFit(`${headerTitle}|${editingTitle}|${session?.private}|${t('chat.more')}`);
    const resourcesToggleRef = useRef<HTMLButtonElement>(null);
    // Closing with the ✕ hides the strip in every chat; offer it back for a moment.
    const [resourcesClosedNote, setResourcesClosedNote] = useState(false);
    const closeResources = useCallback(() => {
        setShowResources(false);
        setResourcesClosedNote(true);
        // The close button unmounts with the strip; keep keyboard focus nearby.
        resourcesToggleRef.current?.focus();
    }, [setShowResources]);
    // The first answer from a local model opens the strip once, with what that answer used.
    const openResourcesForLocalAnswer = useResourceMonitorStore((s) => s.openForLocalAnswer);
    const lastAnswer = useMemo(() => lastAnswerPlace(messages), [messages]);
    const seenAnswer = useRef<{ session: string; id: number | null } | null>(null);
    useEffect(() => {
        const id = lastAnswer?.id ?? null;
        // The answers a chat opens with are history, not a new answer.
        if (!historyLoaded) return;
        if (seenAnswer.current?.session !== sessionId) {
            seenAnswer.current = { session: sessionId, id };
            return;
        }
        if (id === seenAnswer.current.id) return;
        seenAnswer.current.id = id;
        if (lastAnswer?.local) {
            openResourcesForLocalAnswer(['speed', 'first', 'reading', ...lastAnswer.devices]);
        }
    }, [lastAnswer, sessionId, historyLoaded, openResourcesForLocalAnswer]);
    useEffect(() => {
        if (!resourcesClosedNote) return undefined;
        if (showResources) { setResourcesClosedNote(false); return undefined; }
        const timer = window.setTimeout(() => setResourcesClosedNote(false), RESOURCES_NOTE_MS);
        return () => window.clearTimeout(timer);
    }, [resourcesClosedNote, showResources]);

    const scrollToBottom = useCallback(() => {
        isNearBottomRef.current = true;
        clearUserScroll();
        messagesEndRef.current?.scrollIntoView({ behavior: scrollBehavior() });
    }, [clearUserScroll]);

    // Stop: ask the server to cancel, but keep reading the stream. The run
    // outlives the connection (#1580) and closes with a `done` carrying the
    // persisted turn, steps included — the user must be able to audit what ran.
    const handleStop = useCallback(() => {
        if (stopRequestedRef.current) return;
        stopRequestedRef.current = true;
        stoppedHereRef.current = sessionId;
        if (!useChatStore.getState().setQueueReturningToDraft(sessionId, true)) {
            setActionError(t('queue.stopNotSaved'));
        }
        setStopping(true);
        useNotificationStore.getState().dismissSessionPrompts(sessionId);
        useChatStore.getState().closeSessionQuestions(sessionId);
        log.stream.warn('User stopped generation; waiting for the server to close the turn');
        // A 404 here usually means the run just finished and its `done` is in
        // flight; the grace timer below closes the turn if nothing arrives.
        api.cancelStream(sessionId).catch((err) => {
            log.stream.error('Stop request failed; waiting for the stream to close', err);
        });
        // Between a lost stream and its re-attach there is no stream to wait on.
        if (reconnectTimerRef.current) {
            clearTimeout(reconnectTimerRef.current);
            reconnectTimerRef.current = null;
            closeStoppedTurnLocallyRef.current?.();
            return;
        }
        stopTimerRef.current = setTimeout(() => {
            log.stream.error(
                `No closing event ${STOP_GRACE_MS}ms after Stop; closing the turn locally (session=${sessionId})`,
            );
            closeStoppedTurnLocallyRef.current?.();
        }, STOP_GRACE_MS);
    }, [sessionId, t]);

    // Escape stops the reply. Ctrl+K is App's.
    useEffect(() => {
        const handler = (e: KeyboardEvent) => {
            // Dialogs, menus, the rename field and the permission prompt claim Escape first.
            if (e.key === 'Escape' && isStreaming && !isEscapeClaimed(e)) {
                e.preventDefault();
                handleStop();
            }
        };
        window.addEventListener('keydown', handler);
        return () => window.removeEventListener('keydown', handler);
    }, [isStreaming, handleStop]);

    /**
     * With no text, sends the composer's draft and empties the box; given text is sent as is and the box is left alone.
     * Resolves false when the message was neither sent nor queued.
     */
    const sendMessage = useCallback(async (givenText?: string, options?: SendOptions): Promise<boolean> => {
        // Reattaching to a background run (#1580) starts no new turn and leaves the draft alone.
        const failureBefore = deleteFailure.current;
        const reattach = options?.attach === true;
        const fromQueue = options?.queued === true;
        // reconnect=N re-attaches a stream that went silent, replacing the dead one still marked live.
        const reconnect = reattach ? options?.reconnect ?? 0 : 0;
        const voiceTap = reattach ? undefined : options?.voice;
        // A voice turn carries only what was said, never the composer's draft.
        const fromComposer = !reattach && givenText === undefined && !voiceTap;
        const typed = (fromComposer ? input : givenText ?? '').trim();
        const text = fromComposer && browserPaneApi() ? expandDesktopCommands(typed) : typed;
        const hasSelection = fromComposer && usePickedElementsStore.getState().chips.length > 0;
        const pageRequest = options?.browser || hasSelection || !!(fromComposer && browserPaneApi() && hasGaiaBrowserCommand(text));
        const hasAttachments = fromComposer && attach.hasUploaded;
        const hasImage = fromComposer && attach.hasImage;
        if (fromComposer && (readingSkillsRef.current || pendingPrompt?.browser)) return false;
        let leftDuringRead = false;
        if (fromComposer && researchNeedsSkills(text, sessionId)) {
            readingSkillsRef.current = true;
            setPreparing(true);
            setActionError(null);
            try {
                await readSkillsForResearch(text, sessionId);
            } catch (err) {
                setActionError(t('composer.researchSkillsUnavailable', { error: requestErrorParam(err) }));
                return false;
            } finally {
                readingSkillsRef.current = false;
                setPreparing(false);
            }
            // Edited during the wait: the box now holds the message the user means, so it stays unsent.
            if (inputNowRef.current !== input) return false;
            leftDuringRead = isStale();
        }
        const takeDraft = () => {
            if (browserPaneApi() && hasGaiaBrowserCommand(text)) {
                useBrowserPaneStore.getState().setOpen(true);
            }
            if (!fromComposer) return text;
            const composed = attach.compose(withResearch(text, sessionId));
            setInput('');
            attach.clear();
            inputRef.current?.focus();
            return composed;
        };
        const queueForLeftChat = async () => {
            if (pageRequest) return false;
            if (deleteFailure.current !== failureBefore || (hasDeletes() && await flushMessageDelete())) return false;
            const queued = takeDraft();
            if (fromComposer) clearSavedDraft(chatDraftKey(sessionId));
            setQueue((q) => messageQueue.enqueue(q, queued, 'queued'));
            return true;
        };

        // User just sent a message — re-pin scroll to the bottom so the
        // new message and streaming response are visible.
        isNearBottomRef.current = true;

        // The store, not this render's copy: a resend re-reads the status just before it calls.
        const isInitializing = mayBeStarting(useChatStore.getState());
        const notTaken = (outcome: SendOutcome) => {
            if (fromQueue) options?.onQueuedOutcome?.(outcome);
            voiceTap?.error();
        };
        if (!reattach && retiredAgent) {
            log.chat.warn(`Send blocked: chat ${sessionId} belongs to the retired "${retiredAgent}" agent`);
            notTaken({ kind: 'failed', error: messageQueue.retiredAgentError(retiredAgent) });
            return false;
        }
        // The user opened another chat during the skill read: this chat's queue sends it.
        if (leftDuringRead) return queueForLeftChat();
        const replace = options?.replace;
        if (replace && (isStreaming || comparingRef.current)) return false;
        // Waiting messages go first, so a new one joins the end of the line.
        const waiting = !options?.opening && !replace && (useChatStore.getState().messageQueues[sessionId] ?? NO_QUEUE).length > 0;
        if (reattach) {
            // Don't double-attach if a stream is already live in this view.
            if (isStreaming && !reconnect) return false;
        } else if (!fromQueue && !voiceTap && (text || hasAttachments) && (isInitializing || isStreaming || comparingRef.current || waiting)) {
            if (pageRequest) return false;
            // Asked now: a queued send skips the check below, and the image would reach a turn that can't see it.
            if (hasImage && !modelKnownReady('vision') && !(await ensureModel('vision'))) return false;
            // Its own turn by default: a model handed a message mid-turn may finish without answering it.
            const queued = takeDraft();
            setQueue((q) => (options?.opening ? messageQueue.enqueueFirst(q, queued) : messageQueue.enqueue(q, queued, 'queued')));
            return true;
        } else if ((!text && !hasAttachments) || isStreaming || isInitializing) {
            notTaken({ kind: 'busy' });
            if (!text && !hasAttachments) log.chat.debug('Send blocked: empty message');
            if (isStreaming) log.chat.debug('Send blocked: already streaming');
            if (isInitializing) log.chat.debug('Send blocked: system initializing');
            return false;
        }

        // Asked here so a send that was going to be queued or refused asks nothing.
        if (!reattach && !fromQueue && !(modelKnownReady('chat') && (!hasImage || modelKnownReady('vision')))) {
            if (checkingModelRef.current) { voiceTap?.error(); return false; }
            checkingModelRef.current = true;
            setPreparing(fromComposer);
            try {
                if (!(await ensureModel('chat')) || (hasImage && !(await ensureModel('vision')))) {
                    voiceTap?.error();
                    return false;
                }
            } finally {
                checkingModelRef.current = false;
                setPreparing(false);
            }
            // The user opened another chat during the check: this chat's queue sends it, out of that chat's view.
            if (isStale()) return replace ? false : queueForLeftChat();
        }

        // The model reads the chat as the server has it, so a message just deleted goes first.
        // A delete may have expired and failed during model selection or skill loading.
        if (!reattach && deleteFailure.current && deleteFailure.current !== failureBefore) {
            notTaken({ kind: 'failed', error: deleteFailure.current.error });
            return false;
        }
        if (!reattach && hasDeletes()) {
            if (checkingModelRef.current) {
                notTaken({ kind: 'busy' });
                return false;
            }
            checkingModelRef.current = true;
            try {
                const failure = await flushMessageDelete();
                if (failure) {
                    notTaken({ kind: 'failed', error: failure });
                    return false;
                }
                if (fromComposer && inputNowRef.current !== input) return false;
            } finally {
                checkingModelRef.current = false;
            }
            if (isStale()) {
                notTaken({ kind: 'busy' });
                return replace || fromQueue ? false : queueForLeftChat();
            }
        }

        if (options?.browser) {
            if (!options.browser.current()) return false;
            const resuming = resumeBrowserForSend(sessionId);
            if (resuming) await resuming;
            if (!options.browser.current()) return false;
            options.browser.begin();
        }
        // Build message text with attachment references
        let messageText = text;
        let optimisticUser: Message | null = null;
        const page_elements = !reattach && !fromQueue && (fromComposer || options?.browser) ? attach.takeElements() : undefined;
        if (!reattach) {
            if (fromComposer) sentFromRef.current = inputRef.current?.getBoundingClientRect() ?? null;
            messageText = takeDraft();

            log.chat.info(`Sending message to session=${sessionId}`, { length: messageText.length, preview: messageText.slice(0, 80) });

            closeForNewTurn();

            const before = useChatStore.getState().messages;
            const from = replace ? before.findIndex((m) => m.id === replace.shownId) : -1;
            const kept = from < 0 ? [] : keptAfterFailedResend(before.slice(from), messageText);
            replacedRef.current = kept.length > 0
                ? { sessionId, rows: kept, retryOf: kept[0].id === replace?.shownId ? replace.shownId : undefined }
                : null;
            if (replace) removeMessagesFrom(replace.shownId);

            // Optimistic user message
            const userMsg: Message = {
                id: Date.now(),
                session_id: sessionId,
                role: 'user',
                content: messageText,
                created_at: new Date().toISOString(),
                rag_sources: null,
                page_elements,
            };
            addMessage(userMsg);
            optimisticUser = userMsg;
            sentRef.current += 1;
            useChatStore.getState().setTurnStart(sessionId, Date.now());
            waitedMsRef.current = 0;
        } else {
            log.chat.info(`Re-attaching to background run for session=${sessionId}${reconnect ? ` (reconnect ${reconnect})` : ''}`);
        }
        if (!reconnect) reconnectsRef.current = 0;

        // Start streaming
        beginDocumentTurn(sessionId);
        setStreaming(true);
        clearStreamContent();
        clearAgentSteps();
        // Also covers attach-replay dedupe — attachToRun replays all events
        // from the start, so stale cards would double up without this.
        clearCards();
        stepIdRef.current = 0;
        toolOccurredRef.current = false;
        if (reconnect) {
            useChatStore.getState().setLiveStatus(
                getT()('live.reconnectingStream', { attempt: reconnect, max: MAX_STREAM_RECONNECTS }),
                RECONNECTING_PHASE,
            );
        }

        log.stream.info('Starting agent stream...');
        const streamStart = log.stream.time();

        let fullContent = '';
        let historyNotice: string | undefined;
        setLiveHistoryNotice(null);
        let doneHandled = false;
        observedEndRef.current = false;
        if (!reattach) setFollowupsUnavailable(false);
        let streamController: AbortController | null = null;
        let queuedSettled = !fromQueue;
        queuedSendPendingRef.current = fromQueue;
        const settleQueued = (outcome: SendOutcome) => {
            if (queuedSettled) return;
            queuedSettled = true;
            queuedSendPendingRef.current = false;
            options?.onQueuedOutcome?.(outcome);
            // The view closed while the server answered; the run goes on without it.
            if (outcome.kind === 'accepted' && isStale()) streamController?.abort();
        };
        // The server names a new chat after its first question when it takes it.
        let titleShown = reattach || (!!session && !isPlaceholderTitle(session.title));
        const accepted = () => {
            settleQueued({ kind: 'accepted' });
            if (titleShown) return;
            titleShown = true;
            api.getSession(sessionId)
                .then((s) => updateSessionInList(sessionId, { title: s.title, icon: s.icon, icon_hue: s.icon_hue }))
                .catch((err) => log.chat.warn('Could not refresh the chat title', err));
        };
        streamBufferRef.current = '';
        stopRequestedRef.current = false;
        setStopping(false);

        const endStopWait = () => {
            if (stopTimerRef.current) {
                clearTimeout(stopTimerRef.current);
                stopTimerRef.current = null;
            }
            stopRequestedRef.current = false;
            closeStoppedTurnLocallyRef.current = null;
            setStopping(false);
        };

        const snapshotTurn = () => {
            const { agentSteps: steps, cards: liveCards } = useChatStore.getState();
            return {
                steps: steps.map((s) => ({ ...s, active: false })),
                cards: [...liveCards],
            };
        };

        // Used only when the server never closes a stopped turn: keep what
        // the user saw, and label it unconfirmed rather than pretend it ended.
        closeStoppedTurnLocallyRef.current = () => {
            if (doneHandled) return;
            doneHandled = true;
            gaveUpOnRunRef.current = true;
            streamEndedAtRef.current = Date.now();
            endStopWait();
            settleQueued({ kind: 'failed', error: messageQueue.STOPPED_ERROR });
            abortRef.current?.abort();
            abortRef.current = null;
            if (streamRafRef.current !== null) {
                cancelAnimationFrame(streamRafRef.current);
                streamRafRef.current = null;
            }
            const content = streamBufferRef.current || useChatStore.getState().streamingContent;
            streamBufferRef.current = '';
            if (isStale()) return;
            const { steps, cards: cardsSnapshot } = snapshotTurn();
            restoreReplaced();
            addMessage({
                id: Date.now() + 1,
                session_id: sessionId,
                role: 'assistant',
                content,
                created_at: new Date().toISOString(),
                rag_sources: null,
                agentSteps: steps.length > 0 ? steps : undefined,
                cards: cardsSnapshot.length > 0 ? cardsSnapshot : undefined,
                stopState: 'unconfirmed',
            });
            setStreaming(false);
            clearStreamContent();
            clearAgentSteps();
            clearCards();
        };

        const streamCallbacks: api.StreamCallbacks = {
            onConnected: () => {
                if (isStale()) return;
                const store = useChatStore.getState();
                if (store.liveStatus === api.SEND_WAITING_NOTICE_TEXT || store.livePhase === RECONNECTING_PHASE) {
                    store.setLiveStatus(null);
                }
            },
            onChunk: (event) => {
                accepted();
                if (isStale()) return; // stop writing after a session switch (#1580)
                if (useChatStore.getState().awaitingUser) useChatStore.getState().setAwaitingUser(false);
                const content = event.content || '';
                if (content) useNotificationStore.getState().dismissSessionPrompts(sessionId);
                if (content) {
                    // 'answer' events carry the full final text (not a delta),
                    // so replace rather than append to avoid doubling content.
                    if (event.type === 'answer') {
                        fullContent = content;
                    } else {
                        // A tool between text chunks starts a new paragraph. Clear the flag on
                        // the first chunk either way, or it splits the answer after its first word.
                        if (toolOccurredRef.current) {
                            if (fullContent.length > 0) fullContent += '\n\n';
                            toolOccurredRef.current = false;
                        }
                        fullContent += content;
                    }
                    // The first answer can arrive directly after loading, without a reasoning step.
                    const store = useChatStore.getState();
                    const last = store.agentSteps[store.agentSteps.length - 1];
                    if (last?.active && (last.type === 'thinking' || last.type === 'status')) {
                        updateLastAgentStep({ active: false, latencyMs: Date.now() - last.timestamp });
                    }
                    if (store.livePhase === 'reading') store.setLiveStatus(null);
                    // Safety net: strip any tool-call JSON that leaked past the
                    // backend SSE filter (see sse_handler.py _TOOL_CALL_JSON_SUB_RE).
                    let cleaned = stripToolCallJson(fullContent).trim();
                    // Strip LLM JSON envelope ({"thought":"...", "answer":"..."} format).
                    // This handles the case where the entire response is wrapped in JSON.
                    cleaned = stripStreamingEnvelope(cleaned);
                    // During streaming, suppress trailing incomplete JSON blocks
                    // (e.g. {"thought":"partial... that haven't closed yet)
                    if (cleaned) {
                        const trailingBrace = cleaned.lastIndexOf('{');
                        if (trailingBrace > -1) {
                            const tail = cleaned.slice(trailingBrace);
                            if (/^\{\s*"(?:thought|answer|goal|tool)"/.test(tail) &&
                                (tail.match(/\{/g) || []).length > (tail.match(/\}/g) || []).length) {
                                cleaned = cleaned.slice(0, trailingBrace).trim();
                            }
                        }
                    }
                    // Buffer chunks and flush to store at most once per frame (~60fps)
                    // instead of triggering a React re-render on every single SSE chunk
                    streamBufferRef.current = cleaned;
                    if (streamRafRef.current === null) {
                        streamRafRef.current = requestAnimationFrame(flushStreamBuffer);
                    }
                }
            },
            onAgentEvent: (event) => {
                // The client's own "waiting to start" notice is not the server taking the message.
                if (!(event.type === 'status' && event.phase === 'waiting')) accepted();
                followDocumentEvent(sessionId, event, reattach);
                // A draft event is only the preview's; nothing else draws it.
                if (followSlideEvent(sessionId, event)) return;
                // The queue is this chat's, so it stays current even after the view moved on.
                if (event.type === 'followup_taken' && event.text) {
                    const takenText = event.text;
                    setQueue((q) => messageQueue.taken(q, takenText));
                    if (isStale()) return;
                    addMessage({
                        id: Date.now(),
                        session_id: sessionId,
                        role: 'user',
                        content: takenText,
                        created_at: new Date().toISOString(),
                        rag_sources: null,
                    });
                    return;
                }
                if (event.type === 'followup_unavailable') {
                    if (!isStale()) setFollowupsUnavailable(true);
                    return;
                }
                if (event.type === 'followup_returned') {
                    const texts = event.texts ?? [];
                    setQueue((q) => messageQueue.returned(q, texts));
                    return;
                }
                // Ignore events from a stream the user navigated away from so its
                // steps don't leak into the new session's view (#1580).
                if (isStale()) return;
                if (event.type === 'context_usage') {
                    showContextUsage(event as unknown as ContextUsage);
                    return;
                }
                if (event.type === 'speed') {
                    if (event.tokens != null && event.ms != null) useLiveSpeedStore.getState().take(sessionId, event.tokens, event.ms);
                    return;
                }
                // The agent emits nothing while it blocks on the user, so the next event ends the wait.
                const waitsOnUser = event.type === 'permission_request' || event.type === 'needs_input';
                if (useChatStore.getState().awaitingUser !== waitsOnUser) {
                    useChatStore.getState().setAwaitingUser(waitsOnUser);
                }
                // Permission request — shown inline above the composer. Calls the
                // user already allowed "always" never get here: the backend skips them.
                // The run moved past any prompt still open, so a replayed one is already resolved.
                if (RESOLVES_PROMPTS.has(event.type)) {
                    useNotificationStore.getState().dismissSessionPrompts(sessionId);
                }
                if (event.type === 'permission_resolved') {
                    return;
                }
                if (event.type === 'permission_request') {
                    showPermissionRequest(event, sessionId);
                    return;
                }

                // ── Stateless confirmation card (sidecar relay, #2109 D1) ──
                // Informational: the sidecar run is already over, so this is
                // a chat-flow card via the generic #2108 mechanism — NEVER
                // the blocking PermissionPrompt/confirm_id path above. Only
                // {action, summary} cross over; no run_id passthrough.
                if (event.type === 'needs_confirmation') {
                    appendCard({
                        render: 'needs_confirmation',
                        data: {
                            action: typeof event.action === 'string' ? event.action : '',
                            summary: typeof event.summary === 'string' ? event.summary : '',
                        },
                    });
                    return;
                }

                // ── Mid-run question (#2595) — answerable, non-terminal: the
                // agent blocks server-side until NeedsInputCard posts an
                // answer via POST /chat/user-input, then the run continues.
                if (event.type === 'needs_input') {
                    if (!event.request_id) {
                        console.error('[ChatView] needs_input event missing request_id, ignoring');
                        return;
                    }
                    useChatStore.getState().openQuestion(
                        event.request_id,
                        sessionId,
                        typeof event.timeout_seconds === 'number' ? event.timeout_seconds : null,
                        {
                            options: Array.isArray(event.options) ? event.options : [],
                            allowFreeText: event.allow_free_text !== false,
                            sensitive: Boolean(event.sensitive),
                        },
                    );
                    appendCard({
                        render: 'needs_input',
                        data: {
                            session_id: sessionId,
                            request_id: event.request_id,
                            question: typeof event.question === 'string' ? event.question : '',
                            options: Array.isArray(event.options) ? event.options : [],
                            allow_free_text: event.allow_free_text !== false,
                            sensitive: Boolean(event.sensitive),
                        },
                    });
                    return;
                }

                if (event.type === 'policy_alert') {
                    const notification = policyAlertNotification(event, sessionId, `policy-${Date.now()}-${stepIdRef.current + 1}`);
                    addNotification(notification);
                    const step = agentEventToStep(event, stepIdRef);
                    if (step) addAgentStep(step);
                    showPolicyToast({ tool: notification.tool, receiptId: event.receipt_id });
                    return;
                }

                // Tool completion updates the last TOOL step (not just the last step,
                // since thinking/status events may have been interleaved during execution)
                // The call is over, so the live line must stop naming it; the model has the turn again.
                if ((event.type === 'tool_end' || event.type === 'tool_result')
                    && useChatStore.getState().livePhase === 'tool') {
                    useChatStore.getState().setLiveStatus(null);
                }
                if (event.type === 'tool_end') {
                    updateLastToolStep({ active: false, success: event.success !== false, liveOutput: undefined });
                    return;
                }
                if (event.type === 'tool_result') {
                    // Structured card (#2108): a non-empty render key mounts a
                    // registered card component against event.data.
                    if (typeof event.render === 'string' && event.render.length > 0) {
                        appendCard({ render: event.render, data: event.data });
                    }
                    updateLastToolStep(toolResultUpdates(event));
                    return;
                }
                // Tool args update the last TOOL step with detail
                if (event.type === 'tool_args') {
                    updateLastToolStep(toolArgsUpdates(event));
                    const store = useChatStore.getState();
                    const tool = [...store.agentSteps].reverse().find((s) => s.type === 'tool');
                    if (event.narration && tool?.active && store.livePhase === 'tool') {
                        store.setLiveStatus(toolRowText(tool, getT()), 'tool');
                    }
                    return;
                }

                // A load_skill call is already its own row; other pickups get one.
                if (event.type === 'skill_use') {
                    useChatStore.getState().addSkillStep(
                        event.how === 'model' ? null : agentEventToStep(event, stepIdRef),
                    );
                    return;
                }

                // The text streamed so far narrated the call that follows: it leaves the answer for the timeline.
                if (event.type === 'commentary') {
                    fullContent = '';
                    toolOccurredRef.current = false;
                    streamBufferRef.current = '';
                    setStreamContent('');
                    const step = agentEventToStep(event, stepIdRef);
                    if (step) addAgentStep(step);
                    return;
                }

                // Not the answer: it was reasoning (a lone </think>), or was cut off (status; say so).
                if (event.retracts_answer) {
                    fullContent = '';
                    toolOccurredRef.current = false;
                    streamBufferRef.current = '';
                    setStreamContent('');
                    // An answer check is replacing a draft answer: not a fault, so no warning.
                    if (event.type === 'status' && event.phase === ANSWER_CHECK_PHASE) {
                        applyStatusEvent({ ...event, message: getT()('live.answerChecking') }, stepIdRef);
                        return;
                    }
                    if (event.type === 'status') {
                        const step = agentEventToStep(
                            { type: 'status', status: 'warning', message: getT()('live.answerRestarted') } as StreamEvent,
                            stepIdRef,
                        );
                        if (step) addAgentStep(step);
                        return;
                    }
                }

                // One "Thinking" step per turn. appendThinkingContent() appends
                // inside a single set(), so racing chunks never lose text.
                if (event.type === 'thinking') {
                    const currentSteps = useChatStore.getState().agentSteps;
                    const lastStep = currentSteps[currentSteps.length - 1];
                    if (lastStep && lastStep.type === 'thinking') {
                        appendThinkingContent(event.content || '');
                        return;
                    }
                    // First thinking step or after a non-thinking step - create it
                    const step = agentEventToStep(event, stepIdRef);
                    if (step) addAgentStep(step);
                    return;
                }

                if (event.type === 'status') {
                    if (event.status === 'history_cut') {
                        historyNotice = (event.message || '').trim() || undefined;
                        setLiveHistoryNotice(historyNotice ?? null);
                        return;
                    }
                    applyStatusEvent(event, stepIdRef);
                    return;
                }

                // The step counter measures the harness; the timeline shows the work.
                if (event.type === 'step') return;

                if (event.type === 'agent_error' && isEchoOfFailedTool(event, useChatStore.getState().agentSteps)) {
                    return;
                }
                const step = agentEventToStep(event, stepIdRef);
                if (step) {
                    addAgentStep(step);
                    if (event.type === 'tool_start') {
                        toolOccurredRef.current = true;
                        // The model's phase ended with the call; say a tool runs, not the model.
                        useChatStore.getState().setLiveStatus(toolRowText(step, getT()), 'tool');
                        // A relayed agent sends no skill_use for load_skill; the panel still re-reads.
                        if (event.tool === 'load_skill') useChatStore.getState().addSkillStep(null);
                    }
                }
            },
            onDone: (event) => {
                accepted();
                settleSlideDraft(sessionId);
                settleDocumentTurn(sessionId);
                useNotificationStore.getState().dismissSessionPrompts(sessionId);
                useChatStore.getState().closeSessionQuestions(sessionId);
                if (doneHandled) return;
                doneHandled = true;
                // Label from the server's report, not the click: a Stop that
                // lands as the run finishes on its own leaves a normal answer.
                // A synthesized done (no message_id) means the stream closed unreported.
                const stopState: Message['stopState'] = event.cancelled === true
                    ? 'stopped'
                    : stopRequestedRef.current && event.message_id == null ? 'unconfirmed' : undefined;
                endStopWait();

                // Cancel any pending rAF flush — we have the final content
                if (streamRafRef.current !== null) {
                    cancelAnimationFrame(streamRafRef.current);
                    streamRafRef.current = null;
                }
                streamBufferRef.current = '';

                // Even for a backgrounded chat: these are library and chat-list state.
                showAddedDocuments(sessionId, event.documents_added ?? []);

                // A completion for a backgrounded session is persisted
                // server-side, so don't touch the shared store (#1580).
                if (isStale()) return;

                // `done` is the run's last event, so it is no longer running.
                streamEndedAtRef.current = Date.now();
                observedEndRef.current = true;
                useChatStore.getState().endRun(sessionId);

                const content = event.content || fullContent;
                log.chat.timed(`Agent response complete: ${content.length} chars${stopState ? ` (${stopState})` : ''}`, streamStart);

                // Snapshot agent steps and streaming cards (#2108) for the completed message
                const { steps: stepsSnapshot, cards: cardsSnapshot } = snapshotTurn();

                const hasPolicyAlert = stepsSnapshot.some((s) => s.type === 'policy_alert');
                const unreported = event.message_id == null && !content;
                if (event.failed || event.no_answer || stopState || unreported) restoreReplaced();
                if (event.failed && event.unexpected && !stopState) {
                    // Text that names its own fix has a button for it already.
                    const { kind, sections } = describeFailedTurn(content, event.failure);
                    if (kind === 'unknown' && !sections.length) reportUnexpected(content, sessionId);
                }
                replacedRef.current = null;
                if (content || hasPolicyAlert || stopState) {
                    // Update msg count ref so poll doesn't re-fetch what we just added
                    lastMsgCountRef.current = useChatStore.getState().messages.length + (event.not_saved ? 0 : 1);
                    const assistantMsg: Message = {
                        id: event.message_id || Date.now() + 1,
                        session_id: sessionId,
                        role: 'assistant',
                        content,
                        created_at: new Date().toISOString(),
                        rag_sources: null,
                        agentSteps: stepsSnapshot.length > 0 ? stepsSnapshot : undefined,
                        stats: event.stats || undefined,
                        turnSummary: event.turn_summary || undefined,
                        cards: cardsSnapshot.length > 0 ? cardsSnapshot : undefined,
                        stopState,
                        historyNotice,
                        libraryNotices: event.library_notices,
                        notSaved: event.not_saved,
                        failed: event.failed ? true : undefined,
                        failure: event.failed ? event.failure : undefined,
                        agentProgram: event.failed ? event.agent_program : undefined,
                        retryable: event.failed && typeof event.retryable === 'boolean' ? event.retryable : undefined,
                    };
                    if (historyNotice) historyNotices.set(assistantMsg.id, historyNotice);
                    settledIdsRef.current.add(assistantMsg.id);
                    if (!event.failed) {
                        const began = useChatStore.getState().turnStarts[sessionId];
                        // A stopped job was not finished, so it earns no thank-you.
                        const tookMs = began && !stopState ? Date.now() - began - waitedMsRef.current : 0;
                        useChatStore.getState().setGaiaMood(endingMood(cleanToolCallContent(content), tookMs));
                    }
                    if (!event.message_id) temporaryRepliesRef.current.add(assistantMsg);
                    addMessage(assistantMsg);
                    const readAloud = useReadAloudStore.getState();
                    if (readAloud.settings?.auto && readAloud.settings.available !== false && readsAloudWhenDone(assistantMsg)) {
                        void readAloud.read(`${sessionId}:${assistantMsg.id}`, cleanToolCallContent(content));
                    }
                }

                setStreaming(false);
                clearStreamContent();
                clearAgentSteps();
                clearCards();

                // Refocus input so user can immediately type the next message
                if (inputRef.current) inputRef.current.focus();

                // The server has no copy of this reply: a refetch would wipe it off the screen.
                if (event.not_saved) return;

                // Delete and resend need the server ids in place of the temporary ones.
                setTimeout(() => {
                    const revision = deleteRevision.current;
                    api.getMessages(sessionId)
                        .then((data) => {
                            // A queued message may already be streaming; its own end refetches.
                            if (isStale() || useChatStore.getState().isStreaming) return;
                            if (hasDeletes() || revision !== deleteRevision.current) {
                                // The next idle poll will replace optimistic ids even after Undo.
                                lastMsgCountRef.current = -1;
                                return;
                            }
                            // Keep live cards (e.g. confirmations) on their own reply.
                            // Only temporary ids need the same one-to-one pairing as the bubbles.
                            const prevMsgs = useChatStore.getState().messages;
                            const saved = fromApiMessages(data.messages);
                            // A saved reply deleted in another window can be missing too.
                            // Don't pair it with a new reply just because their text matches.
                            const savedIds = new Set(saved.map((m) => m.id));
                            const shown = prevMsgs.filter((m) =>
                                m.role !== 'assistant' || savedIds.has(m.id) || temporaryRepliesRef.current.has(m));
                            carryMessageKeys(shown, saved, messageKeysRef.current);
                            const byId = new Map(shown.map((m) => [m.id, m]));
                            const msgs: Message[] = saved.map((m) => {
                                const prev = byId.get(m.id);
                                const key = messageKeysRef.current.get(m.id);
                                const live = prev ?? (key == null ? undefined : byId.get(key));
                                return {
                                    ...m,
                                    cards: live?.cards?.length ? live.cards : m.cards,
                                    stopState: m.stopState ?? prev?.stopState,
                                    failed: m.failed ?? prev?.failed,
                                    failure: m.failure ?? prev?.failure,
                                    agentProgram: m.agentProgram ?? prev?.agentProgram,
                                    retryable: m.retryable ?? prev?.retryable,
                                };
                            });
                            setMessages(msgs);
                            lastMsgCountRef.current = msgs.length;
                            if (reattach && !content && lastTurnMessage(msgs)?.role === 'user') {
                                addMessage({
                                    id: Date.now() + 2,
                                    session_id: sessionId,
                                    role: 'assistant',
                                    content: RUN_LOST_TEXT,
                                    created_at: new Date().toISOString(),
                                    rag_sources: null,
                                });
                            }
                        })
                        .catch((err) => log.chat.error(`Could not refresh messages for session=${sessionId}`, err));
                }, 300);
            },
            onError: (err) => {
                const interrupted = isStreamInterrupted(err);
                // An interrupted stream may be picked up again; any other error ends the turn.
                if (!interrupted) settleSlideDraft(sessionId);
                if (!interrupted) settleDocumentTurn(sessionId);
                // A queued message the server never took goes back in line, or shows as failed with a retry.
                // So does a direct send a busy chat refused.
                const requeued = queuedSettled && !reattach && !replace && !interrupted && !!optimisticUser
                    && requeueRefused(sessionId, messageText, err);
                if (!queuedSettled || requeued) {
                    if (interrupted) {
                        accepted();
                    } else {
                        settleQueued(isBusyError(err)
                            ? { kind: 'busy' }
                            : { kind: 'failed', error: classifyChatError(err).text });
                        streamEndedAtRef.current = Date.now();
                        endStopWait();
                        if (streamRafRef.current !== null) {
                            cancelAnimationFrame(streamRafRef.current);
                            streamRafRef.current = null;
                        }
                        streamBufferRef.current = '';
                        if (isStale()) return;
                        log.chat.info(`Queued message for session=${sessionId} not taken: ${err.message}`);
                        if (optimisticUser) removeMessage(optimisticUser.id);
                        observedEndRef.current = true;
                        setStreaming(false);
                        clearStreamContent();
                        clearAgentSteps();
                        clearCards();
                        return;
                    }
                }
                // Stop already asked the server to end the turn; don't reopen it.
                if (interrupted && stopRequestedRef.current && !doneHandled) {
                    log.chat.warn(`Stream for session=${sessionId} was lost while stopping; closing the turn locally`);
                    closeStoppedTurnLocallyRef.current?.();
                    return;
                }
                // This view is gone; the next view of this chat re-attaches the run itself.
                if (interrupted && !mountedRef.current) return;
                // A dead connection is not a failed turn: re-attach, which replays the run so far.
                if (interrupted && !doneHandled && !isStale() && reconnectsRef.current < MAX_STREAM_RECONNECTS) {
                    const attempt = ++reconnectsRef.current;
                    const delay = RECONNECT_DELAYS_MS[attempt - 1] ?? 0;
                    log.chat.warn(`Stream for session=${sessionId} lost (${err.name}); reconnecting in ${delay}ms (${attempt}/${MAX_STREAM_RECONNECTS})`);
                    useChatStore.getState().setLiveStatus(
                        getT()('live.reconnectingStream', { attempt, max: MAX_STREAM_RECONNECTS }),
                        RECONNECTING_PHASE,
                    );
                    const reattach = () => {
                        reconnectTimerRef.current = null;
                        if (!mountedRef.current || isStale() || stopRequestedRef.current) return;
                        sendMessageRef.current(undefined, { attach: true, reconnect: attempt });
                    };
                    if (delay > 0) reconnectTimerRef.current = setTimeout(reattach, delay);
                    else reattach();
                    return;
                }
                streamEndedAtRef.current = Date.now();
                useNotificationStore.getState().dismissSessionPrompts(sessionId);
                useChatStore.getState().closeSessionQuestions(sessionId);
                const wasStopping = stopRequestedRef.current;
                endStopWait();
                // Cancel any pending rAF flush
                if (streamRafRef.current !== null) {
                    cancelAnimationFrame(streamRafRef.current);
                    streamRafRef.current = null;
                }
                streamBufferRef.current = '';

                // A real error event arriving on a backgrounded stream isn't
                // the active view's concern, so don't surface it (#1580).
                if (isStale()) return;

                if (!interrupted) observedEndRef.current = true;
                log.chat.error(`Chat error for session=${sessionId}`, err);
                restoreReplaced();

                // An error while stopping must not wipe the steps the user is auditing.
                if (wasStopping) {
                    const { steps, cards: cardsSnapshot } = snapshotTurn();
                    addMessage({
                        id: Date.now() + 2,
                        session_id: sessionId,
                        role: 'assistant',
                        content: fullContent,
                        created_at: new Date().toISOString(),
                        rag_sources: null,
                        agentSteps: steps.length > 0 ? steps : undefined,
                        cards: cardsSnapshot.length > 0 ? cardsSnapshot : undefined,
                        stopState: 'stopped',
                        stopError: err.message || getT()('chat.unknownError'),
                    });
                    // The server persisted its own row for this turn; don't let the poll swap ours out.
                    lastMsgCountRef.current = useChatStore.getState().messages.length;
                    setStreaming(false);
                    clearStreamContent();
                    clearAgentSteps();
                    clearCards();
                    return;
                }
                // Plain cause + next step; the raw text stays in the log above.
                const { kind, text } = classifyChatError(err);
                const errorContent = kind === 'stream'
                    ? text
                    : text + '\n\n---\n*Unexpected error?* '
                        + `[Report it on GitHub](${bugReportUrl((err.message || '').slice(0, 80))})`;
                const errMsg: Message = {
                    id: Date.now() + 2,
                    session_id: sessionId,
                    role: 'assistant',
                    content: errorContent,
                    created_at: new Date().toISOString(),
                    rag_sources: null,
                    failed: !mayStillFinish(err),
                    stalled: err instanceof api.StreamTimeoutError || undefined,
                    failureText: err.message || undefined,
                    failure: diskFullRef(err.message) ? DISK_FULL : undefined,
                };
                // A send nobody started in time is the clearest sign GAIA is stuck; say so now.
                if (err instanceof api.StreamTimeoutError && err.endpoint === 'send') {
                    useChatStore.getState().setBackendStalled(true);
                }
                addMessage(errMsg);
                setStreaming(false);
                clearStreamContent();
                clearAgentSteps();
                clearCards();
            },
        };

        if (!reattach && !options?.browser) {
            const resuming = resumeBrowserForSend(sessionId);
            if (resuming) await resuming;
        }

        const controller = reattach
            ? api.attachToRun(sessionId, streamCallbacks)
            : voiceTap
                ? api.sendMessageStream(sessionId, messageText, { ...withVoiceTap(streamCallbacks, voiceTap), pageElements: page_elements, replaceFrom: replace?.serverId ?? undefined }, undefined, undefined, undefined, undefined, 'voice')
                : api.sendMessageStream(sessionId, messageText, { ...streamCallbacks, pageElements: page_elements, replaceFrom: replace?.serverId ?? undefined });

        streamController = controller;
        abortRef.current = controller;
        return true;
    }, [input, attach, isStreaming, sessionId, session, pendingPrompt?.browser, retiredAgent, addMessage, flushMessageDelete, hasDeletes, deleteRevision, deleteFailure, removeMessage, removeMessagesFrom, restoreReplaced, setMessages, setStreaming, flushStreamBuffer, clearStreamContent, updateSessionInList, addAgentStep, updateLastAgentStep, appendThinkingContent, updateLastToolStep, clearAgentSteps, appendCard, clearCards, addNotification, isStale, t]);

    // Keep ref in sync so event listeners always call the latest sendMessage
    sendMessageRef.current = sendMessage;

    const { phone, voiceOpen, openVoiceMode } = useVoiceMode(sessionId, isStreaming, sendMessageRef, handleStop);

    // An open question moves to the voice screen, so there is only ever one card to answer.
    const liveQuestions = useChatStore((s) => s.liveQuestions);
    const voiceQuestions = useMemo(() => (voiceOpen ? cards.filter((card) => card.render === 'needs_input'
        && liveQuestions[(card.data as { request_id: string }).request_id]?.sessionId === sessionId) : NO_CARDS),
    [voiceOpen, cards, liveQuestions, sessionId]);
    const chatCards = useMemo(() => (voiceQuestions.length ? cards.filter((card) => !voiceQuestions.includes(card)) : cards),
        [cards, voiceQuestions]);

    // A half-typed answer left on the voice screen moves to the message box, which now answers that question.
    const voiceDrafts = useRef(new Map<string, string>());
    useEffect(() => {
        if (voiceOpen) return;
        for (const [requestId, text] of voiceDrafts.current) {
            const open = useChatStore.getState().liveQuestions[requestId]?.sessionId === sessionId;
            if (open && text.trim()) setInput((current) => current || text);
        }
        voiceDrafts.current.clear();
    }, [voiceOpen, sessionId, setInput]);

    // A card handed back by voice mode, or turning into its note, is followed like new text.
    useLayoutEffect(() => {
        followToEnd();
        const late = setTimeout(followToEnd, 100);
        return () => clearTimeout(late);
    }, [voiceOpen, liveQuestions, followToEnd]);

    // Re-attach to a turn still running server-side (#1580), whenever this view
    // isn't streaming it: on open, on reload, and after leaving a chat that was
    // still streaming. The replay brings back a pending permission prompt (#5247).
    // A poll sent before this view's last stream ended can't trigger it, so a
    // finished turn is never re-attached.
    const runningHere = useChatStore((s) => s.runningSessionIds.includes(sessionId));
    const pollIsNewer = useChatStore((s) => s.activeRunsAt > streamEndedAtRef.current);
    useEffect(() => { void refreshActiveRuns(); }, [sessionId]);
    useEffect(() => {
        if (!runningHere) {
            gaveUpOnRunRef.current = false;
            return;
        }
        if (!pollIsNewer || isStreaming || gaveUpOnRunRef.current) return;
        log.chat.info(`Resuming live view of background run for session=${sessionId}`);
        sendMessageRef.current(undefined, { attach: true });
    }, [sessionId, runningHere, pollIsNewer, isStreaming]);

    // Listen for programmatic message dispatches from rich-content
    // components. Wired as a window-level CustomEvent rather than prop
    // drilling so any embedded component can reach the active session
    // without ChatView having to know about it ahead of time.
    useEffect(() => {
        const handler = (evt: Event) => {
            const ce = evt as CustomEvent<{ text?: string }>;
            const text = ce.detail?.text;
            if (typeof text === 'string' && text.trim()) {
                sendMessageRef.current(text);
            }
        };
        window.addEventListener('gaia:send-message', handler);
        return () => window.removeEventListener('gaia:send-message', handler);
    }, []);

    // Refocus input when streaming ends (textarea is disabled during streaming,
    // which causes the browser to drop focus — restore it so the user can
    // immediately type the next message without clicking).
    useEffect(() => {
        if (!isStreaming && inputRef.current) {
            inputRef.current.focus();
        }
    }, [isStreaming]);

    // Resend a user message, or its edited text. It and everything below stay until the new answer is in.
    const resendingRef = useRef(false);
    // True once the text went out; false when nothing was sent.
    const handleResendMessage = useCallback(async (message: Message, failedReply?: Message, editedText?: string): Promise<boolean> => {
        if (isStreaming || message.role !== 'user') return false;
        if (resendingRef.current) {
            log.chat.info(`Resend of message ${message.id} ignored: an earlier resend is still running`);
            return false;
        }
        resendingRef.current = true;
        const failureBefore = deleteFailure.current;
        const text = editedText ?? message.content;
        log.chat.info(`Resending message ${message.id} from session=${sessionId}`, { preview: text.slice(0, 80) });

        const notify = (detail: string) => addNotification({
            id: `resend-failed-${sessionId}-${Date.now()}`,
            type: 'error',
            agentId: sessionId,
            agentName: 'GAIA',
            title: t('chatError.resendFailed'),
            message: detail,
            timestamp: Date.now(),
            read: false,
            dismissed: false,
            priority: 'high',
            sessionId,
        });

        let replace: SendOptions['replace'];
        try {
            // Refuse here, with the old turn still on screen, when the new one can't start yet.
            if (useBackendStore.getState().lifecycle?.status === 'restarting') {
                log.chat.info(`Resend of message ${message.id} refused: the desktop app is restarting the backend`);
                notify(t('chatError.resendStarting'));
                return false;
            }
            if (mayBeStarting(useChatStore.getState())) {
                // Read while a restarted backend booted, the status may be stale.
                const limit = new AbortController();
                const timer = setTimeout(() => limit.abort(), RESEND_STATUS_LIMIT_MS);
                let status: SystemStatus;
                try {
                    status = await api.getSystemStatus(limit.signal);
                } catch (err) {
                    if (!limit.signal.aborted) throw err;
                    log.chat.warn(`Resend of message ${message.id} refused: no status within ${RESEND_STATUS_LIMIT_MS} ms`);
                    notify(t('chatError.resendStarting'));
                    return false;
                } finally {
                    clearTimeout(timer);
                }
                useChatStore.getState().setSystemStatus(status);
                if (isStarting(status)) {
                    notify(t('chatError.resendStarting'));
                    return false;
                }
            }
            if (!modelKnownReady('chat') && !(await ensureModel('chat'))) return false;
            if (deleteFailure.current !== failureBefore || await flushMessageDelete()) return false;
            // The shown id may still be the temporary one; the server needs its own row's.
            const data = await api.getMessages(sessionId);
            if (isStale()) return false;
            const server = fromApiMessages(data.messages);
            const row = persistedQuestion(server, useChatStore.getState().messages, message);
            if (row && failedReply && !onlyFailureAfter(server, row, failedReply)) {
                // Answered since it failed here: show that answer instead of deleting it.
                log.chat.info(`Message ${message.id} was answered since it failed; not resending`);
                setMessages(server);
                lastMsgCountRef.current = server.length;
                return false;
            }
            const shown = resendStart(useChatStore.getState().messages, message);
            if (failedReply && shown !== message && !server.some((m) => m.id === shown.id)) {
                // The failed try was answered after all, and that answer took the old one's place.
                setMessages(server);
                lastMsgCountRef.current = server.length;
                return false;
            }
            const target = shown === message ? row : persistedQuestion(server, useChatStore.getState().messages, shown);
            replace = { shownId: shown.id, serverId: target?.id ?? null };
        } catch (err) {
            log.chat.error(`Could not resend message ${message.id} in session=${sessionId}`, err);
            const cause = err instanceof Error ? classifyChatError(err) : null;
            const lost = cause?.kind === 'connection' || cause?.kind === 'timeout';
            notify(lost ? cause.text : t('chatError.resendStale'));
            return false;
        } finally {
            resendingRef.current = false;
        }

        const before = useChatStore.getState().messages;
        try {
            return await sendMessageRef.current(text, { replace });
        } catch (err) {
            log.chat.error(`Could not resend message ${message.id} in session=${sessionId}`, err);
            replacedRef.current = null;
            setStreaming(false);
            setMessages(before);
            notify(err instanceof Error ? classifyChatError(err).text : t('chat.unknownError'));
            return false;
        }
    }, [sessionId, isStreaming, setMessages, setStreaming, isStale, addNotification, flushMessageDelete, deleteFailure, t]);

    // This view sends its chat's queue while open; the background dispatcher does it otherwise.
    useEffect(() => claimView(sessionId), [sessionId]);
    const idleHere = useChatStore(() => idleByPoll(sessionId));
    const sendQueued = useCallback<QueuedSend>((_sid, text) => new Promise<SendOutcome>((resolve) => {
        sendMessageRef.current(text, { queued: true, onQueuedOutcome: resolve });
    }), []);

    // Between turns: send the next queued message, or after a Stop hand them all back to the composer.
    const busy = isStreaming || comparing;
    useEffect(() => {
        if (busy || isStale()) return;
        if (queueReturningToDraft) {
            // A session opened before its metadata arrives might be private.
            if (!sessionKnown) return;
            const ended = observedEndRef.current || idleHere;
            if (!ended && stoppedHereRef.current !== sessionId) return;
            if (queue.some((m) => m.state === 'sending' || m.state === 'starting')) return;
            if (messageQueue.needsOutcome(queue)) {
                // A cancelled stream may not have reported what it read before the stop.
                if (ended) void dispatchNext(sessionId, sendQueued, () => false);
                return;
            }
            const texts = queue.filter((m) => m.state === 'queued').map((m) => m.text);
            if (texts.length) {
                const draft = [inputNowRef.current.trim(), ...texts].filter(Boolean).join('\n\n');
                // Preserve the queue until the replacement draft is saved.
                if (!writeSavedDraft(chatDraftKey(sessionId), draft, session?.private)) {
                    setActionError(t('queue.restoreDraftFailed'));
                    return;
                }
                setInput(draft);
                setQueue((items) => items.filter((m) => m.state !== 'queued'));
            }
            stoppedHereRef.current = null;
            useChatStore.getState().setQueueReturningToDraft(sessionId, false);
            return;
        }
        // The opening message goes first.
        if (queue.length === 0 || queueHold || modelSwitching || isLoadingMessages || pendingPrompt || openingRef.current || retiredAgent || !gaiaReady) return;
        // Only once this chat's turn is over: seen ending here, or reported idle by a poll since.
        if (!observedEndRef.current && !idleHere) return;
        const send = () => dispatchNext(sessionId, sendQueued, () => mountedRef.current && !isStale()
            && !useChatStore.getState().isStreaming && !comparingRef.current && backendReady(useChatStore.getState()));
        if (modelKnownReady('chat') || !messageQueue.nextToSend(queue)) {
            void send();
            return;
        }
        // Not checked when it was typed, as GAIA was still starting.
        if (checkingModelRef.current) return;
        checkingModelRef.current = true;
        void ensureModel('chat').then((ready) => {
            checkingModelRef.current = false;
            if (ready) return send();
            setQueue((q) => {
                const next = messageQueue.nextToSend(q);
                return next ? q.map((m) => (m === next ? { ...m, state: 'failed', error: messageQueue.NO_MODEL_ERROR } : m)) : q;
            });
        });
    }, [busy, queue, queueReturningToDraft, queueHold, modelSwitching, idleHere, isLoadingMessages, pendingPrompt, retiredAgent, gaiaReady, sessionId, sendQueued, isStale, setQueue, setInput, sessionKnown, session?.private, t]);

    // The meter shows what the next message will carry, so re-measure after each reply.
    const wasBusyRef = useRef(false);
    useEffect(() => {
        if (wasBusyRef.current && !busy) refreshContext();
        wasBusyRef.current = busy;
    }, [busy, refreshContext]);

    // The user chose to fold a queued message into the running reply.
    const handleSteer = useCallback((id: number) => {
        const item = queue.find((m) => m.id === id && m.state === 'queued');
        if (!item || !isStreaming) return;
        setQueue((q) => messageQueue.promote(q, id, 'queued', 'sending'));
        api.sendFollowUp(sessionId, item.text)
            .then(() => setQueue((q) => messageQueue.promote(q, id, 'sending', 'delivered')))
            .catch((err) => {
                log.chat.info(`Follow-up not taken by the running reply; it stays queued: ${err instanceof Error ? err.message : err}`);
                setQueue((q) => messageQueue.steerRefused(q, id));
            });
    }, [queue, isStreaming, sessionId, setQueue]);

    // A waiting message goes back in the box, ahead of anything typed there since.
    const handleEditQueued = useCallback((id: number) => {
        const item = (useChatStore.getState().messageQueues[sessionId] ?? NO_QUEUE)
            .find((m) => m.id === id && (m.state === 'queued' || m.state === 'failed'));
        if (!item) return;
        setQueue((q) => messageQueue.remove(q, id));
        setInput((current) => (current.trim() ? `${item.text}\n\n${current}` : item.text));
        inputRef.current?.focus();
    }, [sessionId, setQueue, setInput]);
    const lastQueued = queue.filter((m) => m.state === 'queued').pop();

    // Attachments can't ride on an answer, so a message with files still queues.
    const answerFromComposer = useCallback(async () => {
        const question = answeringId ? useChatStore.getState().liveQuestions[answeringId] : undefined;
        const text = input.trim();
        if (!answeringId || !question || !text || attach.hasUploaded) {
            void sendMessage();
            return;
        }
        const answer = resolveTypedAnswer(text, question);
        if (!answer) {
            setActionError(t('composer.pickAnOption'));
            return;
        }
        setActionError(null);
        setInput('');
        try {
            await answerQuestion(sessionId, answeringId, answer.value, answer.shown);
        } catch (err) {
            // Back in the box, so nothing typed is lost; an expired question says so in its card.
            setInput(text);
            if (!(err instanceof QuestionGoneError)) {
                setActionError(t('composer.answerFailed', { error: requestErrorParam(err) }));
            }
        }
    }, [answeringId, input, attach, sendMessage, setInput, sessionId, t]);

    // Retry the last question after a connector was connected (#2119). Resends
    // the last user message, which also drops the stale connector-error reply.
    const handleRetryLast = useCallback(() => {
        for (let i = messages.length - 1; i >= 0; i--) {
            if (messages[i].role === 'user') {
                handleResendMessage(messages[i]);
                return;
            }
        }
    }, [messages, handleResendMessage]);

    // Try again on a failed reply: resend the question it answers.
    const handleTryAgain = useCallback((reply: Message) => {
        const at = messages.indexOf(reply);
        for (let i = at - 1; i >= 0; i--) {
            if (messages[i].role === 'user') {
                handleResendMessage(messages[i], reply);
                return;
            }
        }
    }, [messages, handleResendMessage]);

    // Try again on a finished answer: ask its question afresh, with the same model.
    const handleRegenerate = useCallback((reply: Message) => {
        const at = messages.indexOf(reply);
        for (let i = at - 1; i >= 0; i--) {
            if (messages[i].role === 'user') {
                void handleResendMessage(messages[i]);
                return;
            }
        }
    }, [messages, handleResendMessage]);

    const [editingId, setEditingId] = useState<number | null>(null);
    // The edited text outlives the editor: a running turn hides it, and a resend that didn't go out reopens it.
    const editDraftRef = useRef<string | null>(null);
    const startEdit = useCallback((id: number) => {
        editDraftRef.current = null;
        setEditingId(id);
    }, []);
    const handleEditLast = useCallback(() => {
        const last = lastSentMessage(messages);
        if (last) startEdit(last.id);
    }, [messages, startEdit]);
    const handleEditDraft = useCallback((text: string) => { editDraftRef.current = text; }, []);
    const handleEditCancel = useCallback(() => {
        editDraftRef.current = null;
        setEditingId(null);
        inputRef.current?.focus();
    }, []);
    const handleEdit = useCallback(async (message: Message, text: string) => {
        editDraftRef.current = text;
        // The editor stays open until the edit has gone out or waits in the queue.
        if (await handleResendMessage(message, undefined, text)) {
            editDraftRef.current = null;
            setEditingId((id) => (id === message.id ? null : id));
        }
    }, [handleResendMessage]);

    // Continue a stopped reply: the partial answer stays in the chat history the model reads.
    const handleContinue = useCallback(() => {
        void sendMessageRef.current(t('msg.continuePrompt'));
    }, [t]);

    // Title editing
    const startEditTitle = () => {
        setTitleDraft(session?.title || '');
        setEditingTitle(true);
    };

    const saveTitle = async () => {
        const title = titleDraft.trim().slice(0, MAX_SESSION_TITLE_CHARS).trim();
        // Untouched draft: never cut an old over-long title the user didn't edit.
        if (title && titleDraft !== session?.title && title !== session?.title) {
            setActionError(null);
            try {
                // Explicit rename — pin against the auto-retitler (#2165).
                const saved = await api.updateSession(sessionId, { title, title_is_custom: true });
                updateSessionInList(sessionId, { title, icon: saved.icon, icon_hue: saved.icon_hue });
            } catch (err) {
                log.chat.error(`Could not rename chat ${sessionId}`, err);
                setActionError(t('chat.renameFailed', { error: requestErrorParam(err) }));
            }
        }
        setEditingTitle(false);
    };

    // Toggle private (incognito) mode
    const handleTogglePrivate = useCallback(async () => {
        if (!sessionId) return;
        setActionError(null);
        try {
            const updated = await api.toggleSessionPrivacy(sessionId);
            updateSessionInList(sessionId, { private: updated.private });
        } catch (err) {
            log.ui.warn('Failed to toggle private mode', err);
            setActionError(t('chat.privateFailed', { error: requestErrorParam(err) }));
        }
    }, [sessionId, updateSessionInList, t]);

    const openFolders = useCallback(() => revealPanelSection('environment'), [revealPanelSection]);
    const researchItem = useResearchItem(sessionId);
    const internetItem = useChatInternetItem(sessionId, (err) => setActionError(t('composer.internetFailed', { error: requestErrorParam(err) })));
    const privateItem: AddItem = {
        key: 'private', Icon: EyeOff, label: t('composer.privateChat'), note: t('composer.privateChatOpenNote'),
        pressed: !!session?.private, onPick: () => void handleTogglePrivate(),
    };
    const foldersItem: AddItem = {
        key: 'folder', Icon: Folder, label: t('composer.folders'), note: t('composer.foldersNote'), leaves: true, onPick: openFolders,
    };
    // Kept between keystrokes: none of these depend on the text, and typing re-renders this component.
    const isPrivate = !!session?.private;
    const chips = useMemo(() => (
        <>
            <SessionFolderChip sessionId={sessionId} onOpen={openFolders} />
            <ResearchChip sessionId={sessionId} disabled={!!retiredAgent} />
            <PrivateChip on={isPrivate} onOff={() => void handleTogglePrivate()} />
        </>
    ), [sessionId, openFolders, retiredAgent, isPrivate, handleTogglePrivate]);
    const status = useMemo(() => (
        <>
            <PermissionModeChip sessionId={sessionId} disabled={!!retiredAgent} />
            <RunModeChip />
            <div className="composer-meters">
                <ContextMeter
                    usage={contextUsage}
                    sessionId={sessionId}
                    busy={busy}
                    onUsage={showContextUsage}
                    onDetails={() => revealPanelSection('context')}
                />
                <SpendMeter sessionId={sessionId} busy={busy} />
            </div>
        </>
    ), [sessionId, retiredAgent, contextUsage, busy, showContextUsage, revealPanelSection]);

    // Drag & drop: see addDroppedFiles.
    const handleDrop = useCallback(async (e: React.DragEvent) => {
        e.preventDefault();
        e.stopPropagation();
        setIsDragOver(false);
        if (e.dataTransfer.files.length === 0) return;

        const dropped = Array.from(e.dataTransfer.files);
        // Recordings and photos ride with the message, as on the message box; the rest are indexed.
        const isAttachment = (file: File) => isMediaFile(file.name) || file.type.startsWith('image/');
        const attachments = dropped.filter(isAttachment);
        if (attachments.length > 0) attach.addFiles(attachments);
        const documents = dropped.filter((file) => !isAttachment(file));
        if (documents.length === 0) return;

        if (!(await ensureSearchModel())) return;
        setActionError(null);
        const failures = await addDroppedFiles(sessionId, documents);
        if (failures.length > 0) {
            setActionError(failures.map(({ name, stage, error }) => (stage === 'attach' || stage === 'upload'
                ? t(
                    stage === 'attach' ? 'chat.dropAttachFailed' : 'chat.dropUploadFailed',
                    { name, error: requestErrorParam(error) },
                )
                : t(CHAT_FAILURE_TITLES[stage], { name }))).join(' '));
        }
    }, [sessionId, attach, t]);

    const handleDragOver = (e: React.DragEvent) => {
        // Dragged text is not a drop target for files.
        if (!e.dataTransfer?.types?.includes('Files')) return;
        e.preventDefault();
        e.stopPropagation();
        setIsDragOver(true);
    };
    const handleDragLeave = (e: React.DragEvent) => { e.preventDefault(); e.stopPropagation(); setIsDragOver(false); };

    // Stale connector-reply cue (#2119): when the newest reply was a connector
    // auth-required error, offer to re-run once the account is connected.
    const lastMessage = lastTurnMessage(messages);
    const lastConnectProviders = useMemo(() => connectCardProviders(lastMessage), [lastMessage]);
    const lastConnectAccounts = useMemo(() => connectCardAccounts(lastMessage), [lastMessage]);
    const lastIsConnectorError = !isStreaming
        && !isLoadingMessages
        && lastMessage?.role === 'assistant'
        // A card speaks for itself: the reply's wording is read only without one.
        && (hasConnectCard(lastMessage) ? lastConnectProviders.length > 0 : isAuthRequiredMessage(lastMessage.content));

    const latencyByMsgId = useMemo(() => answerLatencies(messages), [messages]);

    const composerBlocked = retiredAgent
        ? t('chat.retiredReadOnly', { agent: retiredAgent })
        : null;

    return (
        <main
            className={`task-view ${isDragOver ? 'drag-active' : ''}`}
            style={{ '--session-panel-w': `${panelWidth}px` } as CSSProperties}
            onDrop={handleDrop}
            // The composer handles its own drops and stops them, so clear the overlay on the way down.
            onDropCapture={() => setIsDragOver(false)}
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            aria-label={shownTitle(t, session) || t('chat.label')}
        >
            <TurnAnnouncer busy={busy} />
            <header ref={header} className={fit === 'menu' ? 'task-header is-compact' : 'task-header'}>
                <div className="task-header-left">
                    {editingTitle ? (
                        <input
                            className="title-edit"
                            value={titleDraft}
                            maxLength={MAX_SESSION_TITLE_CHARS}
                            onChange={(e) => setTitleDraft(e.target.value)}
                            onBlur={saveTitle}
                            onKeyDown={(e) => {
                                if (e.key === 'Enter' && !e.nativeEvent.isComposing) saveTitle();
                                if (e.key === 'Escape') { e.preventDefault(); setEditingTitle(false); }
                            }}
                            {...CLAIMS_ESCAPE}
                            autoFocus
                            aria-label={t('chat.titleLabel')}
                            dir="auto"
                        />
                    ) : (
                        <button type="button" className="task-title" onClick={startEditTitle} title={t('row.rename')}>
                            <span dir="auto">{headerTitle}</span>
                            <Edit3 size={12} aria-hidden="true" className="task-title-edit" />
                        </button>
                    )}
                </div>
                <div className="task-header-right">
                    <button
                        ref={resourcesToggleRef}
                        className="btn-icon-sm task-header-resources"
                        onClick={() => setShowResources(!showResources)}
                        aria-pressed={showResources}
                        aria-label={t('resources.toggle')}
                        title={t(showResources ? 'resources.hide' : 'resources.show')}
                    >
                        <Activity size={15} aria-hidden="true" />
                    </button>
                    <PrivateChatButton isPrivate={!!session?.private} labelled={fit === 'full'} onToggle={handleTogglePrivate} />
                    {fit !== 'menu' && (
                        <>
                            <button className="btn-icon-sm" onClick={() => setShowFileBrowser(true)} title={t('chat.browseFiles')} aria-label={t('chat.browseFiles')}>
                                <FolderSearch size={15} />
                            </button>
                            <button className="btn-icon-sm" onClick={exportChat} title={t('chat.exportTitle')} aria-label={t('chat.exportLabel')}>
                                <Download size={15} />
                            </button>
                        </>
                    )}
                    <DocumentPaneToggle messages={messages} />
                    <TerminalToggle />
                    <SessionPanelToggle messages={messages} busy={isStreaming} />
                    <MoreMenu label={t('chat.more')} shown={fit === 'menu'}>
                        {(close) => (
                            <>
                                <button type="button" className="popover-item" onClick={() => { close(); setShowFileBrowser(true); }}>
                                    <FolderSearch aria-hidden="true" />
                                    <span>{t('chat.browseFiles')}</span>
                                </button>
                                <button type="button" className="popover-item" onClick={() => { close(); void exportChat(); }}>
                                    <Download aria-hidden="true" />
                                    <span>{t('chat.exportTitle')}</span>
                                </button>
                            </>
                        )}
                    </MoreMenu>
                </div>
            </header>

            {showResources && <ResourceMonitor onClose={closeResources} sessionId={sessionId} busy={isStreaming} />}
            {!showResources && resourcesClosedNote && (
                <div className="resource-strip resource-hidden-note" role="status">
                    <span>{t('resources.hiddenNote')}</span>
                    <button type="button" className="resource-hidden-undo" onClick={() => setShowResources(true)}>
                        {t('resources.show')}
                    </button>
                </div>
            )}

            <SessionDocsBar sessionId={sessionId} onDetachFailed={handleDetachFailed} />

            <div className="messages-scroll" ref={messagesScrollRef} {...followListProps}>
                <div className="messages-column">
                    {isLoadingMessages && !openingShown && session?.message_count !== 0 && (
                        <div className="skeleton-messages" aria-label={t('chat.loadingMessages')}>
                            {[0, 1, 2].map((i) => (
                                <div key={i} className="skeleton-msg">
                                    <div className="skeleton-lines">
                                        <div className="skeleton-line" />
                                        <div className="skeleton-line" />
                                        {i !== 2 && <div className="skeleton-line" />}
                                    </div>
                                </div>
                            ))}
                        </div>
                    )}

                    {historyLoaded && rows.length === 0 && !isStreaming && !openingShown && !pendingPrompt && queue.length === 0 && (
                        <div className="chat-empty">
                            <h2 className="chat-empty-title">{t('chat.empty.title')}</h2>
                            {!retiredAgent && <p className="chat-empty-hint">{t('chat.empty.hint')}</p>}
                        </div>
                    )}

                    {shownRows.map((msg, shownIdx) => {
                        const idx = shownIdx + firstShown;
                        const rowKey = messageKeysRef.current.get(msg.id) ?? msg.id;
                        const unsent = isUnsent(msg);
                        return (
                            <TranscriptRow
                                key={openingKey(msg) ?? rowKey}
                                message={msg}
                                className={deletingMsgId === msg.id ? 'msg-deleting' : settledIdsRef.current.has(rowKey) ? 'msg-settled' : undefined}
                                earlierKept={msg.role === 'assistant' && messages[idx - 1]?.retryOf != null}
                                notice={msg.role === 'assistant' ? msg.historyNotice ?? historyNotices.get(msg.id) : undefined}
                                busy={busy}
                                readOnly={!!retiredAgent}
                                unsent={unsent}
                                isLast={msg === lastMessage}
                                comparing={!!comparison}
                                comparison={comparison?.messageId === msg.id ? comparison : null}
                                laterCount={msg.role === 'user' ? laterTurns(messages, idx) : 0}
                                latencyMs={msg.stats?.seconds != null ? msg.stats.seconds * 1000 : latencyByMsgId.get(msg.id)}
                                answeredBy={session?.effective_model}
                                editing={editingId === msg.id && !busy}
                                editDraft={editingId === msg.id ? editDraftRef.current : null}
                                onDelete={handleDeleteMessage}
                                onResend={handleResendMessage}
                                onEditStart={startEdit}
                                onEditDraft={handleEditDraft}
                                onEdit={handleEdit}
                                onEditCancel={handleEditCancel}
                                onRegenerate={handleRegenerate}
                                onRetryWith={handleRetryWith}
                                onTryAgain={handleTryAgain}
                                onContinue={handleContinue}
                                onKeepAnswer={handleKeepAnswer}
                                onCloseComparison={handleCloseComparison}
                            />
                        );
                    })}

                    {isStreaming && liveHistoryNotice && <HistoryNotice text={liveHistoryNotice} />}
                    <Presence show={isStreaming} kind="height">
                        <RecordingProgress />
                    </Presence>
                    {/* Gone the moment the finished answer is in the list, which takes its place as it stands. */}
                    {initializing && pendingPrompt?.browser && !isStreaming ? (
                        <p className="queued-message-state" role="status">{t('queue.starting')}</p>
                    ) : (isStreaming || !!openingShown) && (
                        <div className="streaming-bubble stream-active">
                            <MessageBubble
                                message={{
                                    id: -1,
                                    session_id: sessionId,
                                    role: 'assistant',
                                    content: (isStreaming && streamingContent) || '',
                                    created_at: '',
                                    rag_sources: null,
                                }}
                                isStreaming={isStreaming || !!openingShown}
                                agentSteps={isStreaming ? agentSteps : NO_STEPS}
                                agentStepsActive={isStreaming && agentSteps.some(s => s.active)}
                                cards={isStreaming ? chatCards : NO_CARDS}
                                liveStatus={isStreaming ? liveStatus : null}
                                toolStatus={isStreaming ? toolStatus : null}
                                awaitingUser={waitingOnUser}
                                turnStartedAt={turnStartedAt}
                            />
                        </div>
                    )}
                    <div ref={messagesEndRef} />
                </div>
            </div>

            {terminalShown && (
                <Suspense fallback={null}>
                    <TerminalPanelPage />
                </Suspense>
            )}

            <SessionPanel
                sessionId={sessionId}
                messages={messages}
                busy={busy}
                usage={contextUsage}
                onUsage={showContextUsage}
                onJumpToMessage={jumpToMessage}
            />

            {isDragOver && (
                <div className="drag-overlay">
                    <Upload size={32} strokeWidth={1.5} aria-hidden="true" />
                    <span>{t('chat.dropOverlay')}</span>
                </div>
            )}

            {policyToast && (
                <div className="toast policy-alert-toast" role="alert">
                    <span>{t('chat.policyBlocked', { tool: policyToast.tool })}</span>
                    {policyToast.receiptId ? (
                        <button
                            type="button"
                            className="policy-alert-toast-link"
                            onClick={() => {
                                const receiptId = policyToast.receiptId;
                                if (!receiptId) return;
                                setNotificationTypeFilter('policy_alert');
                                setNotificationPanelVisible(true);
                                setPendingReceiptScroll(receiptId);
                            }}
                        >
                            {t('chat.policyViewReceipt')}
                        </button>
                    ) : (
                        <span className="policy-alert-toast-missing">{t('activity.policy.receiptUnavailable')}</span>
                    )}
                </div>
            )}

            {voiceOpen && (
                <VoiceScreen
                    phone={phone}
                    prompt={(
                        <>
                            <PermissionPrompt sessionId={sessionId} />
                            {voiceQuestions.map((card) => (
                                <NeedsInputCard
                                    key={(card.data as { request_id: string }).request_id}
                                    data={card.data}
                                    ownField
                                    onDraft={(text) => voiceDrafts.current.set((card.data as { request_id: string }).request_id, text)}
                                    onTyping={(hasText) => questionTyped((card.data as { request_id: string }).request_id, hasText)}
                                />
                            ))}
                        </>
                    )}
                />
            )}

            <div className="input-area">
                {showScrollBtn && (
                    <button className="scroll-bottom-btn" onClick={scrollToBottom} title={t('chat.scrollBottom')} aria-label={t('chat.scrollBottom')}>
                        <ArrowDown size={16} />
                    </button>
                )}
                <div className="input-column">
                    {deletedMessage && (
                        <UndoBar key={deletedMessage.message.id} onUndo={() => { undoDeleteMessage(); inputRef.current?.focus(); }}>{t('msg.deleted')}</UndoBar>
                    )}
                    <ExportErrorBar message={exportError} onDismiss={clearExportError} dismissLabel={t('chat.dismissExportError')} />
                    <ExportErrorBar message={actionError} onDismiss={() => setActionError(null)} dismissLabel={t('chat.dismissError')} />
                    <Presence show={!!(lastIsConnectorError && lastMessage)} kind="height">
                        {lastMessage ? (
                            <ConnectorRetryBanner key={lastMessage.id} content={lastMessage.content} providers={lastConnectProviders} accounts={lastConnectAccounts} onRetry={handleRetryLast} />
                        ) : null}
                    </Presence>
                    {!voiceOpen && <PermissionPrompt sessionId={sessionId} />}
                    <ContextWarning usage={contextUsage} sessionId={sessionId} />
                    <OfflineNotice sessionId={sessionId} />
                    <QueuedMessages
                        items={queue}
                        onRemove={(id) => setQueue((q) => messageQueue.remove(q, id))}
                        onEdit={retiredAgent || queueReturningToDraft ? undefined : handleEditQueued}
                        onRetry={(id) => setQueue((q) => messageQueue.promote(q, id, 'failed', 'queued'))}
                        onSteer={isStreaming && !queueReturningToDraft && !stopping && !followupsUnavailable ? handleSteer : undefined}
                        replying={isStreaming}
                        busyRetry={!!queueHold}
                        starting={!gaiaReady}
                        windowOnly={session?.private}
                    />
                    <Composer
                        value={input}
                        onChange={setInput}
                        onSubmit={answeringId ? answerFromComposer : () => sendMessage()}
                        answering={!!answeringId}
                        onVoice={retiredAgent ? undefined : openVoiceMode}
                        onStop={handleStop}
                        streaming={isStreaming}
                        stopping={stopping}
                        queueWhileStreaming
                        waitingMessages={queue.length > 0 || comparing || initializing}
                        disabledReason={composerBlocked}
                        starting={initializing}
                        attachments={attach}
                        inputRef={inputRef}
                        preparing={preparing || pendingPrompt?.browser}
                        onEditLast={retiredAgent || queueReturningToDraft ? undefined : lastQueued ? () => handleEditQueued(lastQueued.id) : !busy ? handleEditLast : undefined}
                        placeholder={answeringId
                            ? t('composer.answerQuestion')
                            : isStreaming
                            ? t('composer.queueNext')
                            : researchMode
                            ? t('composer.researchPlaceholder')
                            : messages.length === 0 ? t('composer.placeholder') : t('composer.reply')}
                        addItems={[foldersItem]}
                        addSwitches={retiredAgent ? undefined : [researchItem, internetItem, privateItem].filter((item) => item !== null)}
                        chips={chips}
                        status={status}
                    />
                </div>
            </div>
        </main>
    );
}
