// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import React, { createContext, useCallback, useContext, useId, useLayoutEffect, useRef, useState, useEffect, useMemo } from 'react';
import type { Components, Options as MarkdownOptions } from 'react-markdown';
import { Copy, Check, AlertCircle, AlertTriangle, Trash2, RefreshCw, RotateCw, Play, Pencil, FolderOpen, Square, FileText, ScrollText, Settings, SquareTerminal, Brain, Image as ImageIcon } from 'lucide-react';
import { useTerminalStore } from '../stores/terminalStore';
import { offerCommand } from '../terminal/terminalActions';
import { runnableCommand } from '../utils/shellCommand';
import { drawMarkdown } from './render/drawMarkdown';
import { flushSync } from 'react-dom';
import { REMOTE_IMAGE_CLASS, SAFE_DISALLOWED_ELEMENTS, isUploadUrl, joinAttachmentLinks, rehypeRemoteImageLinks, safeUrlTransform, splitAttachmentLinks } from '../utils/markdown';
import { getApiBase } from '../utils/apiBase';
import { AttachmentLink } from './AttachmentLink';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import temml from 'temml';
import 'temml/dist/Temml-Local.css';
import remarkWindowsPaths from '../utils/remarkWindowsPaths';
import remarkDunderNames from '../utils/remarkDunderNames';
import { remarkDocumentBreaks, remarkSoftBreaks } from '../utils/remarkSoftBreaks';
import { remarkKeepIndent } from '../utils/remarkKeepIndent';
import { remarkSkillCommand } from '../utils/remarkSkillCommand';
import { useInstalledSkills } from '../utils/installedSkills';
import { namesASkill } from '../utils/skillCommand';
import { mergeWithBuiltinCommands } from '../utils/builtinCommands';
import { browserPaneApi } from '../stores/browserPaneStore';
import { SkillMention } from './SkillMention';
import { normalizeMathDelimiters } from '../utils/mathDelimiters';
import { remarkNumericColumns } from '../utils/remarkNumericColumns';
import { AgentActivity, InLiveRow, timelineShowsFinalGlyph, toolActionLabel } from './AgentActivity';
import { EmailConnectCta, isAuthRequiredMessage } from './email/EmailConnectCta';
import { RenderCard } from './render/RenderCard';
import * as api from '../services/api';
import { log } from '../utils/logger';
import { plainAnswerText } from '../utils/plainText';
import { calendarDaysAgo } from '../utils/format';
import { AnswerStats } from './AnswerStats';
import { ActionText, PathLink, useReveal } from './PathLink';
import { dropErrorsEchoedInAnswer, isErrorContent, isModelFailure, namesAgentLog } from '../utils/answerErrors.core';
import { SERVER_CANCELLED_TEXT, splitCutOff, turnEnding } from '../utils/turnEnding.core';
export { SERVER_CANCELLED_TEXT };

export { dropErrorsEchoedInAnswer, isErrorContent, isModelFailure, namesAgentLog, splitCutOff, turnEnding };
import { displayModelName, useInferencePlace, useModelNames } from '../stores/modelStore';
import { MODEL_WAIT_HINT_S, isModelWaitLabel } from '../utils/modelWait';
import { localizeLiveStatus } from '../utils/liveStatus';
import { eyesPhase, finalGlyph, replyMood, type EyesGlyph } from '../utils/gaiaEyes';
import { LiveEyes, MoodEyes } from './StepGlyph';
import type { Message, AgentStep, RenderCardData, SkillInfo } from '../types';
import { TurnChanges } from './TurnChanges';
import { DocumentCards } from './artifact-pane/DocumentCards';
import { samePath, useArtifactStore } from '../stores/artifactStore';
import { documentImageUrl } from '../services/artifactApi';
import { openBeside } from '../utils/openBeside';
import { findWrittenFiles, writtenFileFor } from '../utils/writtenFiles';
import { highlightAs } from '../utils/highlight';
import { goToAnchor, isTangled, onSameDrive, rehypeHeadingAnchors, rehypeInertHtml, resolveLocalPath, splitFrontMatter, splitLongMarkdown } from '../utils/markdownFile';
import { ReadAloudButton, ReadAloudError, ReadAloudNote } from './ReadAloudButton';
import { TroubleshootingReport, namesFailureRecord, type ReportClasses } from './TroubleshootingReport';
import { CODE_COLLAPSE_LINES, CODE_PREVIEW_LINES, ExpandToggle, countLines, isLongUserMessage, lineCount, messageExcerpt, sizeLabel } from './LongContent';
import { SentElementChips } from './browser-pane/ElementChip';
import { dateLocale, useT, type Translate } from '../i18n/useT';
import type { MessageKey, MessageRef } from '../i18n/registry';
import { useChatStore } from '../stores/chatStore';
import { useLogsStore } from '../stores/logsStore';
import { CLAIMS_ESCAPE } from '../hooks/useEscapeToClose';
import { useCopyFeedback } from '../hooks/useCopyFeedback';
import { AutomationNote } from './AutomationNote';
import { dropAnswerDrafts } from '../utils/answerDrafts';
import { DISK_FULL, diskFullRef } from '../utils/diskFull.core';
import { describeFailedTurn, failedTurnDetails, serverMessageText } from '../utils/failedTurn';
import { localizeServerDownReply } from '../utils/serverDownReply';
import { localizeReplyCut, splitReplyCut } from '../utils/replyCut.core';
import { splitUploadedImages } from '../utils/messageImages';
import { ImageThumbs } from './ImageThumbs';
import {
    buildCitationIndex, docForToken, findCitations, findPages,
    type CitationIndex, type CitedDoc, type FoundPage,
} from '../utils/citations';
import { WIN_PATH_ONLY_RE, findFilePaths } from '../utils/windowsPaths';
import { cleanToolCallContent } from '../utils/toolCallContent';
export { cleanToolCallContent, escapeBareNumberLines } from '../utils/toolCallContent';
import './MessageBubble.css';
import { visibleName, markStrayDirection } from './CalendarApproval';
import { pageLabel } from './settings/settingsGroups';

interface MessageBubbleProps {
    message: Message;
    isStreaming?: boolean;
    /** Agent steps to display inside this message bubble. */
    agentSteps?: AgentStep[];
    /** Whether agent steps are currently active (streaming). */
    agentStepsActive?: boolean;
    /** Live-streaming cards (issue #2108). `message.cards` wins when set —
     *  this prop carries in-flight cards for the synthetic streaming bubble,
     *  mirroring how `agentSteps` reaches it. */
    cards?: RenderCardData[];
    /** Called when user clicks the delete button. */
    onDelete?: (messageId: number) => void;
    /** Called when user clicks the resend button (user messages only). */
    onResend?: (message: Message) => void;
    /** More message actions, before Copy (e.g. Retry with…). */
    extraActions?: React.ReactNode;
    /** Shows a labelled Try again under a failed, cut-off or stopped reply, which asks the user to press it. */
    onTryAgain?: () => void;
    /** Asks the same question again with the same model (answers only). */
    onRegenerate?: () => void;
    /** Opens this message for editing (user messages only). */
    onEditStart?: (message: Message) => void;
    /** Whether this message is open for editing. */
    editing?: boolean;
    /** Text typed into the editor before it last closed; null starts from the message. */
    editDraft?: string | null;
    onEditDraft?: (text: string) => void;
    /** Sends the edited text in place of this message and everything after it. */
    onEdit?: (message: Message, text: string) => void;
    onEditCancel?: () => void;
    /** Later messages that Resend or Edit on this message delete for good; above zero, they ask first. */
    laterCount?: number;
    /** Shows Continue under a stopped reply that wrote something. */
    onContinue?: () => void;
    /** The chat's latest answer, whose actions stay in view. */
    latest?: boolean;
    /** Total wall-clock latency in ms (time from user message to response completion). */
    latencyMs?: number;
    /** A fix under the bubble explains the failure, so it drops its own banner. */
    fixShownBelow?: boolean;
    /** The model's current phase while streaming; null shows "Thinking". */
    liveStatus?: string | null;
    /** What a running tool's own model calls are doing; shown on that tool's row. */
    toolStatus?: string | null;
    /** The run is blocked on the user's approval or answer; the indicator says so instead of timing the model. */
    awaitingUser?: boolean;
    /** When the running turn began, so its live clock counts from there after a chat switch too. */
    turnStartedAt?: number;
}



/**
 * Live status next to GAIA's name: the model's current phase ("Reading your request",
 * "Reasoning — 38 words so far"), or "Thinking" until the first one arrives.
 * One calm line in the UI font; the whole label shows at once.
 */
