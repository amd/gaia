// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import React, { createContext, useCallback, useContext, useId, useLayoutEffect, useRef, useState, useEffect, useMemo } from 'react';
import type { Components, Options as MarkdownOptions } from 'react-markdown';
import { Copy, Check, AlertCircle, AlertTriangle, Bug, Trash2, RefreshCw, RotateCw, Play, Pencil, FolderOpen, Square, FileText, ScrollText, Settings, SquareTerminal, Brain, Image as ImageIcon } from 'lucide-react';
import { useTerminalStore } from '../stores/terminalStore';
import { offerCommand } from '../terminal/terminalActions';
import { runnableCommand } from '../utils/shellCommand';
import { drawMarkdown } from './render/drawMarkdown';
import { flushSync } from 'react-dom';
import { REMOTE_IMAGE_CLASS, SAFE_DISALLOWED_ELEMENTS, isUploadUrl, joinAttachmentLinks, rehypeRemoteImageLinks, rehypeWritingCursor, safeUrlTransform, splitAttachmentLinks } from '../utils/markdown';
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
import { CONNECT_ACCOUNT_RENDER, hasConnectCard } from '../utils/connectAccountCard.core';
import { RenderCard } from './render/RenderCard';
import * as api from '../services/api';
import { log } from '../utils/logger';
import { plainAnswerText } from '../utils/plainText';
import { calendarDaysAgo } from '../utils/format';
import { AnswerStats } from './AnswerStats';
import { PathLink } from './PathLink';
import { dropErrorsEchoedInAnswer, isErrorContent, isModelFailure, namesAgentLog } from '../utils/answerErrors.core';
import { SERVER_CANCELLED_TEXT, splitCutOff, turnEnding } from '../utils/turnEnding.core';
export { SERVER_CANCELLED_TEXT };

export { dropErrorsEchoedInAnswer, isErrorContent, isModelFailure, namesAgentLog, splitCutOff, turnEnding };
import { displayModelName, syncModelAfterSettingChange, useInferencePlace, useModelNames, useModelStore } from '../stores/modelStore';
import { MODEL_WAIT_HINT_S, isModelWaitLabel } from '../utils/modelWait';
import { localizeLiveStatus } from '../utils/liveStatus';
import { eyesPhase, finalGlyph, replyMood, type EyesGlyph } from '../utils/gaiaEyes';
import { LiveEyes, MoodEyes } from './StepGlyph';
import type { Message, AgentStep, RenderCardData, SkillInfo } from '../types';
import { TurnChanges } from './TurnChanges';
import { DocumentCards } from './artifact-pane/DocumentCards';
import { ReadAloudButton, ReadAloudError, ReadAloudNote } from './ReadAloudButton';
import { TroubleshootingReport, namesFailureRecord, type ReportClasses } from './TroubleshootingReport';
import { CODE_COLLAPSE_LINES, CODE_PREVIEW_LINES, ExpandToggle, countLines, isLongUserMessage, lineCount, messageExcerpt, sizeLabel } from './LongContent';
import { SentElementChips } from './browser-pane/ElementChip';
import { dateLocale, useT, type Translate } from '../i18n/useT';
import type { MessageKey, MessageRef } from '../i18n/registry';
import { useChatStore } from '../stores/chatStore';
import { useLogsStore } from '../stores/logsStore';
import { useFeedbackStore } from '../stores/feedbackStore';
import { canSendFeedback } from '../services/feedbackApi';
import { CLAIMS_ESCAPE } from '../hooks/useEscapeToClose';
import { useCopyFeedback } from '../hooks/useCopyFeedback';
import { AutomationNote } from './AutomationNote';
import { dropAnswerDrafts } from '../utils/answerDrafts';
import { DISK_FULL, diskFullRef } from '../utils/diskFull.core';
import { describeFailedTurn, failedTurnDetails, providerFailureText, serverMessageText, VOICE_UNAVAILABLE } from '../utils/failedTurn';
import { localizeServerDownReply } from '../utils/serverDownReply';
import { localizeReplyCut, splitReplyCut } from '../utils/replyCut.core';
import { splitUploadedImages } from '../utils/messageImages';
import { ImageThumbs } from './ImageThumbs';
import {
    buildCitationIndex, docForToken, findCitations, findPages,
    type CitationIndex, type CitedDoc, type FoundPage,
} from '../utils/citations';
import { WIN_PATH_ONLY_RE, findFilePaths } from '../utils/windowsPaths';
import { isolateFilenames } from './render/filenameDirection';
import { cleanToolCallContent } from '../utils/toolCallContent';
export { cleanToolCallContent, escapeBareNumberLines } from '../utils/toolCallContent';
import { leadLine, untagged } from '../voice/spoken';
import { dominantDirection } from '../voice/direction';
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
    /** Only the last failed reply in an idle, writable chat can change the saved override. */
    canClearCustomModel?: boolean;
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

