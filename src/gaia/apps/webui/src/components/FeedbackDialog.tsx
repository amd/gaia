// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { CheckCircle2, Loader2, X } from 'lucide-react';
import { useDialogFocus } from '../hooks/useDialogFocus';
import { useEscapeToClose } from '../hooks/useEscapeToClose';
import { useFocusTrap } from '../hooks/useFocusTrap';
import { useT } from '../i18n/useT';
import type { MessageKey } from '../i18n/registry';
import { ApiError } from '../services/api';
import { feedbackSurface, previewFeedback, sendFeedback } from '../services/feedbackApi';
import { useChatStore } from '../stores/chatStore';
import { useFeedbackStore, type FeedbackKind } from '../stores/feedbackStore';
import type { FeedbackPreview, FeedbackRequest } from '../types/api.gen';
import { formatShortcut } from '../utils/platform';
import './FeedbackDialog.css';

/** The intake's limit (workers/admin/src/feedback.ts). */
export const MAX_FEEDBACK = 5000;
/** Where people write when they need help rather than to leave feedback. */
export const HELP_EMAIL = 'gaia@amd.com';
/** The counter shows from here, so the limit is never a surprise. */
const COUNT_FROM = 4000;

const KINDS: FeedbackKind[] = ['bug', 'idea', 'praise'];
const META_LABELS: Record<string, MessageKey> = {
    app_version: 'feedback.meta.version',
    os: 'feedback.meta.os',
    arch: 'feedback.meta.arch',
    model: 'feedback.meta.model',
    harness: 'feedback.meta.harness',
    surface: 'feedback.meta.surface',
    locale: 'feedback.meta.locale',
};

const errorText = (err: unknown) => (err instanceof Error ? err.message : String(err));

/** The usual reasons a send fails, in the user's language; anything else keeps the server's words. */
const SEND_FAILURES: Record<number, MessageKey> = {
    409: 'feedback.failed.offlineMode',
    429: 'feedback.failed.tooMany',
    502: 'feedback.failed.unreachable',
};

/**
 * Send feedback: a bug, an idea or praise, straight to the GAIA team. Says what
 * leaves the PC before it does, and shows it on request.
 */