function ThinkingIndicator({ active, label, awaitingUser = false, glyph = 'brain' }: { active: boolean; label?: string | null; awaitingUser?: boolean; glyph?: EyesGlyph }) {
    const t = useT();
    const text = awaitingUser ? t('activity.waiting') : (label ? localizeLiveStatus(t, label) : t('msg.thinking'));
    const elapsed = useElapsedSeconds(active, text);
    // One clock for the whole silent wait: a repeated or retried phase must not restart it.
    const waitingOnModel = active && !awaitingUser && isModelWaitLabel(label);
    const modelWaitElapsed = useElapsedSeconds(waitingOnModel);
    const place = useInferencePlace();
    // On a run's live line, that line's eyes and clock already show.
    const inRow = useContext(InLiveRow);

    // Her mood often arrives with the answer's first words: the eyes stay to play it, then fold away.
    if (!active) return <MoodEyes glyph={glyph} />;

    const showModelWaitHint = waitingOnModel && modelWaitElapsed >= MODEL_WAIT_HINT_S;

    return (
        <span className={`thinking-indicator${!awaitingUser ? ' is-live' : ''}`}>
            {!inRow && <span className="step-glyph is-live" aria-hidden="true"><LiveEyes phase={eyesPhase(label, awaitingUser)} /></span>}
            <span>
                <span className="thinking-indicator-text">{text}</span>
                {!inRow?.clock && !awaitingUser && elapsed >= PHASE_ELAPSED_MIN_S && (
                    <span className="thinking-indicator-elapsed"> · <bdi dir="ltr">{elapsed}s</bdi></span>
                )}
            </span>
            {showModelWaitHint && (
                <span className="thinking-indicator-hint" role="status">{place?.remote === false ? t('live.localModelWaitHint', { n: String(MODEL_WAIT_HINT_S) }) : t('live.modelWaitHint')}</span>
            )}
        </span>
    );
}


/** A phase shorter than this needs no clock; past it, the count shows GAIA is still working. */
const PHASE_ELAPSED_MIN_S = 3;

/** Whole seconds `active` has held; resets when it drops or `key` changes. */
function useElapsedSeconds(active: boolean, key?: string): number {
    const [elapsed, setElapsed] = useState(0);
    useEffect(() => {
        setElapsed(0);
        if (!active) return;
        const started = Date.now();
        const t = setInterval(() => setElapsed(Math.floor((Date.now() - started) / 1000)), 1000);
        return () => clearInterval(t);
    }, [active, key]);
    return elapsed;
}

const CHAT_REPORT_CLASSES: ReportClasses = {
    root: 'msg-report',
    button: 'msg-try-again',
    hint: 'msg-report-hint',
    error: 'msg-report-error',
};

const dateFormats = new Map<string, Intl.DateTimeFormat>();

/** Building a formatter costs far more than using one, and every message shows two timestamps. */
function dateFormat(locale: string | undefined, options: Intl.DateTimeFormatOptions): Intl.DateTimeFormat {
    const key = `${locale ?? ''}|${JSON.stringify(options)}`;
    let format = dateFormats.get(key);
    if (!format) {
        format = new Intl.DateTimeFormat(locale, options);
        dateFormats.set(key, format);
    }
    return format;
}

const FULL_TIMESTAMP: Intl.DateTimeFormatOptions = {
    month: 'short', day: 'numeric', year: 'numeric',
    hour: 'numeric', minute: '2-digit', second: '2-digit', hour12: true,
};
const SHORT_TIME: Intl.DateTimeFormatOptions = { hour: 'numeric', minute: '2-digit' };
const SHORT_DATE: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' };
const SHORT_DATE_YEAR: Intl.DateTimeFormatOptions = { ...SHORT_DATE, year: 'numeric' };

/** Format a full absolute timestamp for the stats tooltip. */
function formatFullTimestamp(iso: string, t: Translate): string {
    if (!iso) return '';
    return dateFormat(dateLocale(t), FULL_TIMESTAMP).format(new Date(iso));
}

/** "11:13 PM" today, "Yesterday, 4:10 PM", "Nov 9, 4:10 PM" this year, with the year before that. */
export function formatShortTimestamp(iso: string, t: Translate, now: Date = new Date()): string {
    if (!iso) return '';
    const when = new Date(iso);
    const locale = dateLocale(t);
    const time = dateFormat(locale, SHORT_TIME).format(when);
    const daysAgo = calendarDaysAgo(when, now);
    if (daysAgo === 0) return time;
    if (daysAgo === 1) return t('msg.yesterdayAt', { time });
    return dateFormat(locale, when.getFullYear() === now.getFullYear() ? SHORT_DATE : SHORT_DATE_YEAR).format(when);
}

const EDITOR_MAX_HEIGHT = 320;

/** A sent message opened for editing: Enter sends it again, Escape puts it back. */
function MessageEditor({ original, draft, onDraft, onSend, onCancel, confirming = false }: {
    original: string;
    draft?: string | null;
    onDraft?: (text: string) => void;
    onSend: (text: string) => void;
    onCancel: () => void;
    /** The delete-later-messages question is open and owns the buttons. */
    confirming?: boolean;
}) {
    const t = useT();
    // Attachments stay out of the text box and go back on when the edit is sent.
    const { text: originalText, links } = useMemo(() => splitAttachmentLinks(original), [original]);
    const [text, setText] = useState(() => (draft != null ? splitAttachmentLinks(draft).text : originalText));
    const ref = useRef<HTMLTextAreaElement>(null);
    const changed = text.trim() !== '' && text !== originalText;
    const send = () => onSend(joinAttachmentLinks(text, links));

    useLayoutEffect(() => {
        const el = ref.current;
        if (!el) return;
        el.focus();
        el.setSelectionRange(el.value.length, el.value.length);
    }, []);

    useLayoutEffect(() => {
        const el = ref.current;
        if (!el) return;
        el.style.height = 'auto';
        el.style.height = `${Math.min(el.scrollHeight, EDITOR_MAX_HEIGHT)}px`;
    }, [text]);

    const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
        if (e.key === 'Escape') {
            e.preventDefault();
            onCancel();
        } else if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            if (changed && !confirming) send();
        }
    };

    return (
        <div className="msg-edit">
            <textarea
                ref={ref}
                className="msg-edit-input"
                value={text}
                onChange={(e) => { setText(e.target.value); onDraft?.(e.target.value); }}
                onKeyDown={handleKeyDown}
                aria-label={t('msg.editLabel')}
                readOnly={confirming}
                rows={1}
                dir="auto"
                {...CLAIMS_ESCAPE}
            />
            {links.length > 0 && (
                <ul className="msg-edit-attachments" aria-label={t('composer.attached')}>
                    {links.map((l, i) => (
                        <li key={i} className="msg-edit-attachment">
                            <FileText size={14} aria-hidden="true" />
                            <span className="msg-edit-attachment-name" title={l.name} dir="auto">{l.name}</span>
                        </li>
                    ))}
                </ul>
            )}
            {!confirming && (
                <div className="msg-edit-actions">
                    <button type="button" className="btn-secondary msg-edit-btn" onClick={onCancel}>{t('msg.editCancel')}</button>
                    <button type="button" className="btn-primary msg-edit-btn" onClick={send} disabled={!changed}>
                        {t('msg.editSend')}
                    </button>
                </div>
            )}
        </div>
    );
}

const SCHEDULE_RUN_MARKER = /^\[schedule-run\] Run #(\d+) \u00b7 (.+)$/;

/** Map comma-separated internal tool IDs from restart_recovery into localized action labels. */
function formatCutOffTools(
    rawTools: string,
    say: (key: MessageKey, params?: MessageRef['params']) => string,
): string {
    const labels = rawTools
        .split(',')
        .map((name) => toolActionLabel(name, say))
        .filter(Boolean);
    return Array.from(new Set(labels)).join(', ');
}

