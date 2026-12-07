// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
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
/** The preview follows typing after this pause. */
export const PREVIEW_DELAY_MS = 400;

const KINDS: FeedbackKind[] = ['bug', 'idea', 'comment'];
const META_LABELS: Record<string, MessageKey> = {
    app_version: 'feedback.meta.version',
    os: 'feedback.meta.os',
    arch: 'feedback.meta.arch',
    model: 'feedback.meta.model',
    harness: 'feedback.meta.harness',
    surface: 'feedback.meta.surface',
    locale: 'feedback.meta.locale',
};
/** The text parts of a submission, in the order the preview shows them. */
const PARTS: [string, MessageKey][] = [
    ['message', 'feedback.preview.message'],
    ['transcript', 'feedback.preview.chat'],
    ['system', 'feedback.preview.system'],
    ['logs', 'feedback.preview.logs'],
];

const errorText = (err: unknown) => (err instanceof Error ? err.message : String(err));

/** The usual reasons a send fails, in the user's language; anything else keeps the server's words. */
const SEND_FAILURES: Record<number, MessageKey> = {
    409: 'feedback.failed.offlineMode',
    410: 'feedback.failed.previewExpired',
    429: 'feedback.failed.tooMany',
    502: 'feedback.failed.unreachable',
    503: 'feedback.failed.paused',
};