export function FeedbackDialog() {
    const t = useT();
    const open = useFeedbackStore((s) => s.open);
    const prompted = useFeedbackStore((s) => s.prompted);
    const reported = useFeedbackStore((s) => s.error);
    const draft = useFeedbackStore((s) => s.draft);
    const edit = useFeedbackStore((s) => s.edit);
    const hide = useFeedbackStore((s) => s.hide);
    const clear = useFeedbackStore((s) => s.clear);
    const sessionId = useChatStore((s) => s.currentSessionId);
    const panel = useRef<HTMLDivElement>(null);
    const [sending, setSending] = useState(false);
    const [sentId, setSentId] = useState<number | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [showDetails, setShowDetails] = useState(false);
    const [preview, setPreview] = useState<FeedbackPreview | null>(null);
    const [previewError, setPreviewError] = useState<string | null>(null);

    const includeChat = draft.includeChat && !!sessionId;

    useEffect(() => {
        if (!open) return;
        setSentId(null);
        setError(null);
        setShowDetails(false);
    }, [open]);

    const request = useCallback((): FeedbackRequest => ({
        message: draft.message,
        kind: draft.kind,
        email: draft.email.trim() || null,
        session_id: sessionId,
        include_transcript: includeChat,
        include_logs: draft.includeLogs,
        error: draft.includeLogs ? reported : null,
        locale: t.locale,
        surface: feedbackSurface(),
    }), [draft.message, draft.kind, draft.email, draft.includeLogs, reported, sessionId, includeChat, t.locale]);

    // The details depend on what is attached, not on the message being typed.
    const includeLogs = draft.includeLogs;
    useEffect(() => {
        if (!open || !showDetails) return;
        let live = true;
        setPreview(null);
        setPreviewError(null);
        previewFeedback({
            message: '', session_id: sessionId, include_transcript: includeChat,
            include_logs: includeLogs, error: includeLogs ? reported : null, locale: t.locale, surface: feedbackSurface(),
        })
            .then((p) => { if (live) setPreview(p); })
            .catch((err) => { if (live) setPreviewError(errorText(err)); });
        return () => { live = false; };
    }, [open, showDetails, sessionId, includeChat, includeLogs, reported, t.locale]);

    const close = useCallback(() => hide(), [hide]);
    useEscapeToClose(open, close);
    useFocusTrap(panel, open);
    useDialogFocus(panel, open);

    const trimmed = draft.message.trim();
    const tooLong = draft.message.length > MAX_FEEDBACK;
    const canSend = !!trimmed && !tooLong && !sending;

    const send = useCallback(async () => {
        if (!canSend) return;
        setSending(true);
        setError(null);
        try {
            const res = await sendFeedback(request());
            setSentId(res.id);
            clear();
        } catch (err) {
            const known = err instanceof ApiError ? SEND_FAILURES[err.httpStatus] : undefined;
            setError(known ? t(known) : t('feedback.failed', { error: errorText(err) }));
        } finally {
            setSending(false);
        }
    }, [canSend, request, clear, t]);

    const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
        if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
            e.preventDefault();
            void send();
        }
    };

    if (!open) return null;

    if (sentId != null) {
        return createPortal(
            <div className="feedback-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) close(); }}>
                <div ref={panel} className="feedback" role="dialog" aria-modal="true" aria-labelledby="feedback-title">
                    <div className="feedback-done" role="status">
                        <CheckCircle2 size={28} className="feedback-done-icon" aria-hidden="true" />
                        <h2 id="feedback-title" className="feedback-title">{t('feedback.sent')}</h2>
                        <p className="feedback-lede">{t('feedback.sentRef')} <bdi dir="ltr">#{sentId}</bdi></p>
                    </div>
                    <div className="feedback-actions">
                        <button type="button" className="btn-primary" onClick={close} autoFocus>{t('feedback.close')}</button>
                    </div>
                </div>
            </div>,
            document.body,
        );
    }

    return createPortal(
        <div className="feedback-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget && !sending) close(); }}>
            <div ref={panel} className="feedback" role="dialog" aria-modal="true" aria-labelledby="feedback-title" aria-describedby="feedback-lede">
                <div className="feedback-head">
                    <h2 id="feedback-title" className="feedback-title">{t(prompted ? 'feedback.prompt.title' : 'feedback.title')}</h2>
                    <button type="button" className="feedback-x" onClick={close} aria-label={t('feedback.close')} title={t('feedback.close')}>
                        <X size={16} />
                    </button>
                </div>
                <p id="feedback-lede" className="feedback-lede">{t(prompted ? 'feedback.prompt.lede' : 'feedback.lede')}</p>

                <div className="feedback-kinds" role="group" aria-label={t('feedback.kind')}>
                    {KINDS.map((k) => (
                        <button
                            key={k}
                            type="button"
                            className="feedback-kind"
                            aria-pressed={draft.kind === k}
                            onClick={() => edit({ kind: draft.kind === k ? null : k })}
                        >
                            {t(`feedback.kind.${k}`)}
                        </button>
                    ))}
                </div>

                <textarea
                    className="feedback-text"
                    value={draft.message}
                    onChange={(e) => edit({ message: e.target.value })}
                    onKeyDown={onKeyDown}
                    placeholder={t.bare(prompted ? 'feedback.prompt.placeholder' : 'feedback.placeholder')}
                    aria-label={t('feedback.message')}
                    aria-invalid={tooLong}
                    rows={5}
                    autoFocus
                    dir="auto"
                />
                {draft.message.length >= COUNT_FROM && (
                    <p className={`feedback-count${tooLong ? ' is-over' : ''}`} aria-live="polite">
                        <bdi dir="ltr">{draft.message.length.toLocaleString()} / {MAX_FEEDBACK.toLocaleString()}</bdi>
                    </p>
                )}

                {sessionId && (
                    <label className="feedback-check">
                        <input type="checkbox" checked={includeChat} onChange={(e) => edit({ includeChat: e.target.checked })} />
                        <span>
                            {t('feedback.includeChat')}
                            <span className="feedback-hint">{t('feedback.includeChatHint')}</span>
                        </span>
                    </label>
                )}

                <label className="feedback-check">
                    <input type="checkbox" checked={draft.includeLogs} onChange={(e) => edit({ includeLogs: e.target.checked })} />
                    <span>
                        {t(reported ? 'feedback.includeLogsError' : 'feedback.includeLogs')}
                        <span className="feedback-hint">{t('feedback.includeLogsHint')}</span>
                    </span>
                </label>

                <input
                    className="feedback-email"
                    type="email"
                    value={draft.email}
                    onChange={(e) => edit({ email: e.target.value })}
                    placeholder={t.bare('feedback.email')}
                    aria-label={t('feedback.email')}
                    maxLength={254}
                    autoComplete="email"
                    dir="ltr"
                />

                <p className="feedback-note">
                    {t('feedback.disclosure')}{(includeChat || draft.includeLogs) && <> {t('feedback.disclosureChat')}</>}{' '}
                    <button type="button" className="feedback-link" aria-expanded={showDetails} onClick={() => setShowDetails((v) => !v)}>
                        {showDetails ? t('feedback.hideSent') : t('feedback.showSent')}
                    </button>
                </p>
                {showDetails && (
                    <div className="feedback-details">
                        {previewError && <p className="setup-error" role="alert">{t('feedback.previewFailed', { error: previewError })}</p>}
                        {!preview && !previewError && <p className="feedback-hint"><Loader2 size={13} className="spin" aria-hidden="true" /> {t('feedback.preparing')}</p>}
                        {preview && (
                            <>
                                <dl className="feedback-meta">
                                    <div className="feedback-meta-row">
                                        <dt>{t('feedback.meta.destination')}</dt>
                                        <dd><bdi dir="ltr">{preview.destination}</bdi></dd>
                                    </div>
                                    {Object.entries(preview.meta).filter(([, v]) => v).map(([k, v]) => (
                                        <div key={k} className="feedback-meta-row">
                                            <dt>{META_LABELS[k] ? t(META_LABELS[k]) : k}</dt>
                                            <dd><bdi dir="ltr">{v}</bdi></dd>
                                        </div>
                                    ))}
                                </dl>
                                {preview.transcript != null && (
                                    <pre className="feedback-transcript" dir="auto" tabIndex={0} aria-label={t('feedback.includeChat')}>{preview.transcript}</pre>
                                )}
                                {preview.logs != null && (
                                    <pre className="feedback-transcript feedback-logs" dir="ltr" tabIndex={0} aria-label={t('feedback.includeLogs')}>{preview.logs}</pre>
                                )}
                            </>
                        )}
                    </div>
                )}

                <p className="feedback-help">
                    {t('feedback.helpLead')}{' '}
                    <a href={`mailto:${HELP_EMAIL}`} target="_blank" rel="noopener noreferrer" className="feedback-link">
                        {t('feedback.helpEmail', { email: HELP_EMAIL })}
                    </a>
                </p>

                {error && <p className="setup-error" role="alert">{error}</p>}

                <div className="feedback-actions">
                    <button type="button" className="btn-secondary" onClick={close}>{t(prompted ? 'feedback.prompt.later' : 'feedback.cancel')}</button>
                    <button
                        type="button"
                        className="btn-primary"
                        onClick={() => void send()}
                        disabled={!canSend}
                        title={t.hint(t('feedback.send'), formatShortcut('Mod+Enter'))}
                    >
                        {sending ? <><Loader2 size={14} className="spin" aria-hidden="true" /> {t('feedback.sending')}</> : t('feedback.send')}
                    </button>
                </div>
            </div>
        </div>,
        document.body,
    );
}