export function MessageBubble({ message, isStreaming, agentSteps, agentStepsActive, cards, onDelete, onResend, extraActions, onTryAgain, onContinue, onRegenerate, onEditStart, editing = false, editDraft = null, onEditDraft, onEdit, onEditCancel, laterCount = 0, latest = false, latencyMs, fixShownBelow = false, liveStatus, toolStatus, awaitingUser, turnStartedAt }: MessageBubbleProps) {
    const t = useT();
    useModelNames();
    const echo = useMemo(() => {
        if (message.role !== 'assistant' || !agentSteps) return { steps: agentSteps, echoed: false, endedBy: null };
        const steps = dropAnswerDrafts(agentSteps, message.content);
        return isStreaming ? { steps, echoed: false, endedBy: null } : dropErrorsEchoedInAnswer(steps, message.content);
    }, [agentSteps, message.content, message.role, isStreaming]);
    const isError = message.role === 'assistant'
        && (echo.echoed || message.failed === true || message.stalled === true || isErrorContent(message.content));
    const place = useInferencePlace();
    const showServerLog = useLogsStore((s) => s.show);
    const openSettings = useChatStore((s) => s.openSettings);
    const jumpToSetting = useChatStore((s) => s.jumpToSetting);
    const replyCut = useMemo(
        () => (message.role === 'assistant' && !isStreaming ? splitReplyCut(message.content, message.failure) : null),
        [message.content, message.failure, message.role, isStreaming],
    );
    // A partial answer's own words say nothing about the failure; its note does.
    const failedTurn = useMemo(
        () => (isError && !isStreaming ? describeFailedTurn(replyCut?.note ?? message.content) : null),
        [isError, isStreaming, message.content, replyCut],
    );
    const stopState = message.role === 'assistant'
        ? message.stopState ?? (message.content.trim() === SERVER_CANCELLED_TEXT ? 'stopped' : undefined)
        : undefined;
    const cutOff = useMemo(
        () => (message.role === 'assistant' && !isStreaming ? splitCutOff(message.content) : null),
        [message.content, message.role, isStreaming],
    );
    // The error that ended a partly written answer, shown apart from the answer.
    const endedBy = cutOff ? null : replyCut?.note ?? echo.endedBy;
    // What the user typed is never agent output — render it verbatim.
    // Memoized because the assistant path runs a brace-depth parser.
    const userParts = useMemo(
        () => (message.role === 'user' ? splitUploadedImages(message.content) : null),
        [message.content, message.role],
    );
    const cleanedContent = useMemo(
        () => {
            if (userParts) return markStrayDirection(userParts.text);
            const body = cutOff ?? replyCut
                ? (cutOff ?? replyCut)!.body
                : endedBy ? message.content.trimEnd().slice(0, -endedBy.length) : message.content;
            return cleanToolCallContent(body, Boolean(isStreaming));
        },
        [message.content, userParts, isStreaming, cutOff, replyCut, endedBy],
    );
    // A reply the model server's outage ended reads in the interface language;
    // unmatched wording stays as the backend sent it.
    const serverDownContent = useMemo(
        () => (message.role === 'assistant' && !isStreaming
            ? localizeServerDownReply(t, cleanedContent, message.failure)
            : cleanedContent),
        [cleanedContent, isStreaming, message.failure, message.role, t],
    );
    // What the user typed marks the skill or built-in command it ran; an answer is left as written.
    const namesSkill = userParts !== null && namesASkill(userParts.text);
    const installed = useInstalledSkills(namesSkill);
    const userSkills = useMemo(
        () => (namesSkill ? mergeWithBuiltinCommands(installed, !!browserPaneApi(), (key) => t(key)) : null),
        [namesSkill, installed, t],
    );
    // What GAIA's eyes settle on once the reply is done: a strong reaction's icon,
    // a question mark when it ends on a question, otherwise the brain.
    const settledMood = useMemo(
        () => (message.role === 'assistant' && !isStreaming ? replyMood(cleanedContent) : null),
        [message.role, isStreaming, cleanedContent],
    );
    const final = message.role === 'assistant' && !isError
        ? finalGlyph(settledMood, isStreaming ? '' : cleanedContent)
        : 'brain';
    // Where this turn's mood and icon live: on its last thought, or on a line of their own.
    // Decided once, so nothing appears or moves when the reply finishes.
    // A turn that ended short stays open, so the user sees what happened.
    const endedShort = message.role === 'assistant' && !isStreaming
        && turnEnding(message.content, stopState, isError || Boolean(endedBy)) !== undefined;
    const finalOnTimeline = useMemo(() => timelineShowsFinalGlyph(echo.steps ?? [], cleanedContent), [echo.steps, cleanedContent]);
    const hasAnswerText = Boolean(cleanedContent.trim()) && !(stopState && cleanedContent.trim() === SERVER_CANCELLED_TEXT);
    // Stopped before its answer: what it had written to the user is in its notes, so Copy takes those.
    const stoppedNotes = useMemo(
        () => (stopState && !hasAnswerText && !isStreaming
            ? (echo.steps ?? []).filter((s) => s.type === 'commentary').map((s) => s.detail?.trim() ?? '').filter(Boolean).join('\n\n')
            : ''),
        [stopState, hasAnswerText, isStreaming, echo.steps],
    );
    const summaryFiles = message.turnSummary?.files;
    const writtenFiles = useMemo(() => summaryFiles?.map((f) => f.path) ?? [], [summaryFiles]);
    // A picture or track GAIA generated already has its own card in the answer.
    const summaryOutputs = message.turnSummary?.outputs;
    const cardFiles = useMemo(() => {
        const inline = (summaryOutputs ?? []).filter((o) => (o.kind === 'image' || o.kind === 'audio') && o.path);
        return writtenFiles.filter((path) => !inline.some((o) => samePath(o.path!, path)));
    }, [writtenFiles, summaryOutputs]);
    const readAloudId = `${message.session_id}:${message.id}`;
    const [copyState, copy] = useCopyFeedback();
    const [confirmDelete, setConfirmDelete] = useState(false);
    const collapsibleUser = message.role === 'user' && isLongUserMessage(message.content);
    const excerpt = useMemo(() => (collapsibleUser ? messageExcerpt(message.content) : null), [collapsibleUser, message.content]);
    const [userExpanded, setUserExpanded] = useState(false);
    const userBodyId = useId();
    const userBodyRef = useRef<HTMLDivElement>(null);
    const scrollAfterCollapseRef = useRef(false);
    const toggleUserExpanded = useCallback(() => {
        if (userExpanded) scrollAfterCollapseRef.current = true;
        setUserExpanded(!userExpanded);
    }, [userExpanded]);
    useEffect(() => {
        // Collapsing from far down the page would leave the reader past the message.
        if (userExpanded || !scrollAfterCollapseRef.current) return;
        scrollAfterCollapseRef.current = false;
        userBodyRef.current?.scrollIntoView?.({ block: 'nearest' });
    }, [userExpanded]);
    const deleteTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

    // Clean up timers on unmount to avoid setState on unmounted component
    useEffect(() => {
        return () => {
            if (deleteTimerRef.current) clearTimeout(deleteTimerRef.current);
        };
    }, []);

    const handleCopy = useCallback(() => {
        copy(message.role === 'assistant' ? plainAnswerText(hasAnswerText ? cleanedContent : stoppedNotes) : message.content);
    }, [copy, cleanedContent, hasAnswerText, stoppedNotes, message.content, message.role]);

    const handleDelete = useCallback(() => {
        if (!confirmDelete) {
            setConfirmDelete(true);
            if (deleteTimerRef.current) clearTimeout(deleteTimerRef.current);
            deleteTimerRef.current = setTimeout(() => setConfirmDelete(false), 3000);
            return;
        }
        // Second click = confirmed
        setConfirmDelete(false);
        if (deleteTimerRef.current) clearTimeout(deleteTimerRef.current);
        onDelete?.(message.id);
    }, [confirmDelete, message.id, onDelete]);

    const [pendingDrop, setPendingDrop] = useState<(() => void) | null>(null);
    const askBeforeDropping = useCallback((go: () => void) => {
        if (laterCount > 0) setPendingDrop(() => go);
        else go();
    }, [laterCount]);

    const handleResend = useCallback(() => {
        askBeforeDropping(() => onResend?.(message));
    }, [message, onResend, askBeforeDropping]);

    // Tooltip shown on hover anywhere over the bubble — full absolute
    // timestamp (e.g. "Apr 25, 2026, 11:02:04 PM"). Both user and assistant
    // bubbles get one; previously only the assistant had a visible
    // timestamp readout via msg-stats-ts.
    const hoverTimestamp = message.created_at
        ? t(message.role === 'user' ? 'msg.sent' : 'msg.replied', { time: formatFullTimestamp(message.created_at, t) })
        : undefined;

    const runMarker = message.role === 'system' ? SCHEDULE_RUN_MARKER.exec(message.content) : null;
    if (runMarker) {
        return <div className="msg-run-divider" role="separator">{t('msg.scheduledRun', { n: runMarker[1], time: runMarker[2] })}</div>;
    }

    if (message.automation) {
        return (
            <div className="msg msg-automation" title={hoverTimestamp}>
                <AutomationNote
                    origin={message.automation}
                    failed={message.failed}
                    text={message.content}
                    actions={(
                        <div className="msg-actions">
                            <button
                                type="button"
                                className={`msg-copy ${copyState === 'idle' ? '' : copyState}`}
                                onClick={handleCopy}
                                title={copyState === 'copied' ? t('msg.copied') : copyState === 'failed' ? t('msg.copyFailed') : t('msg.copy')}
                                aria-label={copyState === 'copied' ? t('msg.copiedAria') : copyState === 'failed' ? t('msg.copyFailed') : t('msg.copy')}
                            >
                                {copyState === 'copied' ? <Check size={12} /> : copyState === 'failed' ? <AlertCircle size={12} /> : <Copy size={12} />}
                            </button>
                            {onDelete && (
                                <button
                                    type="button"
                                    className={`msg-action-btn msg-delete ${confirmDelete ? 'confirm' : ''}`}
                                    onClick={handleDelete}
                                    title={confirmDelete ? t('msg.confirmDelete') : t('msg.delete')}
                                    aria-label={confirmDelete ? t('msg.confirmDeleteAria') : t('msg.delete')}
                                >
                                    <Trash2 size={12} />
                                </button>
                            )}
                        </div>
                    )}
                >
                    <RenderedContent content={message.content} sessionId={message.session_id} />
                </AutomationNote>
            </div>
        );
    }

    return (
        <div
            className={`msg msg-${message.role} ${isError ? 'msg-error' : ''}${latest ? ' msg-latest' : ''}`}
            title={hoverTimestamp}
        >
            <div className="msg-inner">
                <div className="msg-header">
                    <div className="msg-header-left" />
                    {!isStreaming && !editing && (
                        <div className="msg-actions">
                            {message.role === 'user' && onEditStart && onEdit && (
                                <button
                                    type="button"
                                    className="msg-action-btn"
                                    onClick={() => onEditStart(message)}
                                    title={t('msg.edit')}
                                    aria-label={t('msg.edit')}
                                >
                                    <Pencil size={12} />
                                </button>
                            )}
                            {/* Resend button - user messages only */}
                            {message.role === 'user' && onResend && (
                                <button
                                    className="msg-action-btn"
                                    onClick={handleResend}
                                    title={t('msg.resend')}
                                    aria-label={t('msg.resend')}
                                >
                                    <RefreshCw size={12} />
                                </button>
                            )}
                            {message.role === 'assistant' && onRegenerate && (
                                <button
                                    type="button"
                                    className="msg-action-btn"
                                    onClick={onRegenerate}
                                    title={t('msg.tryAgain')}
                                    aria-label={t('msg.tryAgain')}
                                >
                                    <RotateCw size={12} />
                                </button>
                            )}
                            {extraActions}
                            {message.role === 'assistant' && !isError && hasAnswerText && (
                                <ReadAloudButton messageId={readAloudId} content={cleanedContent} />
                            )}
                            {(hasAnswerText || stoppedNotes) && (
                                <button
                                    className={`msg-copy ${copyState === 'idle' ? '' : copyState}`}
                                    onClick={handleCopy}
                                    title={copyState === 'copied' ? t('msg.copied') : copyState === 'failed' ? t('msg.copyFailed') : t('msg.copy')}
                                    aria-label={copyState === 'copied' ? t('msg.copiedAria') : copyState === 'failed' ? t('msg.copyFailed') : t('msg.copy')}
                                >
                                    {copyState === 'copied' ? <Check size={12} /> : copyState === 'failed' ? <AlertCircle size={12} /> : <Copy size={12} />}
                                </button>
                            )}
                            {/* Delete button */}
                            {onDelete && (
                                <button
                                    className={`msg-action-btn msg-delete ${confirmDelete ? 'confirm' : ''}`}
                                    onClick={handleDelete}
                                    title={confirmDelete ? t('msg.confirmDelete') : t('msg.delete')}
                                    aria-label={confirmDelete ? t('msg.confirmDeleteAria') : t('msg.delete')}
                                >
                                    <Trash2 size={12} />
                                </button>
                            )}
                        </div>
                    )}
                </div>
                <div className="msg-body">
                    {/* The turn as a timeline; the live line sits where the next step will appear */}
                    {message.role === 'assistant' && ((echo.steps && echo.steps.length > 0) || isStreaming) && (
                        <AgentActivity
                            steps={echo.steps ?? []}
                            isActive={agentStepsActive ?? false}
                            running={!!isStreaming}
                            awaitingUser={awaitingUser}
                            toolStatus={isStreaming ? toolStatus : null}
                            answer={isStreaming ? undefined : cleanedContent}
                            workedMs={latencyMs}
                            keepOpen={endedShort}
                            startedAt={isStreaming ? turnStartedAt : undefined}
                            liveLine={isStreaming && (
                                <ThinkingIndicator active={!!agentStepsActive || !cleanedContent} label={liveStatus} awaitingUser={awaitingUser} glyph={final} />
                            )}
                            modelWorking={!!isStreaming && (!!agentStepsActive || !cleanedContent)}
                            livePhase={eyesPhase(liveStatus, !!awaitingUser)}
                            // Only once the live line is gone: while it shows, it has the eyes.
                            moodHost={finalOnTimeline && (isStreaming ? !agentStepsActive && !!cleanedContent : latest)}
                            finalGlyph={final}
                        />
                    )}
                    {message.role === 'assistant' && !isStreaming && !finalOnTimeline && (
                        <MoodEyes glyph={final} playMood={latest} />
                    )}
                    {isError && !fixShownBelow && (
                        <div className="error-banner">
                            <AlertTriangle size={14} />
                            <span>{t(failedTurn && failedTurn.kind !== 'unknown' ? `failedTurn.${failedTurn.kind}.title` : 'msg.error')}</span>
                        </div>
                    )}
                    {/* Structured cards (#2108) — finalized message.cards wins;
                        the prop is the live-streaming path. Always above the
                        markdown content. */}
                    {(message.cards ?? cards)?.map((card, i) => (
                        <RenderCard key={i} render={card.render} data={card.data} />
                    ))}
                    {message.page_elements && message.page_elements.length > 0 && (
                        <SentElementChips elements={message.page_elements} />
                    )}
                    {/* The cursor is a streaming indicator, not decoration — it never
                        outlives the write. See docs/spec/gaia-design-language.mdx. */}
                    {editing && onEdit ? (
                        <MessageEditor
                            original={message.content}
                            draft={editDraft}
                            onDraft={onEditDraft}
                            onSend={(text) => askBeforeDropping(() => onEdit(message, text))}
                            onCancel={() => { setPendingDrop(null); onEditCancel?.(); }}
                            confirming={pendingDrop !== null && !isStreaming}
                        />
                    ) : collapsibleUser ? (
                        <>
                            {!userExpanded && excerpt ? (
                                <div ref={userBodyRef} id={userBodyId} className="msg-excerpt md-content">
                                    <div className="msg-excerpt-lines" dir="auto">{excerpt.head}</div>
                                    <div className="msg-excerpt-gap">{t.plural('msg.moreLines', excerpt.hidden)}</div>
                                    <div className="msg-excerpt-lines" dir="auto">{excerpt.tail}</div>
                                </div>
                            ) : (
                                <div
                                    ref={userBodyRef}
                                    id={userBodyId}
                                    className={`msg-collapsible${userExpanded ? '' : ' is-collapsed'}`}
                                >
                                    <RenderedContent content={cleanedContent} sessionId={message.session_id} skills={userSkills} keepIndent={message.role === 'user'} />
                                </div>
                            )}
                            <ExpandToggle
                                expanded={userExpanded}
                                onToggle={toggleUserExpanded}
                                controls={userBodyId}
                                collapsedLabel={t.hint(t('msg.showAll'), sizeLabel(t, message.content))}
                                expandedLabel={t('msg.showLess')}
                                className="msg-expand-toggle"
                            />
                        </>
                    ) : failedTurn?.raw ? (
                        <>
                            <p className="msg-failed-lead">{t(`failedTurn.${failedTurn.kind}.body`)}</p>
                            <details className="msg-failed-details">
                                <summary>{t('failedTurn.details')}</summary>
                                <RenderedContent content={failedTurnDetails(cleanedContent)} />
                            </details>
                        </>
                    ) : !(stopState && cleanedContent.trim() === SERVER_CANCELLED_TEXT) && (
                        <RenderedContent content={serverDownContent !== cleanedContent ? serverDownContent : failedTurn ? serverMessageText(t, cleanedContent) : cleanedContent} sessionId={message.session_id} showCursor={isStreaming && !!cleanedContent && !agentStepsActive} isStreaming={isStreaming} writtenFiles={writtenFiles} skills={userSkills} keepIndent={message.role === 'user'} />
                    )}
                    {message.role === 'assistant' && <DocumentCards files={cardFiles} live={!!isStreaming} message={message.id} latest={latest} />}
                    {!editing && userParts && <ImageThumbs images={userParts.images} />}
                    {pendingDrop && !isStreaming && (
                        <div className="msg-drop-confirm" role="alertdialog" aria-labelledby={`${userBodyId}-drop`}>
                            <span id={`${userBodyId}-drop`}>{t.plural('msg.dropLater', laterCount)}</span>
                            <div className="msg-edit-actions">
                                <button type="button" className="btn-secondary msg-edit-btn" onClick={() => setPendingDrop(null)} autoFocus>
                                    {t('msg.editCancel')}
                                </button>
                                <button type="button" className="btn-primary msg-edit-btn" onClick={() => { setPendingDrop(null); pendingDrop(); }}>
                                    {t('msg.dropLaterGo')}
                                </button>
                            </div>
                        </div>
                    )}
                    {stopState && (
                        <div className={`msg-stopped${stopState === 'unconfirmed' || message.stopError ? ' is-unconfirmed' : ''}`} role="note">
                            <Square size={9} fill="currentColor" aria-hidden="true" />
                            <span>
                                {stopState === 'unconfirmed'
                                    ? t('msg.stoppedUnconfirmed')
                                    : message.stopError
                                        ? t('msg.stoppedError', { error: message.stopError })
                                        : t('msg.stopped')}
                            </span>
                        </div>
                    )}
                    {cutOff && (
                        <p className="msg-cut-off" role="note">
                            {t.compose((say) => [
                                cutOff.tools ? say('msg.cutOff.toolsRan', { tools: formatCutOffTools(cutOff.tools, say) }) : '',
                                say(cutOff.notice),
                                // It names the buttons, so only beside them.
                                cutOff.ranCommands && onContinue ? say('msg.cutOff.ranCommands') : '',
                            ].filter(Boolean).join(' '))}
                        </p>
                    )}
                    {endedBy && (
                        <p className="msg-cut-off" role="note" dir="auto">{replyCut ? localizeReplyCut(t, endedBy) : serverMessageText(t, endedBy)}</p>
                    )}
                    {message.notSaved && !isError && (
                        <p className="msg-cut-off" role="alert" dir="auto">{serverMessageText(t, message.notSaved)}</p>
                    )}
                    {onContinue && !isStreaming && (stopState
                        ? cleanedContent.trim() && cleanedContent.trim() !== SERVER_CANCELLED_TEXT
                        // Cut off after it ran tools: picking up beats running them all again.
                        : !!cutOff?.tools) && (
                        <button type="button" className="msg-try-again" onClick={onContinue}>
                            <Play size={12} aria-hidden="true" />
                            {t('msg.continue')}
                        </button>
                    )}
                    {onTryAgain && !isStreaming && (
                        <button type="button" className="msg-try-again" onClick={onTryAgain}>
                            <RotateCw size={12} aria-hidden="true" />
                            {t('msg.tryAgain')}
                        </button>
                    )}
                    {failedTurn?.kind === 'memoryDamaged' && (
                        <button type="button" className="msg-try-again" onClick={() => useChatStore.getState().setShowMemoryDashboard(true)}>
                            <Brain size={12} aria-hidden="true" />
                            {t('appHelp.open.memory')}
                        </button>
                    )}
                    {failedTurn?.sections.map((section) => (
                        <button
                            key={section}
                            type="button"
                            className="msg-try-again"
                            onClick={() => {
                                const target = failedTurn?.targets[section];
                                if (target) jumpToSetting({ section, target });
                                else openSettings(section);
                            }}
                        >
                            <Settings size={12} aria-hidden="true" />
                            {t.compose((say) => say('failedTurn.openSettings', { tab: say(pageLabel(section)) }))}
                        </button>
                    ))}
                    {/* The agent itself stopped: its own log says why, not the model server's. */}
                    {(isError || endedBy) && !isStreaming && namesAgentLog(endedBy ?? message.content) ? (
                        <button type="button" className="msg-try-again" onClick={() => showServerLog('agent')}>
                            <ScrollText size={12} aria-hidden="true" />
                            {t('logs.agentLog')}
                        </button>
                    ) : (isError || (message.role === 'assistant' && isModelFailure(message.content))) && message.failure !== DISK_FULL && !diskFullRef(message.content) && !isStreaming && failedTurn?.kind !== 'memoryDamaged' && (message.turnSummary?.model?.remote ?? place?.remote) === false && (
                        /* A local model failed: what Lemonade and its backend wrote says why. Older turns fall back to the picked model. */
                        <button type="button" className="msg-try-again" onClick={() => showServerLog('model_server')}>
                            <ScrollText size={12} aria-hidden="true" />
                            {t('logs.serverLog')}
                        </button>
                    )}
                    {message.role === 'assistant' && !isStreaming && (namesFailureRecord(message.content) || namesFailureRecord(message.failureText ?? '')) && (
                        <TroubleshootingReport classes={CHAT_REPORT_CLASSES} note={t('msg.reportNote')} />
                    )}
                    {message.role === 'assistant'
                        && !isStreaming
                        && isAuthRequiredMessage(cleanedContent) && (
                        <EmailConnectCta content={cleanedContent} />
                    )}
                    {message.role === 'assistant' && !isStreaming && (message.stats || latencyMs != null || message.created_at) && (
                        <div className="msg-stats" aria-label={t('msg.about')}>
                            {message.created_at && (
                                <span className="msg-stats-ts" title={formatFullTimestamp(message.created_at, t)}>
                                    {formatShortTimestamp(message.created_at, t)}
                                </span>
                            )}
                            {message.stats?.retried && message.stats.model && (
                                <span title={t('msg.retriedWithTitle', { model: message.stats.model })}>{displayModelName(message.stats.model)}</span>
                            )}
                            {!message.stats?.retried && message.stats?.route?.model && (
                                <span className="msg-stats-route" title={t('msg.route', { reason: message.stats.route.reason ?? '' })}>
                                    {displayModelName(message.stats.route.model)}
                                </span>
                            )}
                            <AnswerStats latencyMs={latencyMs} stats={message.stats} ended={turnEnding(message.content, stopState, isError || Boolean(endedBy))} />
                        </div>
                    )}
                    {message.role === 'assistant' && !isStreaming && message.stats?.route?.degraded && message.stats.route.notice && (
                        <div className="msg-route-notice" role="status">{message.stats.route.notice}</div>
                    )}
                    {message.role === 'assistant' && !isStreaming && message.id > 0 && message.session_id && (
                        <TurnChanges
                            sessionId={message.session_id}
                            messageId={message.id}
                        />
                    )}
                    {message.role === 'assistant' && <ReadAloudNote messageId={readAloudId} />}
                    {message.role === 'assistant' && <ReadAloudError messageId={readAloudId} />}
                </div>
            </div>
        </div>
    );
}

