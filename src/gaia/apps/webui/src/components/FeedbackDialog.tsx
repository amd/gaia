// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useMemo, useRef, useState, type ClipboardEvent, type DragEvent, type KeyboardEvent, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { Check, CheckCircle2, FileText, Loader2, Paperclip, Plus, X } from 'lucide-react';
import { useCopyFeedback } from '../hooks/useCopyFeedback';
import { useDialogFocus } from '../hooks/useDialogFocus';
import { useEscapeToClose } from '../hooks/useEscapeToClose';
import { useFocusTrap } from '../hooks/useFocusTrap';
import type { MessageKey } from '../i18n/registry';
import { useT } from '../i18n/useT';
import { ApiError } from '../services/api';
import { feedbackSurface, previewFeedback, sendFeedback } from '../services/feedbackApi';
import { useChatStore } from '../stores/chatStore';
import { useFeedbackStore, type FeedbackDetail, type FeedbackKind } from '../stores/feedbackStore';
import type { FeedbackPreview, FeedbackRequest } from '../types/api.gen';
import { ACCEPT, FileRefusal, SHOT_ID, checkRoom, prepareFile } from '../utils/feedbackFiles';
import { formatSize } from '../utils/format';
import { formatShortcut } from '../utils/platform';
import './FeedbackDialog.css';

/** The intake's limit (workers/admin/src/feedback.ts). */
export const MAX_FEEDBACK = 5000;
export const HELP_EMAIL = 'gaia@amd.com';
export const ISSUES_URL = 'https://github.com/amd/gaia/issues/new/choose';
/** The counter shows from here, so the limit is never a surprise. */
const COUNT_FROM = 4000;
/** What's sent follows typing after this pause. */
export const PREVIEW_DELAY_MS = 400;

const KINDS: FeedbackKind[] = ['bug', 'idea', 'comment'];
const DETAILS: [FeedbackDetail, MessageKey][] = [
    ['app_version', 'feedback.meta.version'],
    ['os', 'feedback.meta.os'],
    ['model', 'feedback.meta.model'],
    ['harness', 'feedback.meta.harness'],
    ['surface', 'feedback.meta.surface'],
];

/** The usual reasons a send fails, in the user's language; anything else keeps the server's words. */
const SEND_FAILURES: Record<number, MessageKey> = {
    403: 'feedback.failed.refused',
    413: 'feedback.failed.files',
    429: 'feedback.failed.tooMany',
    501: 'feedback.failed.notOpen',
    502: 'feedback.failed.unreachable',
    503: 'feedback.failed.paused',
};
/** Trying again soon won't help with these, so another way to reach the team is offered. */
const USE_GITHUB = new Set([403, 501, 503]);

interface Failure { status: number; text: string }

/** The intake's own rule. */
const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

const errorText = (err: unknown) => (err instanceof Error ? err.message : String(err));

/** One thing that goes, or could go, with the message. */
function Chip({ on, onClick, disabled, title, children }: { on: boolean; onClick: () => void; disabled: boolean; title?: string; children: ReactNode }) {
    return (
        <button type="button" className="feedback-chip" aria-pressed={on} onClick={onClick} disabled={disabled} title={title}>
            {on ? <Check size={12} aria-hidden="true" /> : <Plus size={12} aria-hidden="true" />}
            <span>{children}</span>
        </button>
    );
}

/**
 * Send feedback straight to the GAIA team. Everything that goes with the message
 * is on screen and can be left out, and Send transmits the snapshot shown.
 */