/**
 * Send feedback: a bug, an idea or a comment, straight to the GAIA team. Nothing
 * personal is attached unless ticked, and "See what's sent" shows the exact
 * submission, which is then what Send transmits.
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
    // The preview and the request it was made for: Send uses it only while they match.
    const [preview, setPreview] = useState<{ key: string; data: FeedbackPreview } | null>(null);
    const [previewError, setPreviewError] = useState<{ key: string; text: string } | null>(null);
    const [refresh, setRefresh] = useState(0);

    const includeChat = draft.includeChat && !!sessionId && draft.chatId === sessionId;

    useEffect(() => {
        if (!open) return;
        setSentId(null);
        setError(null);
        setShowDetails(false);
        setPreview(null);
        setPreviewError(null);
    }, [open]);

    const request = useMemo((): FeedbackRequest => ({
        message: draft.message,
        kind: draft.kind,
        email: draft.email.trim() || null,
        session_id: sessionId,
        include_transcript: includeChat,
        include_logs: draft.includeLogs,
        include_system: draft.includeSystem,
        error: draft.includeLogs ? reported : null,
        locale: t.locale,
        surface: feedbackSurface(),
    }), [draft.message, draft.kind, draft.email, draft.includeLogs, draft.includeSystem, reported, sessionId, includeChat, t.locale]);
    const requestKey = useMemo(() => JSON.stringify(request), [request]);

    useEffect(() => {
        if (!open || !showDetails) return;
        let live = true;
        const timer = setTimeout(() => {
            previewFeedback(request)
                .then((data) => { if (live) { setPreview({ key: requestKey, data }); setPreviewError(null); } })
                .catch((err) => { if (live) setPreviewError({ key: requestKey, text: errorText(err) }); });
        }, PREVIEW_DELAY_MS);
        return () => { live = false; clearTimeout(timer); };
        // `request` changes exactly when `requestKey` does.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [open, showDetails, requestKey, refresh]);

    const close = useCallback(() => hide(), [hide]);
    useEscapeToClose(open, close);
    useFocusTrap(panel, open);
    useDialogFocus(panel, open);

    const trimmed = draft.message.trim();
    // Code points, as the intake counts them: an emoji is one character, not two.
    const chars = [...draft.message].length;
    const tooLong = chars > MAX_FEEDBACK;
    const shown = showDetails && preview?.key === requestKey ? preview.data : null;
    const shownError = showDetails && previewError?.key === requestKey ? previewError.text : null;
    const previewSettled = !showDetails || shown !== null || shownError !== null;
    // With the preview open, Send works only on what it shows: no preview, no send.
    const canSend = !!trimmed && !tooLong && !sending && (!showDetails || !!shown?.token);

    const send = useCallback(async () => {
        if (!canSend) return;
        setSending(true);
        setError(null);
        try {
            const res = await sendFeedback(shown?.token ? { ...request, preview_token: shown.token } : request);
            setSentId(res.id);
            clear();
        } catch (err) {
            const status = err instanceof ApiError ? err.httpStatus : 0;
            // A used or expired snapshot can't be sent again: show a fresh one.
            setPreview(null);
            setRefresh((n) => n + 1);
            const known = SEND_FAILURES[status];
            setError(known ? t(known, { email: HELP_EMAIL }) : t('feedback.failed', { error: errorText(err) }));
        } finally {
            setSending(false);
        }
    }, [canSend, request, shown, clear, t]);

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
                        <p className="feedback-hint">{t('feedback.sentRefHint', { email: HELP_EMAIL })}</p>
                    </div>
                    <div className="feedback-actions">
                        <button type="button" className="btn-primary" onClick={close} autoFocus>{t('feedback.close')}</button>
                    </div>
                </div>
            </div>,
            document.body,
        );
    }

    const payload = shown?.payload as Record<string, unknown> | undefined;
    const rows: [string, string][] = payload ? [
        ...(typeof payload.kind === 'string' ? [[t('feedback.preview.kind'), t(`feedback.kind.${payload.kind as FeedbackKind}`)] as [string, string]] : []),
        ...(typeof payload.email === 'string' ? [[t('feedback.preview.email'), payload.email] as [string, string]] : []),
        ...Object.entries((payload.meta ?? {}) as Record<string, string | null>)
            .filter(([, v]) => v)
            .map(([k, v]) => [META_LABELS[k] ? t(META_LABELS[k]) : k, String(v)] as [string, string]),
        ...(typeof payload.feedback_id === 'string' ? [[t('feedback.preview.id'), payload.feedback_id] as [string, string]] : []),
        ...(typeof payload.feedback_key === 'string' ? [[t('feedback.preview.key'), payload.feedback_key] as [string, string]] : []),
    ] : [];

    return createPortal(
        <div className="feedback-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget && !sending) close(); }}>
            <div ref={panel} className="feedback" role="dialog" aria-modal="true" aria-labelledby="feedback-title" aria-describedby="feedback-lede">
                <div className="feedback-head">
                    <h2 id="feedback-title" className="feedback-title">{t(prompted ? 'feedback.prompt.title' : reported ? 'feedback.report.title' : 'feedback.title')}</h2>
                    <button type="button" className="feedback-x" onClick={close} aria-label={t('feedback.close')} title={t('feedback.close')}>
                        <X size={16} />
                    </button>
                </div>
                <p id="feedback-lede" className="feedback-lede">{t(prompted ? 'feedback.prompt.lede' : reported ? 'feedback.report.lede' : 'feedback.lede')}</p>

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
                    placeholder={t.bare(prompted ? 'feedback.prompt.placeholder' : reported ? 'feedback.report.placeholder' : 'feedback.placeholder')}
                    aria-label={t('feedback.message')}
                    aria-invalid={tooLong}
                    rows={5}
                    autoFocus
                    dir="auto"
                />
                {chars >= COUNT_FROM && (
                    <p className={`feedback-count${tooLong ? ' is-over' : ''}`} aria-live="polite">
                        <bdi dir="ltr">{chars.toLocaleString()} / {MAX_FEEDBACK.toLocaleString()}</bdi>
                    </p>
                )}

                <div className="feedback-checks">
                    {sessionId && (
                        <label className="feedback-check" title={t.bare('feedback.includeChatHint')}>
                            <input type="checkbox" checked={includeChat} onChange={(e) => edit({ includeChat: e.target.checked, chatId: sessionId })} />
                            <span>{t('feedback.includeChat')}</span>
                        </label>
                    )}
                    <label className="feedback-check" title={t.bare('feedback.includeLogsHint')}>
                        <input type="checkbox" checked={draft.includeLogs} onChange={(e) => edit({ includeLogs: e.target.checked })} />
                        <span>{t(reported ? 'feedback.includeLogsError' : 'feedback.includeLogs')}</span>
                    </label>
                    <label className="feedback-check" title={t.bare('feedback.includeSystemHint')}>
                        <input type="checkbox" checked={draft.includeSystem} onChange={(e) => edit({ includeSystem: e.target.checked })} />
                        <span>{t('feedback.includeSystem')}</span>
                    </label>
                </div>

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
                    {t('feedback.disclosure')}{' '}
                    <button type="button" className="feedback-link" aria-expanded={showDetails} onClick={() => setShowDetails((v) => !v)}>
                        {showDetails ? t('feedback.hideSent') : t('feedback.showSent')}
                    </button>
                </p>
                {showDetails && (
                    <div className="feedback-details" aria-busy={!previewSettled}>
                        {shownError && <p className="setup-error" role="alert">{t('feedback.previewFailed', { error: shownError })}</p>}
                        {!previewSettled && <p className="feedback-hint"><Loader2 size={13} className="spin" aria-hidden="true" /> {t('feedback.preparing')}</p>}
                        {shown && payload && (
                            <>
                                {(payload.transcript != null || payload.logs != null || payload.system != null) && <p className="feedback-hint">{t('feedback.disclosureChat')}</p>}
                                <dl className="feedback-meta">
                                    <div className="feedback-meta-row">
                                        <dt>{t('feedback.meta.destination')}</dt>
                                        <dd><bdi dir="ltr">{shown.destination}</bdi></dd>
                                    </div>
                                    {rows.map(([label, value]) => (
                                        <div key={label} className="feedback-meta-row">
                                            <dt>{label}</dt>
                                            <dd><bdi dir="ltr">{value}</bdi></dd>
                                        </div>
                                    ))}
                                </dl>
                                {PARTS.filter(([field]) => typeof payload[field] === 'string').map(([field, label]) => (
                                    <section key={field} className="feedback-part" aria-label={t.bare(label)}>
                                        <h3 className="feedback-part-label">{t(label)}</h3>
                                        <pre
                                            className={`feedback-transcript${field === 'logs' || field === 'system' ? ' feedback-logs' : ''}`}
                                            dir={field === 'logs' || field === 'system' ? 'ltr' : 'auto'}
                                            tabIndex={0}
                                        >
                                            {payload[field] as string}
                                        </pre>
                                    </section>
                                ))}
                            </>
                        )}
                    </div>
                )}

                {error && <p className="setup-error" role="alert">{error}</p>}

                <div className="feedback-actions">
                    <a
                        href={`mailto:${HELP_EMAIL}`}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="feedback-link feedback-mail"
                        title={t.bare('feedback.helpLead')}
                        aria-label={t('feedback.helpEmail', { email: HELP_EMAIL })}
                    >
                        <bdi dir="ltr">{HELP_EMAIL}</bdi>
                    </a>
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