/** Whether the markdown being rendered is still streaming in. */
const StreamingContext = createContext(false);

/** Custom code block with copy button; a long one opens collapsed to a preview. */
function CodeBlock({ lang, code }: { lang: string; code: string }) {
    const t = useT();
    const [copyState, copy] = useCopyFeedback();
    const [expanded, setExpanded] = useState(false);
    const streaming = useContext(StreamingContext);
    const bodyId = useId();
    const lines = countLines(code);
    // Coloured once it has all arrived: a half-written string would recolour everything after it.
    const tokens = useMemo(() => (streaming ? [{ text: code, kind: undefined }] : highlightAs(code, lang)), [streaming, code, lang]);
    // While streaming, cap as soon as the preview fills so the block never grows and then shrinks.
    const collapsible = lines > (streaming ? CODE_PREVIEW_LINES : CODE_COLLAPSE_LINES);
    const collapsed = collapsible && !expanded;
    const terminalAvailable = useTerminalStore((s) => s.available);
    // Offered once the answer has finished, so a half-streamed command is never typed.
    const command = terminalAvailable && !streaming ? runnableCommand(lang, code) : null;

    return (
        // Code reads left to right even inside an Arabic answer.
        <div className={`code-block${collapsed ? ' is-collapsed' : ''}`} dir="ltr">
            <div className="code-header">
                <span className="code-lang">{lang || 'code'}</span>
                <div className="code-actions">
                    <button
                        className={`code-copy ${copyState === 'idle' ? '' : copyState}`}
                        onClick={() => copy(code)}
                        title={copyState === 'copied' ? t('msg.copied') : copyState === 'failed' ? t('msg.copyFailed') : t('code.copy')}
                        aria-label={copyState === 'copied' ? t('msg.copiedAria') : copyState === 'failed' ? t('msg.copyFailed') : t('code.copyAria')}
                    >
                        {copyState === 'copied' ? <Check size={13} /> : copyState === 'failed' ? <AlertCircle size={13} /> : <Copy size={13} />}
                        <span>{copyState === 'copied' ? t('code.copied') : copyState === 'failed' ? t('msg.copyFailed') : t('code.copy')}</span>
                    </button>
                    {command && (
                        <button
                            className="code-copy code-run"
                            onClick={() => offerCommand(command)}
                            title={t('terminal.runTitle')}
                        >
                            <SquareTerminal size={13} aria-hidden="true" />
                            <span>{t('terminal.run')}</span>
                        </button>
                    )}
                </div>
            </div>
            <pre id={bodyId}><code>{tokens.map(({ text, kind }, i) => (kind ? <span key={i} className={`tok-${kind}`}>{text}</span> : text))}</code></pre>
            {collapsible && (
                <ExpandToggle
                    expanded={expanded}
                    onToggle={() => setExpanded((v) => !v)}
                    controls={bodyId}
                    collapsedLabel={t('code.expand', { size: lineCount(t, lines) })}
                    expandedLabel={t('code.collapse')}
                    className="code-expand-toggle"
                />
            )}
        </div>
    );
}