export function MessageBubble({ message, isStreaming, agentSteps, agentStepsActive, cards, onDelete, onResend, extraActions, onTryAgain, onContinue, onRegenerate, onEditStart, editing = false, editDraft = null, onEditDraft, onEdit, onEditCancel, laterCount = 0, latest = false, canClearCustomModel = false, latencyMs, fixShownBelow = false, liveStatus, toolStatus, awaitingUser, turnStartedAt }: MessageBubbleProps) {
    const t = useT();
    useModelNames();
    // The agent declined a voice turn (`failure` from the backend): nothing broke, so it is a notice.
    const declined = message.role === 'assistant' && message.failed === true && message.failure === VOICE_UNAVAILABLE;
    const echo = useMemo(() => {
        if (message.role !== 'assistant' || !agentSteps) return { steps: agentSteps, echoed: false, endedBy: null };
        const steps = dropAnswerDrafts(agentSteps, message.content);
        const shown = declined ? steps.filter((s) => s.type !== 'error') : steps;
        return isStreaming ? { steps: shown, echoed: false, endedBy: null } : dropErrorsEchoedInAnswer(shown, message.content);
    }, [agentSteps, message.content, message.role, isStreaming, declined]);
    const declinedReason = declined && !message.content.trim()
        ? agentSteps?.find((s) => s.type === 'error' && s.detail?.trim())?.detail ?? null
        : null;
    const isError = message.role === 'assistant' && !declined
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
        () => (isError && !isStreaming ? describeFailedTurn(replyCut?.note ?? message.content, message.failure) : null),
        [isError, isStreaming, message.content, message.failure, replyCut],
    );
    const refusal = failedTurn && providerFailureText(t, message);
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
            ? (echo.steps ?? []).filter((s) => s.type === 'commentary').map((s) => untagged(s.detail?.trim() ?? '')).filter(Boolean).join('\n\n')
            : ''),
        [stopState, hasAnswerText, isStreaming, echo.steps],
    );
    const summaryFiles = message.turnSummary?.files;
    const writtenFiles = useMemo(() => summaryFiles?.map((f) => f.path) ?? [], [summaryFiles]);
    // A voice turn's answer opens with its spoken summary: shown as a lead line, never as tags.
    const { lead, body } = useMemo(
        () => (message.role === 'assistant' ? leadLine(cleanedContent) : { lead: '', body: cleanedContent }),
        [cleanedContent, message.role],
    );
    const readText = lead ? `${lead}\n\n${body}`.trim() : cleanedContent;
    const readAloudId = `${message.session_id}:${message.id}`;
    const [copyState, copy] = useCopyFeedback();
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

    const handleCopy = useCallback(() => {
        copy(message.role === 'assistant' ? plainAnswerText(hasAnswerText ? readText : stoppedNotes) : message.content);
    }, [copy, readText, hasAnswerText, stoppedNotes, message.content, message.role]);

    const handleDelete = useCallback(() => onDelete?.(message.id), [message.id, onDelete]);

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
                                    className="msg-action-btn msg-delete"
                                    onClick={handleDelete}
                                    title={t('msg.delete')}
                                    aria-label={t('msg.delete')}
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
                                <ReadAloudButton messageId={readAloudId} content={readText} />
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
                                    className="msg-action-btn msg-delete"
                                    onClick={handleDelete}
                                    title={t('msg.delete')}
                                    aria-label={t('msg.delete')}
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
                        the prop is the live-streaming path. Above the markdown
                        content, except the Connect card: the answer points down to it. */}
                    {(message.cards ?? cards)?.map((card, i) => card.render !== CONNECT_ACCOUNT_RENDER && (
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
                    ) : refusal ? (
                        <p className="msg-failed-lead" style={{ whiteSpace: 'pre-wrap' }}>{refusal}</p>
                    ) : failedTurn?.raw ? (
                        <>
                            <p className="msg-failed-lead">{t(`failedTurn.${failedTurn.kind}.body`)}</p>
                            <details className="msg-failed-details">
                                <summary>{t('failedTurn.details')}</summary>
                                <RenderedContent content={failedTurnDetails(cleanedContent)} />
                            </details>
                        </>
                    ) : !(stopState && cleanedContent.trim() === SERVER_CANCELLED_TEXT) && (
                        <>
                            {lead && <p className="msg-spoken-lead" dir={dominantDirection(lead)}>{lead}</p>}
                            <RenderedContent content={serverDownContent !== cleanedContent ? serverDownContent : failedTurn ? serverMessageText(t, body) : body} sessionId={message.session_id} showCursor={isStreaming && !!(lead || body) && !agentStepsActive} isStreaming={isStreaming} writtenFiles={writtenFiles} skills={userSkills} keepIndent={message.role === 'user'} />
                        </>
                    )}
                    {declinedReason && <p className="msg-voice-refusal">{serverMessageText(t, declinedReason)}</p>}
                    {!isStreaming && (message.cards ?? cards)?.map((card, i) => card.render === CONNECT_ACCOUNT_RENDER && (
                        <RenderCard key={i} render={card.render} data={card.data} />
                    ))}
                    {message.role === 'assistant' && <DocumentCards files={writtenFiles} live={!!isStreaming} message={message.id} latest={latest} />}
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
                    {(refusal || failedTurn?.kind === 'modelUnavailable') && (
                        <button type="button" className="msg-try-again" onClick={() => window.dispatchEvent(new CustomEvent('gaia:open-model-menu'))}>
                            <RefreshCw size={12} aria-hidden="true" />
                            {t(refusal ? 'setup.test.chooseAnother' : 'newChat.setupFailed.choose')}
                        </button>
                    )}
                    {canClearCustomModel && failedTurn?.kind === 'modelUnavailable' && message.stats?.model && (
                        <ClearCustomModel key={message.stats.model} model={message.stats.model} />
                    )}
                    {failedTurn?.sections.filter((section) =>
                        (!refusal || section !== 'model') && (section !== 'browser' || browserPaneApi()),
                    ).map((section) => (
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
                    ) : !refusal && (isError || (!declined && message.role === 'assistant' && isModelFailure(message.content))) && message.failure !== DISK_FULL && !diskFullRef(message.content) && !isStreaming && failedTurn?.kind !== 'memoryDamaged' && (message.turnSummary?.model?.remote ?? place?.remote) === false && (
                        /* A local model failed: what Lemonade and its backend wrote says why. Older turns fall back to the picked model. */
                        <button type="button" className="msg-try-again" onClick={() => showServerLog('model_server')}>
                            <ScrollText size={12} aria-hidden="true" />
                            {t('logs.serverLog')}
                        </button>
                    )}
                    {/* Not for a full disk or a damaged memory file: the answer already says how to fix those. */}
                    {message.role === 'assistant' && !isStreaming && !message.stalled && canSendFeedback()
                        && message.failure !== DISK_FULL && !diskFullRef(message.content) && failedTurn?.kind !== 'memoryDamaged'
                        && (isError || endedBy || isModelFailure(message.content) || namesFailureRecord(message.content) || namesFailureRecord(message.failureText ?? '')) && (
                        <button type="button" className="msg-try-again" onClick={() => useFeedbackStore.getState().report((message.failureText || endedBy || message.content).slice(0, 4000))}>
                            <Bug size={12} aria-hidden="true" />
                            {t('feedback.report')}
                        </button>
                    )}
                    {message.role === 'assistant' && !isStreaming && (namesFailureRecord(message.content) || namesFailureRecord(message.failureText ?? '')) && (
                        <TroubleshootingReport classes={CHAT_REPORT_CLASSES} note={t('msg.reportNote')} />
                    )}
                    {message.role === 'assistant'
                        && !isStreaming
                        && !hasConnectCard({ cards: message.cards ?? cards })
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

function ClearCustomModel({ model }: { model: string }) {
    const t = useT();
    const matches = useModelStore(s => s.active?.is_custom && s.active.model === model && !s.queued);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [cleared, setCleared] = useState(false);
    const pending = useRef(false);

    async function clear() {
        if (pending.current) return;
        pending.current = true;
        setSaving(true);
        setError(null);
        try {
            await api.updateSettings({ custom_model: '', expected_custom_model: model });
            setCleared(true);
            await syncModelAfterSettingChange(model);
        } catch (err) {
            if (err instanceof api.ApiError && err.reason === 'custom_model_changed') {
                setError(t('failedTurn.customModelChanged'));
                await syncModelAfterSettingChange(model);
            } else if (err instanceof api.ApiError && err.reason === 'custom_model_needs_pick') {
                setError(t('failedTurn.customModelNeedsPick'));
            } else {
                setError(t('appHelp.memory.saveFailed', { reason: err instanceof Error ? err.message : String(err) }));
            }
        } finally {
            pending.current = false;
            setSaving(false);
        }
    }

    return (
        <>
            {matches && !cleared && (
                <button type="button" className="msg-try-again" disabled={saving} aria-busy={saving} onClick={clear}>
                    <Trash2 size={12} aria-hidden="true" />
                    {t('failedTurn.clearCustomModel')}
                </button>
            )}
            {cleared && <p role="status" className="msg-report-hint">{t('failedTurn.customModelCleared')}</p>}
            {error && <p role="alert" className="msg-report-error">{error}</p>}
        </>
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
            <pre id={bodyId}><code>{code}</code></pre>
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

/**
 * The written file an inline-code span names: its exact path, or a bare name
 * only one written file has. Two writes sharing a name stay plain code.
 */
function writtenFileFor(files: readonly string[], children: React.ReactNode): string | null {
    if (typeof children !== 'string' || files.length === 0) return null;
    const text = children.trim();
    if (!text) return null;
    if (files.includes(text)) return text;
    if (/[\\/]/.test(text)) return null;
    const name = text.toLowerCase();
    const matches = files.filter((f) => (f.split(/[\\/]/).pop() ?? '').toLowerCase() === name);
    return matches.length === 1 ? matches[0] : null;
}

function inlineCodePath(children: React.ReactNode): string | null {
    if (typeof children !== 'string') return null;
    const text = children.trim();
    return WIN_PATH_ONLY_RE.test(text) ? text : null;
}

/** The path with a line break allowed after each folder, so a long one wraps between names. */
function breakableAtFolders(text: string): React.ReactNode {
    return text.split(/(?<=[\\/])/).map((part, i) => <React.Fragment key={i}>{i > 0 && <wbr />}{part}</React.Fragment>);
}

function FilePathLink({ path, label }: { path: string; label?: string }) {
    const t = useT();
    return (
        <PathLink path={path} className="file-path-link" dir="ltr" title={t('msg.openInExplorer', { path: visibleName(path) })} t={t}>
            <FolderOpen size={12} className="file-path-icon" />
            {breakableAtFolders(visibleName(label ?? path))}
        </PathLink>
    );
}

/** Split text into segments, replacing file paths with clickable links. */
function linkifyFilePaths(text: string): React.ReactNode {
    const parts: React.ReactNode[] = [];
    let lastIndex = 0;

    for (const { start, path } of findFilePaths(text)) {
        if (start > lastIndex) {
            parts.push(text.slice(lastIndex, start));
        }
        parts.push(<FilePathLink key={start} path={path} />);
        lastIndex = start + path.length;
    }

    if (parts.length === 0) return text;

    // Add remaining text
    if (lastIndex < text.length) {
        parts.push(text.slice(lastIndex));
    }
    return <>{parts}</>;
}

/** The library's documents, as citations in an answer can name them. */
const CitationContext = createContext<CitationIndex>(buildCitationIndex([]));
/** The chat the answer belongs to, which a citation names to open its document. */
const CitationChatContext = createContext<string | null>(null);

/** A cited library document; opens at `page` (the first page cited after it, when there is one). */
function CitationLink({ doc, page, t }: { doc: CitedDoc; page?: number; t: Translate }) {
    const sessionId = useContext(CitationChatContext);
    return (
        <a
            className="citation-link"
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
    // The writing cursor follows the text and stays a direct child of the paragraph.
    const last = out[out.length - 1];
    if (React.isValidElement<{ className?: string }>(last) && last.type === 'span' && last.props.className === 'cursor') {
        return <>{isolateFilenames(out.slice(0, -1))}{last}</>;
    }
    return <>{isolateFilenames(out)}</>;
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
    // Links open in new tab
    a({ href, children, className }) {
        if (isUploadUrl(href)) return <AttachmentLink href={href}>{children}</AttachmentLink>;
        if (className?.split(' ').includes(REMOTE_IMAGE_CLASS)) return <RemoteImageLink href={href}>{children}</RemoteImageLink>;
        return (
            <a
                href={href}
                target="_blank"
                rel="noopener noreferrer"
                className="md-link"
            >
                {children}
            </a>
        );
    },
    // Only the app's own uploads reach here with a source; see safeUrlTransform.
    img({ src, alt }) {
        if (!src) return alt ? <span>{alt}</span> : null;
        return <img className="md-image" src={src} alt={alt ?? ''} />;
    },
    // Paragraphs — linkify file paths in text children
    p({ children }) {
        return <p className="md-p" dir="auto"><Linkified>{children}</Linkified></p>;
    },
    // Headers
    h1({ children }) {
        return <h2 className="md-h2" dir="auto"><Linkified>{children}</Linkified></h2>;
    },
    h2({ children }) {
        return <h3 className="md-h3" dir="auto"><Linkified>{children}</Linkified></h3>;
    },
    h3({ children }) {
        return <h4 className="md-h4" dir="auto"><Linkified>{children}</Linkified></h4>;
    },
    h4({ children }) {
        return <h5 className="md-h5" dir="auto"><Linkified>{children}</Linkified></h5>;
    },
    h5({ children }) {
        return <h6 className="md-h5" dir="auto"><Linkified>{children}</Linkified></h6>;
    },
    h6({ children }) {
        return <h6 className="md-h5" dir="auto"><Linkified>{children}</Linkified></h6>;
    },
    // Lists
    ul({ children }) {
        return <ul className="md-ul" dir="auto">{children}</ul>;
    },
    ol({ children, start }) {
        return <ol className="md-ol" start={start} dir="auto">{children}</ol>;
    },
    li({ children, className }) {
        return <li className={className ? `md-li ${className}` : 'md-li'} dir="auto"><Linkified>{children}</Linkified></li>;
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

export function RenderedContent({ content, sessionId = null, showCursor, isStreaming = false, writtenFiles = NO_WRITTEN_FILES, skills = null, file = false, keepIndent = false }: {
    content: string;
    /** The chat the content belongs to, so a file link it holds opens with that chat's grants. */
    sessionId?: string | null;
    showCursor?: boolean;
    isStreaming?: boolean;
    writtenFiles?: readonly string[];
    /** For what the user typed: marks the skill command that ran. */
    skills?: ReadonlyMap<string, SkillInfo> | null;
    /** The content is a Markdown file, whose hard-wrapped lines are one paragraph. */
    file?: boolean;
    /** The user's own text: lines keep the spaces they were typed with. */
    keepIndent?: boolean;
}) {
    const documents = useChatStore((s) => s.documents);
    const citations = useMemo(() => buildCitationIndex(documents), [documents]);
    const markdown = useMemo(() => normalizeMathDelimiters(content), [content]);
    const remarkPlugins = useMemo(() => {
        const base = [remarkGfm, REMARK_MATH, remarkNumericColumns, remarkDunderNames, remarkWindowsPaths, ...(keepIndent ? [remarkKeepIndent] : []), file ? remarkDocumentBreaks : remarkSoftBreaks] as PluggableList;
        return skills ? [...base, [remarkSkillCommand, { skills }]] as PluggableList : base;
    }, [skills, file, keepIndent]);
    // A streaming reply changes every frame and a skill map is per-chat, so neither is kept.
    // Upload links carry the API base, which moves when the desktop app restarts the backend on a new port.
    const cacheKey = isStreaming || showCursor || skills ? null : `${getApiBase()}\n${file ? 'f' : '-'}${keepIndent ? 'k' : '-'}${markdown}`;
    const tree = useMemo(() => parseMarkdown({
        remarkPlugins,
        disallowedElements: DISALLOWED,
        rehypePlugins: showCursor ? [...REHYPE_PLUGINS, rehypeWritingCursor] : REHYPE_PLUGINS,
        urlTransform: safeUrlTransform,
        components: skills ? USER_MARKDOWN_COMPONENTS : MARKDOWN_COMPONENTS,
        children: markdown,
    }, cacheKey), [remarkPlugins, skills, markdown, cacheKey, showCursor]);
    if (!content && !showCursor) return null;
    if (!content && showCursor) return <span className="cursor" />;

    return (
        <StreamingContext.Provider value={isStreaming}>
        <CitationContext.Provider value={citations}>
        <CitationChatContext.Provider value={sessionId}>
        <WrittenFilesContext.Provider value={writtenFiles}>
        <div className="md-content">
            {tree}
            {/* drawMarkdown shows unparseable text in a plain pre without running plugins. */}
            {showCursor && tree.type === 'pre' && <span className="cursor" />}
        </div>
        </WrittenFilesContext.Provider>
        </CitationChatContext.Provider>
        </CitationContext.Provider>
        </StreamingContext.Provider>
    );
}