export function FeedbackDialog() {
    const t = useT();
    const { open, draftId, error: reported, draft, files, shot, edit, attach, detach, hide, clear } = useFeedbackStore();
    const sessionId = useChatStore((s) => s.currentSessionId);
    const draftInternet = useChatStore((s) => s.draftInternet);
    const openSettings = useChatStore((s) => s.openSettings);
    const panel = useRef<HTMLDivElement>(null);
    const inFlight = useRef(false);
    const [sending, setSending] = useState(false);
    const [sentId, setSentId] = useState<number | null>(null);
    const [failure, setFailure] = useState<Failure | null>(null);
    /** A second Send confirms only the preview we asked the user to review. */
    const [review, setReview] = useState<FeedbackPreview | 'expired' | null>(null);
    /** A send that ended after the dialog was closed. */
    const [late, setLate] = useState<'sent' | 'failed' | null>(null);
    const [preview, setPreview] = useState<{ key: string; data: FeedbackPreview } | null>(null);
    const [previewError, setPreviewError] = useState<{ key: string; text: string } | null>(null);
    const [refresh, setRefresh] = useState(0);
    const [copied, copy] = useCopyFeedback();
    const picker = useRef<HTMLInputElement>(null);
    /** Files still being read. */
    const [adding, setAdding] = useState(0);
    const [refused, setRefused] = useState<string | null>(null);
    const [enlarged, setEnlarged] = useState<string | null>(null);

    const withChat = !!sessionId && draft.chatId === sessionId;
    const withError = !!reported && draft.error;
    const attaching = withChat || withError || draft.logs || draft.system;
    const trimmed = draft.message.trim();
    const email = draft.email.trim();
    // Code points, as the intake counts them: an emoji is one character, not two.
    const chars = [...trimmed].length;
    const tooLong = chars > MAX_FEEDBACK;

    const request = useMemo((): FeedbackRequest => ({
        // Over the limit nothing can be sent, but the rest still shows.
        message: tooLong ? '' : trimmed,
        kind: draft.kind,
        // A half-typed address is refused when sending, not while it is typed.
        email: EMAIL.test(email) ? email : null,
        session_id: sessionId,
        include_transcript: withChat,
        include_logs: draft.logs,
        include_system: draft.system,
        leave_out: draft.leaveOut,
        error: withError ? reported : null,
        surface: feedbackSurface(),
    }), [tooLong, trimmed, draft.kind, email, draft.logs, draft.system, draft.leaveOut, reported, sessionId, withChat, withError]);
    const requestKey = useMemo(() => JSON.stringify(request), [request]);

    const firstLoad = useRef(true);
    useEffect(() => {
        if (!open) {
            firstLoad.current = true;
            return;
        }
        setSentId(null);
        setLate(null);
    }, [open]);

    useEffect(() => {
        setAdding(0);
        setRefused(null);
        setEnlarged(null);
    }, [draftId]);

    useEffect(() => { setReview(null); }, [open, requestKey]);

    useEffect(() => {
        if (!open) return;
        let live = true;
        const timer = setTimeout(() => {
            previewFeedback(request)
                .then((data) => { if (live) { setPreview({ key: requestKey, data }); setPreviewError(null); } })
                .catch((err) => { if (live) setPreviewError({ key: requestKey, text: errorText(err) }); });
        }, firstLoad.current ? 0 : PREVIEW_DELAY_MS);
        firstLoad.current = false;
        return () => { live = false; clearTimeout(timer); };
        // `request` changes exactly when `requestKey` does.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [open, requestKey, refresh]);

    const close = useCallback(() => {
        if (!inFlight.current) setFailure(null);
        hide();
    }, [hide]);
    useEscapeToClose(open, close);
    useFocusTrap(panel, open);
    useDialogFocus(panel, open);

    const shown = preview?.data ?? null;
    /** The snapshot on screen is of exactly the current text and choices. */
    const current = preview?.key === requestKey;
    const gatherError = previewError?.key === requestKey ? previewError.text : null;
    const blocked = shown?.blocked ?? (!sessionId && !draftInternet ? 'internet_off' : null);
    // An attachment goes only as shown; words alone can be sent the moment they are typed.
    const canSend = !!trimmed && !tooLong && !sending && !adding && !blocked && (!attaching || (current && !!shown?.token));

    const refuse = (err: unknown) => {
        if (!(err instanceof FileRefusal)) throw err;
        setRefused(t(err.key, err.params));
    };
    const addFiles = async (list: File[]) => {
        if (inFlight.current || sentId != null || !list.length) return;
        const sameDraft = () => useFeedbackStore.getState().draftId === draftId;
        setRefused(null);
        setAdding((n) => n + 1);
        try {
            for (const file of list) {
                try {
                    const item = await prepareFile(file, useFeedbackStore.getState().files);
                    if (!sameDraft()) return;
                    // Another drop may have filled the report while this one was read.
                    checkRoom(item, useFeedbackStore.getState().files);
                    attach(item);
                } catch (err) {
                    if (!sameDraft()) return;
                    refuse(err);
                }
            }
        } finally {
            if (sameDraft()) setAdding((n) => n - 1);
        }
    };
    const withShot = files.some((f) => f.id === SHOT_ID);
    const toggleShot = () => {
        setRefused(null);
        if (withShot) {
            detach(SHOT_ID);
            return;
        }
        if (!shot) return;
        try {
            checkRoom(shot, files);
            attach(shot);
        } catch (err) {
            refuse(err);
        }
    };
    const onPaste = (e: ClipboardEvent) => {
        const pasted = [...e.clipboardData.files];
        // Office puts a picture beside copied text; the text is what was meant.
        if (!pasted.length || e.clipboardData.getData('text/plain')) return;
        e.preventDefault();
        void addFiles(pasted);
    };
    const onDragOver = (e: DragEvent) => { if (e.dataTransfer.types.includes('Files')) e.preventDefault(); };
    const onDrop = (e: DragEvent) => {
        if (!e.dataTransfer.types.includes('Files')) return;
        e.preventDefault();
        void addFiles([...e.dataTransfer.files]);
    };

    const send = async () => {
        if (!canSend || inFlight.current) return;
        if (email && !EMAIL.test(email)) {
            setFailure({ status: 0, text: t('feedback.failed.email') });
            return;
        }
        inFlight.current = true;
        setSending(true);
        setFailure(null);
        setReview(null);
        try {
            let data = current && shown?.token ? shown : null;
            if (!data) {
                data = await previewFeedback(request);
                const masked = data.payload.message !== trimmed;
                const newDetails = JSON.stringify(data.payload.meta) !== JSON.stringify(shown?.payload.meta);
                if (!data.token || data.blocked || masked || newDetails) {
                    // Never send what wasn't on screen.
                    setPreview({ key: requestKey, data });
                    if (!data.blocked) setReview(data);
                    return;
                }
            } else if (data.payload.message !== trimmed && (
                !review || review === 'expired' || JSON.stringify(review.payload) !== JSON.stringify(data.payload)
            )) {
                // The automatic preview may have finished before the first Send.
                setReview(data);
                return;
            }
            // A snapshot can be sent once.
            setPreview({ key: requestKey, data: { ...data, token: null } });
            const sent = await sendFeedback(data.token!, sessionId, files.map(({ name, data: content }) => ({ name, data: content })));
            clear();
            setSentId(sent.id);
            if (!useFeedbackStore.getState().open) setLate('sent');
        } catch (err) {
            const status = err instanceof ApiError ? err.httpStatus ?? 0 : 0;
            setRefresh((n) => n + 1);
            // 409: a privacy setting changed meanwhile; the fresh preview says which. 410: the snapshot expired.
            if (status === 410) setReview('expired');
            if (status === 410 || status === 409) return;
            const known = SEND_FAILURES[status];
            setFailure({ status, text: known ? t(known, { email: HELP_EMAIL }) : t('feedback.failed', { error: errorText(err) }) });
            if (!useFeedbackStore.getState().open) setLate('failed');
        } finally {
            inFlight.current = false;
            setSending(false);
        }
    };

    const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
        if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
            e.preventDefault();
            void send();
        }
    };
    const toggleDetail = (field: FeedbackDetail) => edit({
        leaveOut: draft.leaveOut.includes(field) ? draft.leaveOut.filter((f) => f !== field) : [...draft.leaveOut, field],
    });
    const goToPrivacy = () => { close(); openSettings('privacy'); };

    if (!open) {
        if (!late) return null;
        return createPortal(
            <div className="toast toast-dismissible" role={late === 'failed' ? 'alert' : 'status'}>
                <span>
                    {t(late === 'failed' ? 'feedback.late.failed' : 'feedback.sent')}
                    {late === 'sent' && sentId != null && <> {t('feedback.sentRef')} <bdi dir="ltr">#{sentId}</bdi></>}
                </span>
                {late === 'failed' && (
                    <button type="button" className="feedback-link" onClick={() => useFeedbackStore.setState({ open: true })}>{t('feedback.late.open')}</button>
                )}
                <button type="button" className="toast-dismiss" onClick={() => setLate(null)} aria-label={t('banner.dismiss')}>
                    <X size={14} aria-hidden="true" />
                </button>
            </div>,
            document.body,
        );
    }

    const frame = (children: ReactNode) => createPortal(
        <div className="feedback-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) close(); }} onDragOver={onDragOver} onDrop={onDrop} onPaste={onPaste}>
            <div ref={panel} className="feedback" role="dialog" aria-modal="true" aria-labelledby="feedback-title">
                {children}
            </div>
        </div>,
        document.body,
    );

    if (sentId != null) {
        return frame(
            <>
                <div className="feedback-done" role="status">
                    <CheckCircle2 size={28} className="feedback-done-icon" aria-hidden="true" />
                    <h2 id="feedback-title" className="feedback-title">{t('feedback.sent')}</h2>
                    <p className="feedback-quiet">{t('feedback.sentRef')} <bdi dir="ltr">#{sentId}</bdi></p>
                    <p className="feedback-quiet">{t('feedback.sentRefHint', { email: HELP_EMAIL })}</p>
                </div>
                <div className="feedback-foot feedback-actions">
                    <button type="button" className="btn-primary" onClick={close} autoFocus>{t('feedback.close')}</button>
                </div>
            </>,
        );
    }

    const payload = shown?.payload;
    // A failed report may be pasted into a public issue. Copy only the current preview.
    const copyMessage = current && typeof payload?.message === 'string' ? payload.message : '';
    const detailText = (field: FeedbackDetail, value: string) =>
        field === 'app_version' ? `GAIA ${value}` : field === 'surface' ? t.bare(value === 'desktop' ? 'feedback.surface.desktop' : 'feedback.surface.browser') : value;
    // Shown while it is what would go: a masked message, then each attachment word for word.
    const parts: [MessageKey, string, boolean][] = !payload ? [] : [
        ...(current && trimmed && !tooLong && payload.message !== trimmed ? [['feedback.masked', String(payload.message ?? ''), false] as [MessageKey, string, boolean]] : []),
        ...(withChat && payload.transcript ? [['feedback.add.chat', String(payload.transcript), false] as [MessageKey, string, boolean]] : []),
        ...((draft.logs || withError) && payload.logs ? [[draft.logs ? (withError ? 'feedback.add.logsError' : 'feedback.add.logs') : 'feedback.add.error', String(payload.logs), true] as [MessageKey, string, boolean]] : []),
        ...(draft.system && payload.system ? [['feedback.add.system', String(payload.system), true] as [MessageKey, string, boolean]] : []),
    ];

    return frame(
        <>
            <div className="feedback-head">
                <h2 id="feedback-title" className="feedback-title">{t(reported ? 'feedback.report.title' : 'feedback.open')}</h2>
                <button type="button" className="feedback-x" onClick={close} aria-label={t('feedback.close')} title={t('feedback.close')}>
                    <X size={16} aria-hidden="true" />
                </button>
            </div>

            <div className="feedback-body">
                <div className="feedback-kinds" role="group" aria-label={t('feedback.kind')}>
                    {KINDS.map((k) => (
                        <button
                            key={k}
                            type="button"
                            className="feedback-kind"
                            aria-pressed={draft.kind === k}
                            onClick={() => edit({ kind: draft.kind === k ? null : k })}
                            disabled={sending}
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
                    placeholder={t.bare(reported ? 'feedback.report.placeholder' : 'feedback.placeholder')}
                    aria-label={t('feedback.message')}
                    aria-invalid={tooLong}
                    readOnly={sending}
                    rows={5}
                    autoFocus
                    dir="auto"
                />
                {chars >= COUNT_FROM && (
                    <p className={`feedback-count${tooLong ? ' is-invalid' : ''}`} aria-live="polite">
                        <bdi dir="ltr">{chars.toLocaleString()} / {MAX_FEEDBACK.toLocaleString()}</bdi>
                    </p>
                )}
                <input
                    className="feedback-email"
                    type="email"
                    value={draft.email}
                    onChange={(e) => edit({ email: e.target.value })}
                    placeholder={t.bare('feedback.email')}
                    aria-label={t('feedback.email')}
                    readOnly={sending}
                    maxLength={254}
                    autoComplete="email"
                    dir="ltr"
                />

                <section className="feedback-files" aria-label={t('feedback.files')}>
                    <div className="feedback-files-add">
                        <button type="button" className="feedback-attach" onClick={() => picker.current?.click()} disabled={sending}>
                            <Paperclip size={14} aria-hidden="true" /> {t('feedback.files.add')}
                        </button>
                        <input
                            ref={picker}
                            type="file"
                            hidden
                            multiple
                            accept={ACCEPT}
                            onChange={(e) => {
                                const picked = [...(e.target.files ?? [])];
                                // So the same file can be picked again after it was removed.
                                e.target.value = '';
                                void addFiles(picked);
                            }}
                        />
                        {(shot || withShot) && (
                            <label className="feedback-shot">
                                <input type="checkbox" checked={withShot} onChange={toggleShot} disabled={sending || (!shot && !withShot)} />
                                {t('feedback.shot')}
                            </label>
                        )}
                    </div>
                    {files.length > 0 && (
                        <ul className="feedback-file-list">
                            {files.map((f) => (
                                <li key={f.id} className="feedback-file">
                                    {f.url ? (
                                        <button
                                            type="button"
                                            className="feedback-thumb"
                                            aria-expanded={enlarged === f.id}
                                            aria-label={t('feedback.files.enlarge', { name: f.name })}
                                            onClick={() => setEnlarged(enlarged === f.id ? null : f.id)}
                                        >
                                            <img src={f.url} alt="" />
                                        </button>
                                    ) : <FileText size={20} aria-hidden="true" />}
                                    <span className="feedback-file-name"><bdi>{f.name}</bdi></span>
                                    <bdi dir="ltr" className="feedback-quiet">{formatSize(f.size)}</bdi>
                                    <button type="button" className="feedback-x" onClick={() => detach(f.id)} disabled={sending} aria-label={t('feedback.files.remove', { name: f.name })}>
                                        <X size={14} aria-hidden="true" />
                                    </button>
                                    {f.url && enlarged === f.id && <img className="feedback-large" src={f.url} alt={f.name} />}
                                </li>
                            ))}
                        </ul>
                    )}
                    {adding > 0 && <p className="feedback-quiet" role="status"><Loader2 size={13} className="spin" aria-hidden="true" /> {t('feedback.files.adding')}</p>}
                    {refused && <p className="feedback-problem is-error" role="alert">{refused}</p>}
                    {files.length > 0 && <p className="feedback-quiet">{t('feedback.files.asIs')}</p>}
                </section>

                <section className="feedback-with" aria-labelledby="feedback-with">
                    <h3 id="feedback-with" className="feedback-label">{t('feedback.with')}</h3>
                    <div className="feedback-chips">
                        {shown && DETAILS.filter(([field]) => shown.details[field]).map(([field, label]) => (
                            <Chip key={field} on={!draft.leaveOut.includes(field)} onClick={() => toggleDetail(field)} disabled={sending} title={t.bare(label)}>
                                <bdi>{detailText(field, shown.details[field] ?? '')}</bdi>
                            </Chip>
                        ))}
                        {sessionId && (
                            <Chip on={withChat} onClick={() => edit({ chatId: withChat ? null : sessionId })} disabled={sending}>{t('feedback.add.chat')}</Chip>
                        )}
                        {reported && <Chip on={draft.error} onClick={() => edit({ error: !draft.error })} disabled={sending}>{t('feedback.add.error')}</Chip>}
                        <Chip on={draft.logs} onClick={() => edit({ logs: !draft.logs })} disabled={sending}>{t('feedback.add.logs')}</Chip>
                        <Chip on={draft.system} onClick={() => edit({ system: !draft.system })} disabled={sending}>{t('feedback.add.system')}</Chip>
                    </div>
                    <p className="feedback-quiet">{t('feedback.promise', { host: shown ? new URL(shown.destination).host : 'amd-gaia.ai' })}</p>
                    <p className="feedback-quiet">{t('feedback.kept')}</p>
                    {shown?.key_unread && <p className="feedback-problem" role="status">{t('feedback.keyUnread')}</p>}
                    {attaching && !current && !gatherError && !sending && (
                        <p className="feedback-quiet" role="status"><Loader2 size={13} className="spin" aria-hidden="true" /> {t('feedback.preparing')}</p>
                    )}
                    {parts.map(([label, text, mono]) => (
                        <section key={label} className="feedback-part" aria-label={t.bare(label)}>
                            <h4 className="feedback-label">{t(label)}</h4>
                            <pre className={mono ? 'is-mono' : undefined} dir={mono ? 'ltr' : 'auto'} tabIndex={0}>{text}</pre>
                        </section>
                    ))}
                    {attaching && parts.length > 0 && <p className="feedback-quiet">{t('feedback.exact')}</p>}
                </section>
            </div>

            {/* Outside the scrolling part, so Send and the reason it can't are always in sight. */}
            <div className="feedback-foot">
                {gatherError && !failure && <p className="feedback-problem is-error" role="alert">{t('feedback.previewFailed', { error: gatherError })}</p>}
                {blocked && (
                    <div className="feedback-problem" role="status">
                        <p>{t(blocked === 'local_only' ? 'feedback.blocked.localOnly' : blocked === 'offline' ? 'feedback.blocked.offline' : 'feedback.blocked.internet')}</p>
                        {blocked !== 'internet_off' && (
                            <button type="button" className="feedback-link" onClick={goToPrivacy}>{t('feedback.blocked.settings')}</button>
                        )}
                    </div>
                )}
                {review && !blocked && <p className="feedback-problem" role="status">{t('feedback.look')}</p>}
                {failure && (
                    <div className="feedback-problem is-error" role="alert">
                        <p>{failure.text}</p>
                        {trimmed && (
                            <span className="feedback-ways">
                                <button type="button" className="feedback-link" disabled={!copyMessage} onClick={() => copy(copyMessage)}>
                                    {t(copied === 'copied' ? 'feedback.copied' : copied === 'failed' ? 'feedback.copyFailed' : 'feedback.copy')}
                                </button>
                                {USE_GITHUB.has(failure.status) && (
                                    <a className="feedback-link" href={ISSUES_URL} target="_blank" rel="noopener noreferrer">{t('feedback.github')}</a>
                                )}
                            </span>
                        )}
                    </div>
                )}

                <div className="feedback-actions">
                    <button type="button" className="btn-secondary" onClick={close}>{t(sending ? 'feedback.close' : 'feedback.cancel')}</button>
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
        </>,
    );
}
