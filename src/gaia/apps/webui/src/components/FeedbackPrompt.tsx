// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import { X } from 'lucide-react';
import { useT } from '../i18n/useT';
import * as api from '../services/api';
import { canSendFeedback, feedbackOffer } from '../services/feedbackApi';
import { useChatStore } from '../stores/chatStore';
import { useFeedbackStore } from '../stores/feedbackStore';
import { log } from '../utils/logger';
import { onUnexpected, type UnexpectedError } from '../utils/unexpectedErrors';
import './FeedbackDialog.css';

/** Errors already offered since the app opened. */
const offered = new Set<string>();

async function consider({ key, text, sessionId }: UnexpectedError): Promise<void> {
    if (offered.has(key) || !canSendFeedback()) return;
    const { currentSessionId, draftInternet } = useChatStore.getState();
    const { offerRevision } = useFeedbackStore.getState();
    if (sessionId !== undefined && sessionId !== currentSessionId) return;
    // Only the app knows about a chat that hasn't started.
    if (!currentSessionId && !draftInternet) return;
    try {
        const { enabled, blocked } = await feedbackOffer(currentSessionId);
        if (!enabled || blocked) return;
    } catch (err) {
        // With no backend there is nothing to send feedback through.
        log.ui.warn('Not offering feedback: the backend did not say whether to', err);
        return;
    }
    const store = useFeedbackStore.getState();
    if (store.offerRevision !== offerRevision || currentSessionId !== useChatStore.getState().currentSessionId) return;
    if (offered.has(key) || store.open || store.offer) return;
    offered.add(key);
    useFeedbackStore.setState({ offer: text });
}

/**
 * Offers Send feedback after an unexpected error. It takes no focus, stays clear
 * of the message box, and sends nothing: its button opens the dialog.
 */
export function FeedbackPrompt() {
    const t = useT();
    const offer = useFeedbackStore((s) => s.offer);
    const [failed, setFailed] = useState<string | null>(null);
    const [saving, setSaving] = useState(false);

    useEffect(() => {
        // A chat can be left and revisited while the backend is answering.
        const unsubscribe = useChatStore.subscribe((next, before) => {
            const changedChat = next.currentSessionId !== before.currentSessionId;
            const changedDraft = !next.currentSessionId && next.draftInternet !== before.draftInternet;
            if (changedChat || changedDraft) useFeedbackStore.getState().dismissOffers();
        });
        const stop = onUnexpected((error) => { void consider(error); });
        return () => { stop(); unsubscribe(); };
    }, []);
    useEffect(() => { setFailed(null); }, [offer]);

    if (offer === null) return null;
    const dismiss = () => useFeedbackStore.getState().dismissOffers();
    const never = async () => {
        setSaving(true);
        try {
            await api.updateSettings({ feedback_after_errors: false });
            dismiss();
        } catch (err) {
            if (useFeedbackStore.getState().offer === offer) setFailed(err instanceof Error ? err.message : String(err));
        } finally {
            setSaving(false);
        }
    };
    return (
        <div className="toast toast-dismissible feedback-prompt" role="status">
            <div className="feedback-prompt-body">
                <span>{t('feedback.prompt')}</span>
                {failed && <span className="feedback-prompt-failed">{t('feedback.prompt.neverFailed', { error: failed })}</span>}
                <span className="feedback-ways">
                    <button type="button" className="feedback-link" onClick={() => useFeedbackStore.getState().report(offer, true)}>{t('feedback.open')}</button>
                    <button type="button" className="feedback-link is-quiet" onClick={() => void never()} disabled={saving}>{t('feedback.prompt.never')}</button>
                </span>
            </div>
            <button type="button" className="toast-dismiss" onClick={dismiss} aria-label={t('banner.dismiss')}>
                <X size={14} aria-hidden="true" />
            </button>
        </div>
    );
}