/** Markdown renderer using react-markdown with GFM support. */
// ── File Path Linkification ──────────────────────────────────────────────

/** Paths of the files this answer's turn wrote (`turn_summary.files`). */
const WrittenFilesContext = createContext<readonly string[]>([]);

function inlineCodePath(children: React.ReactNode): string | null {
    if (typeof children !== 'string') return null;
    const text = children.trim();
    return WIN_PATH_ONLY_RE.test(text) ? text : null;
}

/** The path with a line break allowed after each folder, so a long one wraps between names. */
function breakableAtFolders(text: string): React.ReactNode {
    return text.split(/(?<=[\\/])/).map((part, i) => <React.Fragment key={i}>{i > 0 && <wbr />}{part}</React.Fragment>);
}

/** Opens *path* beside the chat. A path this answer didn't write may be one the chat can't show: *instead* then runs. */
function useOpenBeside(path: string, instead: () => void): () => void {
    const chat = useContext(CitationChatContext);
    const written = useContext(WrittenFilesContext);
    return () => {
        const own = written.find((f) => samePath(f, path));
        if (chat && own) useArtifactStore.getState().show(chat, own);
        else void openBeside(chat, path, instead);
    };
}

/** A path as a chip: a file's name opens it beside the chat and its icon shows it in its folder; a folder has only the latter. */
function FilePathLink({ path, label }: { path: string; label?: string }) {
    const t = useT();
    const { reveal, error } = useReveal(path, t);
    const open = useOpenBeside(path, reveal);
    const where = t('msg.openInExplorer', { path: visibleName(path) });
    const name = breakableAtFolders(visibleName(label ?? path));
    if (!/\.[^.\\/\s]+$/.test(path)) {
        return (
            <PathLink path={path} className="file-path-chip file-path-link" dir="ltr" title={where} t={t}>
                <FolderOpen size={12} className="file-path-icon" />
                {name}
            </PathLink>
        );
    }
    return (
        <>
            <span className="file-path-chip" dir="ltr">
                <button type="button" className="file-path-reveal" onClick={reveal} aria-label={where} title={where}>
                    <FolderOpen size={12} className="file-path-icon" />
                </button>
                <ActionText className="file-path-link" title={visibleName(path)} onAction={open}>{name}</ActionText>
            </span>
            {error}
        </>
    );
}

