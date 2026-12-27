// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { AlertCircle, Clock, CornerDownRight, Image as ImageIcon, Pencil, RotateCw, X } from 'lucide-react';
import type { QueueError, QueuedMessage } from '../utils/messageQueue';
import type { MessageKey } from '../i18n/registry';
import { useT, type Translate } from '../i18n/useT';
import { splitUploadedImages } from '../utils/messageImages';
import './QueuedMessages.css';

const STATE_LABEL: Record<'sending' | 'delivered' | 'queued', MessageKey> = {
    sending: 'queue.sending',
    delivered: 'queue.delivered',
    queued: 'queue.queued',
};

interface QueuedMessagesProps {
    items: QueuedMessage[];
    onRemove: (id: number) => void;
    /** Take a waiting message out of the line and back into the message box. */
    onEdit?: (id: number) => void;
    /** Hand a queued message to the running reply instead; absent when no reply can take one. */
    onSteer?: (id: number) => void;
    /** Put a message that failed to send back in line. */
    onRetry: (id: number) => void;
    /** A reply is running in this chat, so queued messages wait for it. */
    replying?: boolean;
    /** The chat refused the last try as busy, so the queue waits and tries again. */
    busyRetry?: boolean;
    /** GAIA is not up yet, so nothing goes out until it is. */
    starting?: boolean;
}

/** What a queued message is waiting on: this reply, a busy chat, or nothing. */
export function queuedLabel(replying: boolean, busyRetry: boolean, t: Translate, starting = false): string {
    if (replying) return t(STATE_LABEL.queued);
    if (starting) return t('queue.starting');
    return t(busyRetry ? 'queue.busy' : 'queue.next');
}

/** "Not sent." and why, as one line, with GAIA's own reasons in the chosen language. */
export function notSentText(error: QueueError | undefined, t: Translate): string {
    if (!error) return t('queue.notSentBare');
    return t.compose((say) => say('queue.notSent', {
        error: typeof error === 'string' ? error : say(error.key, error.params),
    }));
}

/** Messages typed while GAIA answers, above the composer, oldest first. */
export function QueuedMessages({ items, onRemove, onEdit, onSteer, onRetry, replying = true, busyRetry = false, starting = false }: QueuedMessagesProps) {
    const t = useT();
    // A message going out right now already shows in the chat.
    const shown = items.filter((m) => m.state !== 'starting');
    if (shown.length === 0) return null;
    return (
        <ul className="queued-messages" aria-label={t('queue.listAria')} aria-live="polite">
            {shown.map((item) => {
                const { text, images } = splitUploadedImages(item.text);
                const label = text || images.map((img) => img.name).join(', ');
                return (
                <li key={item.id} className={`queued-message is-${item.state}`}>
                    {item.state === 'failed'
                        ? <AlertCircle size={12} aria-hidden="true" />
                        : item.state === 'queued'
                            ? <Clock size={12} aria-hidden="true" />
                            : <CornerDownRight size={12} aria-hidden="true" />}
                    <span className="queued-message-text" dir="auto" title={label}>{text}</span>
                    {images.map((img) => (
                        <span key={img.src} className="queued-message-chip" title={img.name}>
                            <ImageIcon size={11} aria-hidden="true" />
                            <span className="queued-message-chip-name" dir="auto">{img.name}</span>
                        </span>
                    ))}
                    <span className="queued-message-state" title={item.state === 'failed' ? notSentText(item.error, t) : undefined}>
                        {item.state === 'failed'
                            ? notSentText(item.error, t)
                            : item.state === 'queued'
                                ? (replying && item.note ? t(item.note) : '') || queuedLabel(replying, busyRetry, t, starting)
                                : t(STATE_LABEL[item.state as keyof typeof STATE_LABEL])}
                    </span>
                    {item.state === 'failed' && (
                        <button
                            type="button"
                            className="queued-message-steer"
                            onClick={() => onRetry(item.id)}
                            aria-label={t('queue.sendAgainAria', { text: label })}
                        >
                            <RotateCw size={11} aria-hidden="true" /> {t('queue.sendAgain')}
                        </button>
                    )}
                    {item.state === 'queued' && onSteer && (
                        <button
                            type="button"
                            className="queued-message-steer"
                            onClick={() => onSteer(item.id)}
                            title={t('queue.steerTitle')}
                        >
                            {t('queue.steer')}
                        </button>
                    )}
                    {onEdit && (item.state === 'queued' || item.state === 'failed') && (
                        <button
                            type="button"
                            className="queued-message-steer"
                            onClick={() => onEdit(item.id)}
                            aria-label={t('queue.editAria', { text: label })}
                            title={t('queue.editTitle')}
                        >
                            <Pencil size={11} aria-hidden="true" /> {t('queue.edit')}
                        </button>
                    )}
                    {(item.state === 'queued' || item.state === 'failed') && (
                        <button
                            type="button"
                            className="queued-message-remove"
                            onClick={() => onRemove(item.id)}
                            aria-label={t('queue.removeAria', { text: label })}
                            title={t('queue.remove')}
                        >
                            <X size={12} />
                        </button>
                    )}
                </li>
                );
            })}
        </ul>
    );
}