/** A written file's name in running text: a plain link, so a list of files stays easy to read. */
function FileNameLink({ path, children }: { path: string; children: React.ReactNode }) {
    const t = useT();
    const { reveal, error } = useReveal(path, t);
    const open = useOpenBeside(path, reveal);
    return <><ActionText className="md-link file-name-link" title={visibleName(path)} onAction={open}>{children}</ActionText>{error}</>;
}

/** Text with the names of written files linked. */
function WrittenNames({ text }: { text: string }) {
    const files = useContext(WrittenFilesContext);
    const found = useMemo(() => findWrittenFiles(files, text), [files, text]);
    if (found.length === 0) return text;
    let at = 0;
    return (
        <>
            {found.map(({ start, end, path }) => {
                const before = text.slice(at, start);
                at = end;
                return <React.Fragment key={start}>{before}<FileNameLink path={path}><bdi dir="ltr">{text.slice(start, end)}</bdi></FileNameLink></React.Fragment>;
            })}
            {text.slice(at)}
        </>
    );
}

/** Split text into segments, replacing file paths with clickable links. */
function linkifyFilePaths(text: string): React.ReactNode {
    const parts: React.ReactNode[] = [];
    let lastIndex = 0;

    for (const { start, path } of findFilePaths(text)) {
        if (start > lastIndex) {
            parts.push(<WrittenNames key={`n${lastIndex}`} text={text.slice(lastIndex, start)} />);
        }
        parts.push(<FilePathLink key={start} path={path} />);
        lastIndex = start + path.length;
    }

    if (parts.length === 0) return <WrittenNames text={text} />;

    // Add remaining text
    if (lastIndex < text.length) {
        parts.push(<WrittenNames key={`n${lastIndex}`} text={text.slice(lastIndex)} />);
    }
    return <>{parts}</>;
}

/** The library's documents, as citations in an answer can name them. */
const CitationContext = createContext<CitationIndex>(buildCitationIndex([]));
/** The chat the answer belongs to, which a citation names to open its document. */
const CitationChatContext = createContext<string | null>(null);

/** A plain click opens a cited document beside the chat, at its page; with a modifier the link stays a link. */
function openCited(e: React.MouseEvent<HTMLAnchorElement>, chat: string | null, doc: CitedDoc, page?: number): void {
    if (!chat || !doc.path || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    const { href } = e.currentTarget;
    void openBeside(chat, doc.path, () => window.open(href, '_blank', 'noopener,noreferrer'), page);
}

/** A cited library document; opens at `page` (the first page cited after it, when there is one). */
function CitationLink({ doc, page, t }: { doc: CitedDoc; page?: number; t: Translate }) {
    const sessionId = useContext(CitationChatContext);
    return (
        <a
            className="citation-link"
            onClick={(e) => openCited(e, sessionId, doc, page)}
            href={api.documentFileUrl(doc.id, sessionId, page)}
            target="_blank"
            rel="noopener noreferrer"
            dir="ltr"
            title={page ? t('citation.openPage', { page }) : t('citation.open', { name: visibleName(doc.label) })}
            data-doc-id={doc.id}
            data-page={page}
        >
            <FileText size={12} className="citation-icon" aria-hidden="true" />
            {visibleName(doc.label)}
        </a>
    );
}

function PageLink({ doc, page, label, t }: { doc: CitedDoc; page: number; label: string; t: Translate }) {
    const sessionId = useContext(CitationChatContext);
    return (
        <a
            className="citation-page"
            onClick={(e) => openCited(e, sessionId, doc, page)}
            href={api.documentFileUrl(doc.id, sessionId, page)}
            target="_blank"
            rel="noopener noreferrer"
            title={t('citation.openPage', { page })}
            data-doc-id={doc.id}
            data-page={page}
        >
            {label}
        </a>
    );
}

/** Page numbers cited at the start of `text`, before it names another document. */
function leadingPages(index: CitationIndex, text: string): FoundPage[] {
    const next = findCitations(index, text)[0];
    return findPages(next ? text.slice(0, next.start) : text);
}

/**
 * A text run with its cited documents and pages linked, and any other Windows
 * path linked as before. `carried` is a document named just before this run
 * (in inline code), whose pages may open the run.
 */
function citeText(text: string, index: CitationIndex, t: Translate, carried: CitedDoc | null): React.ReactNode {
    // A filename that ends a longer path stays inside that path's chip.
    const paths = findFilePaths(text);
    const citations = findCitations(index, text).filter(
        (c) => !paths.some((p) => p.start < c.start && c.start < p.start + p.path.length),
    );
    const parts: Array<{ start: number; end: number; node: React.ReactNode }> = [];
    const addPages = (doc: CitedDoc, pages: FoundPage[], offset: number) => {
        for (const pg of pages) {
            const start = offset + pg.start;
            const end = offset + pg.end;
            parts.push({ start, end, node: <PageLink key={`p${start}`} doc={doc} page={pg.page} label={text.slice(start, end)} t={t} /> });
        }
    };
    if (carried) addPages(carried, findPages(text.slice(0, citations[0]?.start ?? text.length)), 0);
    citations.forEach((c, i) => {
        const tail = text.slice(c.end, citations[i + 1]?.start ?? text.length);
        const pages = findPages(tail);
        parts.push({ start: c.start, end: c.end, node: <CitationLink key={`c${c.start}`} doc={c.doc} page={pages[0]?.page} t={t} /> });
        addPages(c.doc, pages, c.end);
    });
    if (parts.length === 0) return linkifyFilePaths(text);
    parts.sort((a, b) => a.start - b.start);
    const out: React.ReactNode[] = [];
    let at = 0;
    for (const part of parts) {
        if (part.start > at) out.push(<React.Fragment key={`t${at}`}>{linkifyFilePaths(text.slice(at, part.start))}</React.Fragment>);
        out.push(part.node);
        at = part.end;
    }
    if (at < text.length) out.push(<React.Fragment key={`t${at}`}>{linkifyFilePaths(text.slice(at))}</React.Fragment>);
    return <>{out}</>;
}

/** The library document an inline-code span names (a filename or a path to one), or null. */
function inlineCodeDoc(index: CitationIndex, children: React.ReactNode): CitedDoc | null {
    return typeof children === 'string' ? docForToken(index, children) : null;
}

/**
 * Process a block's children: cite library documents and their pages, and link
 * other file paths. Needed because react-markdown v9 has no `text` override.
 * A filename in inline code hands its document to the text after it, where
 * "، الصفحتان 6–7" names the pages.
 */
function Linkified({ children }: { children?: React.ReactNode }) {
    const index = useContext(CitationContext);
    const t = useT();
    const items = React.Children.toArray(children);
    let carried: CitedDoc | null = null;
    const out = items.map((child, i) => {
        if (typeof child === 'string') {
            const node = citeText(child, index, t, carried);
            carried = null;
            return <React.Fragment key={`s${i}`}>{node}</React.Fragment>;
        }
        carried = null;
        if (React.isValidElement(child) && child.type === InlineCode) {
            const doc = inlineCodeDoc(index, (child.props as { children?: React.ReactNode }).children);
            if (doc) {
                const next = items[i + 1];
                const pages = typeof next === 'string' ? leadingPages(index, next) : [];
                carried = doc;
                return <CitationLink key={`k${i}`} doc={doc} page={pages[0]?.page} t={t} />;
            }
        }
        return child;
    });
    return <>{out}</>;
}

/**
 * A formula, drawn as MathML. A formula that does not parse shows its source
 * in the error colour, with the reason on hover, rather than vanishing.
 */
function MathFormula({ tex, display }: { tex: string; display: boolean }) {
    const html = useMemo(
        () => {
            try {
                return temml.renderToString(tex, { displayMode: display, throwOnError: false, errorColor: 'var(--danger)' });
            } catch {
                return null; // Some malformed TeX throws whatever throwOnError says: show it as written.
            }
        },
        [tex, display],
    );
    const ref = useRef<HTMLElement | null>(null);
    const [wide, setWide] = useState(false);
    const wideRef = useRef(wide);
    wideRef.current = wide;
    // A formula can't wrap: one wider than its line gets a line of its own that scrolls.
    useLayoutEffect(() => {
        const el = ref.current;
        if (display || !el) return;
        const measure = () => {
            const math = el.firstElementChild;
            // An inline ancestor (bold, a link) has no width of its own.
            let block = el.parentElement;
            while (block && block.clientWidth === 0) block = block.parentElement;
            if (math && block) {
                const next = math.getBoundingClientRect().width > block.clientWidth;
                // Before the frame paints, so a wide formula never shows spilling for a frame.
                if (next !== wideRef.current) flushSync(() => setWide(next));
            }
        };
        const column = el.closest('.md-content');
        if (!column || typeof ResizeObserver === 'undefined') {
            measure();
            return;
        }
        // Its first callback runs after the browser's own layout, where measuring
        // here would force a layout of the whole chat once per formula.
        const observer = new ResizeObserver(measure);
        observer.observe(column);
        return () => observer.disconnect();
    }, [html, display]);
    const Tag = display ? 'div' : 'span';
    const className = display ? 'md-math md-math-display' : wide ? 'md-math md-math-wide' : 'md-math';
    if (html === null) return <code className="inline-code" dir="ltr">{tex}</code>;
    return <Tag ref={ref as React.Ref<never>} className={className} dir="ltr" dangerouslySetInnerHTML={{ __html: html }} />;
}

// `node` is the markdown AST; spread onto <code> it renders as node="[object Object]".
function InlineCode({ className, children, node: _node, ...props }: React.ComponentProps<'code'> & { node?: unknown }) {
    const index = useContext(CitationContext);
    const writtenFiles = useContext(WrittenFilesContext);
    const t = useT();
    if (className?.includes('math-inline')) return <MathFormula tex={String(children)} display={false} />;
    // A filename here outside a block Linkified handles (e.g. inside **bold**).
    const doc = inlineCodeDoc(index, children);
    if (doc) return <CitationLink doc={doc} t={t} />;
    const path = inlineCodePath(children);
    if (path) return <FilePathLink path={path} />;
    const written = writtenFileFor(writtenFiles, children);
    if (written) return <FilePathLink path={written} label={String(children).trim()} />;
    return (
        <code className="inline-code" dir="ltr" {...props}>
            {children}
        </code>
    );
}

/** A remote image from the reply, as a link: it loads only in the user's browser, on a click. */
function RemoteImageLink({ href, children }: { href?: string; children?: React.ReactNode }) {
    const t = useT();
    return (
        <a href={href} target="_blank" rel="noopener noreferrer" className={`md-link ${REMOTE_IMAGE_CLASS}`} title={t('md.remoteImage')}>
            <ImageIcon size={14} aria-hidden="true" />
            {children}
        </a>
    );
}

/** A link whose address is a path. It never navigates; it opens the file when this answer wrote it. */
function FileLink({ target, children }: { target: string; children?: React.ReactNode }) {
    const files = useContext(WrittenFilesContext);
    const path = writtenFileFor(files, target) ?? writtenFileFor(files, children);
    // A name in code would be a chip with its own click inside this one.
    const only = React.Children.count(children) === 1 ? React.Children.toArray(children)[0] : null;
    const text = React.isValidElement(only) && only.type === InlineCode ? (only.props as { children?: React.ReactNode }).children : children;
    return path ? <FileNameLink path={path}>{text}</FileNameLink> : <a className="md-link">{children}</a>;
}

/** The Markdown file being shown, which its own links and pictures are relative to. */
export interface MarkdownFile {
    chat: string;
    path: string;
    /** Changes when the file does, so its pictures are read again. */
    version?: string;
}
const MarkdownFileContext = createContext<MarkdownFile | null>(null);
/** Draws the rest of a long file, for a link to a heading further down. */
const DrawAllContext = createContext<() => void>(() => undefined);

/** A link in a file: to a heading in it, to a file near it, or out to the web. */
function LinkInFile({ href, children, node, ...props }: React.ComponentProps<'a'> & { node?: { properties?: Record<string, unknown> } }) {
    const file = useContext(MarkdownFileContext);
    const drawAll = useContext(DrawAllContext);
    const target = node?.properties?.dataTarget;
    if (href?.startsWith('#')) {
        return <a className="md-link" href={href} data-anchor={anchorOf(node)} onClick={(e) => { e.preventDefault(); if (goToAnchor(e.currentTarget, href)) return; flushSync(drawAll); goToAnchor(e.currentTarget, href); }}>{children}</a>;
    }
    if (isUploadUrl(href)) return <span className="md-link-dead">{children}</span>;
    if (!href && typeof target !== 'string') return <span data-anchor={anchorOf(node)}>{children}</span>;
    if (href || typeof target !== 'string') return <WebLink href={href} {...props}>{children}</WebLink>;
    const path = file && resolveLocalPath(file.path, target);
    if (!path) return <span className="md-link-dead">{children}</span>;
    return <ActionText className="md-link file-name-link" title={visibleName(path)} onAction={() => useArtifactStore.getState().show(file.chat, path)}>{children}</ActionText>;
}

/** A picture kept beside the file, read through the same check as a preview. */
function PictureInFile({ alt, width, node }: React.ComponentProps<'img'> & { node?: { properties?: Record<string, unknown> } }) {
    const t = useT();
    const file = useContext(MarkdownFileContext);
    const [stamp] = useState(() => Date.now());
    const target = node?.properties?.dataTarget;
    const path = file && typeof target === 'string' ? resolveLocalPath(file.path, target) : null;
    const from = file && path && onSameDrive(file.path, path) ? documentImageUrl(file.chat, path, `${file.version ?? ''}${stamp}`) : '';
    const [failed, setFailed] = useState('');
    if (!from || failed === from) {
        return <span className="md-image-missing" title={path ? visibleName(path) : undefined}><ImageIcon size={14} aria-hidden="true" />{alt || t('md.missingImage')}</span>;
    }
    return <img className="md-image" loading="lazy" decoding="async" src={from} alt={alt ?? ''} width={width} onError={() => setFailed(from)} />;
}

/** `safeUrlTransform`, keeping what a blanked link or picture named so it can be looked up. */
const urlTransform: NonNullable<MarkdownOptions['urlTransform']> = (url, key, node) => {
    const safe = safeUrlTransform(url, key);
    if (!safe && url) node.properties.dataTarget = url;
    if (!safe && url && key === 'href') {
        try {
            node.properties.dataFile = decodeURIComponent(url).replace(/^file:\/+(?=[A-Za-z]:)/i, '');
        } catch {
            node.properties.dataFile = url; // a stray "%" in a name, not an escape
        }
    }
    return safe;
};

/** A link that opens in a new tab. */
function WebLink({ href, className, children }: { href?: string; className?: string; children?: React.ReactNode }) {
    if (isUploadUrl(href)) return <AttachmentLink href={href}>{children}</AttachmentLink>;
    if (className?.split(' ').includes(REMOTE_IMAGE_CLASS)) return <RemoteImageLink href={href}>{children}</RemoteImageLink>;
    return <a href={href} target="_blank" rel="noopener noreferrer" className="md-link">{children}</a>;
}

/** The name links use for a heading; only a file's headings have one. */
function anchorOf(node?: { properties?: Record<string, unknown> }): string | undefined {
    const name = node?.properties?.dataAnchor;
    return typeof name === 'string' ? name : undefined;
}

// Module-level so each element type is stable: an inline object remounts every
// CodeBlock on each render, which would reset its expand state mid-stream.
const MARKDOWN_COMPONENTS: Components = {
    // Code block vs inline code detection.
    // react-markdown calls `code` for both inline `code` and
    // fenced ```code``` blocks. Fenced blocks are wrapped in
    // <pre><code>, inline in just <code>. We use our `pre`
    // override to render fenced blocks as CodeBlock, so the
    // `code` component only handles inline code.
    // If we get here, it's inline code (fenced blocks are handled by the `pre` override below).
    code: InlineCode,
    // Fenced code blocks: react-markdown wraps them in <pre><code>.
    // Extract the language and code text, render as CodeBlock.
    pre({ children }) {
        // children is <code className="language-xxx">...</code>
        const codeChild = React.Children.toArray(children)[0];
        if (React.isValidElement(codeChild) && (codeChild.type === 'code' || (codeChild.props as any)?.className !== undefined || typeof (codeChild.props as any)?.children === 'string')) {
            const codeProps = codeChild.props as any;
            const className = codeProps?.className || '';
            const match = /language-([\w-]+)/.exec(className);
            const codeString = String(codeProps?.children || '').replace(/\n$/, '');
            if (className.includes('math-display')) return <MathFormula tex={codeString} display />;
            const lang = match?.[1] || '';
            return (
                <CodeBlock
                    lang={lang}
                    code={codeString}
                />
            );
        }
        // Fallback: render as-is
        return <pre dir="ltr">{children}</pre>;
    },
    // Custom table styling
    table({ children }) {
        return (
            <div className="md-table-wrap">
                <table className="md-table" dir="auto">{children}</table>
            </div>
        );
    },
    strong({ children }) {
        return <strong><Linkified>{children}</Linkified></strong>;
    },
    a({ href, children, className, node }) {
        const file = node?.properties?.dataFile;
        if (!href && typeof file === 'string') return <FileLink target={file}>{children}</FileLink>;
        return <WebLink href={href} className={className}>{children}</WebLink>;
    },
    // Only the app's own uploads reach here with a source; see safeUrlTransform.
    img({ src, alt }) {
        if (!src) return alt ? <span>{alt}</span> : null;
        return <img className="md-image" src={src} alt={alt ?? ''} />;
    },
    // Paragraphs — linkify file paths in text children
    p({ children, node }) {
        return <p className="md-p" dir="auto" data-anchor={anchorOf(node)}><Linkified>{children}</Linkified></p>;
    },
    // Headers
    h1({ children, node }) {
        return <h2 className="md-h2" dir="auto" data-anchor={anchorOf(node)}><Linkified>{children}</Linkified></h2>;
    },
    h2({ children, node }) {
        return <h3 className="md-h3" dir="auto" data-anchor={anchorOf(node)}><Linkified>{children}</Linkified></h3>;
    },
    h3({ children, node }) {
        return <h4 className="md-h4" dir="auto" data-anchor={anchorOf(node)}><Linkified>{children}</Linkified></h4>;
    },
    h4({ children, node }) {
        return <h5 className="md-h5" dir="auto" data-anchor={anchorOf(node)}><Linkified>{children}</Linkified></h5>;
    },
    h5({ children, node }) {
        return <h6 className="md-h5" dir="auto" data-anchor={anchorOf(node)}><Linkified>{children}</Linkified></h6>;
    },
    h6({ children, node }) {
        return <h6 className="md-h5" dir="auto" data-anchor={anchorOf(node)}><Linkified>{children}</Linkified></h6>;
    },
    // Lists
    ul({ children }) {
        return <ul className="md-ul" dir="auto">{children}</ul>;
    },
    ol({ children, start }) {
        return <ol className="md-ol" start={start} dir="auto">{children}</ol>;
    },
    li({ children, className, node }) {
        return <li className={className ? `md-li ${className}` : 'md-li'} dir="auto" data-anchor={anchorOf(node)}><Linkified>{children}</Linkified></li>;
    },
    // Blockquote
    blockquote({ children }) {
        return <blockquote className="md-blockquote" dir="auto"><Linkified>{children}</Linkified></blockquote>;
    },
    // Horizontal rule
    hr() {
        return <hr className="md-hr" />;
    },
    // Table cells set no dir: the table's dir="auto" skips any cell that has its own.
    // The markdown's own alignment arrives as `style`, a numbers column as `className`.
    td({ children, className, style, node }) {
        return <td className={className} style={style} data-short={node?.properties?.dataShort as string | undefined}><Linkified>{children}</Linkified></td>;
    },
    th({ children, className, style }) {
        return <th className={className} style={style}><Linkified>{children}</Linkified></th>;
    },
};

/** The chat's own rendering, plus what only a file has: its links, its pictures and named headings. */
const FILE_MARKDOWN_COMPONENTS = {
    ...MARKDOWN_COMPONENTS,
    a: LinkInFile,
    img: PictureInFile,
} as Components;

type PluggableList = NonNullable<MarkdownOptions['remarkPlugins']>;

/** A user message's markdown, with the skill command that ran marked (remarkSkillCommand). */
const USER_MARKDOWN_COMPONENTS = {
    ...MARKDOWN_COMPONENTS,
    'gaia-skill': ({ name, description, children }: { name: string; description: string; children?: React.ReactNode }) => (
        <SkillMention name={name} description={description}>{children}</SkillMention>
    ),
} as Components;

const NO_WRITTEN_FILES: readonly string[] = [];

const REHYPE_PLUGINS: PluggableList = [rehypeRemoteImageLinks];
// Raw HTML first, so its headings are named and its remote pictures become links too.
const FILE_REHYPE_PLUGINS: PluggableList = [rehypeInertHtml, rehypeHeadingAnchors, rehypeRemoteImageLinks];

// Single dollars are money ("$5 and $10"); normalizeMathDelimiters turns real maths into `$$`.
const REMARK_MATH: [typeof remarkMath, { singleDollarTextMath: boolean }] = [remarkMath, { singleDollarTextMath: false }];

const DISALLOWED = [...SAFE_DISALLOWED_ELEMENTS];

/** Parsed messages by text, so reopening a chat doesn't parse every message again. */
const parsedMarkdown = new Map<string, React.ReactElement>();
const PARSED_MARKDOWN_LIMIT = 600;

/** Markdown is a pure function of its options, so a parse can be reused for the same text and settings. */
function parseMarkdown(options: MarkdownOptions, cacheKey: string | null): React.ReactElement {
    const hit = cacheKey === null ? undefined : parsedMarkdown.get(cacheKey);
    if (hit) {
        parsedMarkdown.delete(cacheKey!);
        parsedMarkdown.set(cacheKey!, hit);
        return hit;
    }
    const tree = drawMarkdown(options);
    if (cacheKey !== null) {
        parsedMarkdown.set(cacheKey, tree);
        if (parsedMarkdown.size > PARSED_MARKDOWN_LIMIT) parsedMarkdown.delete(parsedMarkdown.keys().next().value!);
    }
    return tree;
}

/** One piece of a file, or its text as written when that can't be parsed in good time. */
function parseFilePiece(options: MarkdownOptions, cacheKey: string | null): React.ReactElement {
    const asWritten = <pre className="md-as-written" dir="auto">{options.children}</pre>;
    if (isTangled(options.children ?? '')) return asWritten;
    try {
        return parseMarkdown(options, cacheKey);
    } catch (error) {
        if (error instanceof RangeError) return asWritten; // nested deeper than the parser's stack
        throw error;
    }
}

/** Calls *onNear* when the end of what is drawn comes within a screen or two of view. */
function DrawMore({ onNear }: { onNear: () => void }) {
    const ref = useRef<HTMLSpanElement>(null);
    useEffect(() => {
        const observer = new IntersectionObserver((seen) => { if (seen.some((s) => s.isIntersecting)) onNear(); }, {
            root: ref.current!.closest('.dp-scroll'),
            rootMargin: '1500px 0px',
        });
        observer.observe(ref.current!);
        return () => observer.disconnect();
    });
    return <span ref={ref} className="md-more" aria-hidden="true" />;
}

export function RenderedContent({ content, sessionId = null, showCursor, isStreaming = false, writtenFiles = NO_WRITTEN_FILES, skills = null, file = null, keepIndent = false }: {
    content: string;
    /** The chat the content belongs to, so a file link it holds opens with that chat's grants. */
    sessionId?: string | null;
    showCursor?: boolean;
    isStreaming?: boolean;
    writtenFiles?: readonly string[];
    /** For what the user typed: marks the skill command that ran. */
    skills?: ReadonlyMap<string, SkillInfo> | null;
    /** The Markdown file the content is, whose hard-wrapped lines are one paragraph. */
    file?: MarkdownFile | null;
    /** The user's own text: lines keep the spaces they were typed with. */
    keepIndent?: boolean;
}) {
    const documents = useChatStore((s) => s.documents);
    const citations = useMemo(() => buildCitationIndex(documents), [documents]);
    const t = useT();
    const isFile = file !== null;
    const { fields, body } = useMemo(() => (isFile ? splitFrontMatter(content, isStreaming) : { fields: '', body: content }), [isFile, content, isStreaming]);
    const markdown = useMemo(() => normalizeMathDelimiters(body), [body]);
    const remarkPlugins = useMemo(() => {
        const base = [remarkGfm, REMARK_MATH, remarkNumericColumns, remarkDunderNames, remarkWindowsPaths, ...(keepIndent ? [remarkKeepIndent] : []), isFile ? remarkDocumentBreaks : remarkSoftBreaks] as PluggableList;
        return skills ? [...base, [remarkSkillCommand, { skills }]] as PluggableList : base;
    }, [skills, isFile, keepIndent]);
    // A streaming reply changes every frame and a skill map is per-chat, so neither is kept.
    // Upload links carry the API base, which moves when the desktop app restarts the backend on a new port.
    const cached = isStreaming || skills ? null : `${getApiBase()}\n${isFile ? 'f' : '-'}${keepIndent ? 'k' : '-'}`;
    // A whole long file at once would hold the window for seconds.
    const pieces = useMemo(() => (isFile && !isStreaming && typeof IntersectionObserver !== 'undefined' ? splitLongMarkdown(markdown) : [markdown]), [isFile, isStreaming, markdown]);
    const [drawn, setDrawn] = useState(1);
    const trees = useMemo(() => pieces.slice(0, drawn).map((piece) => (isFile ? parseFilePiece : parseMarkdown)({
        remarkPlugins,
        disallowedElements: DISALLOWED,
        rehypePlugins: isFile ? FILE_REHYPE_PLUGINS : REHYPE_PLUGINS,
        urlTransform,
        components: isFile ? FILE_MARKDOWN_COMPONENTS : skills ? USER_MARKDOWN_COMPONENTS : MARKDOWN_COMPONENTS,
        children: piece,
    }, cached === null ? null : cached + piece)), [remarkPlugins, isFile, skills, pieces, drawn, cached]);
    const drawAll = useCallback(() => setDrawn(Infinity), []);
    if (!content && !showCursor) return null;
    if (!content && showCursor) return <span className="cursor" />;

    return (
        <StreamingContext.Provider value={isStreaming}>
        <CitationContext.Provider value={citations}>
        <CitationChatContext.Provider value={sessionId}>
        <WrittenFilesContext.Provider value={writtenFiles}>
        <MarkdownFileContext.Provider value={file}>
        <DrawAllContext.Provider value={drawAll}>
        <div className="md-content">
            {fields && (
                <details className="md-fields">
                    <summary>{t('md.fields')}</summary>
                    <pre dir="auto">{fields}</pre>
                </details>
            )}
            {trees[0]}
            {showCursor && <span className="cursor" />}
        </div>
        {/* A block each: the browser rechecks every sibling when one is added. */}
        {trees.slice(1).map((tree, i) => <div key={i} className="md-content">{tree}</div>)}
        {drawn < pieces.length && <DrawMore onNear={() => setDrawn((n) => n + 1)} />}
        </DrawAllContext.Provider>
        </MarkdownFileContext.Provider>
        </WrittenFilesContext.Provider>
        </CitationChatContext.Provider>
        </CitationContext.Provider>
        </StreamingContext.Provider>
    );
}
