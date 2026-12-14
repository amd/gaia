// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { AlertCircle, Clock, CornerDownRight, Image as ImageIcon, RotateCw, X } from 'lucide-react';
import type { QueueError, QueuedMessage } from '../utils/messageQueue';
import { isolate, type MessageKey } from '../i18n/registry';
import { useT, type Translate } from '../i18n/useT';
import { splitUploadedImages } from '../utils/messageImages';
import { AnimatedRows } from './motion';
import './QueuedMessages.css';

const STATE_LABEL: Record<'sending' | 'delivered' | 'queued', MessageKey> = {
    sending: 'queue.sending',
    delivered: 'queue.delivered',
    queued: 'queue.queued',
};

interface QueuedMessagesProps {
    items: QueuedMessage[];
    onRemove: (id: number) => void;
    /** Hand a queued message to the running reply instead; absent when no reply can take one. */
    onSteer?: (id: number) => void;
    /** Put a message that failed to send back in line. */
    onRetry: (id: number) => void;
    /** A reply is running in this chat, so queued messages wait for it. */
    replying?: boolean;
    /** The chat refused the last try as busy, so the queue waits and tries again. */
    busyRetry?: boolean;
}

/** What a queued message is waiting on: this reply, a busy chat, or nothing. */
export function queuedLabel(replying: boolean, busyRetry: boolean, t: Translate): string {
    if (replying) return t(STATE_LABEL.queued);
    return t(busyRetry ? 'queue.busy' : 'queue.next');
}

/** The raw error under GAIA's own reason, shown as written on its own line. */
function errorDetail(error: QueueError | undefined): string | undefined {
    return error && typeof error !== 'string' ? error.detail : undefined;
}

/** "Not sent." and why, as one line, with GAIA's own reasons in the chosen language. */
export function notSentText(error: QueueError | undefined, t: Translate): string {
    if (!error) return t('queue.notSentBare');
    return t.compose((say) => say('queue.notSent', {
        error: typeof error === 'string' ? error : say(error.key, error.params),
    }));
}

/** Messages typed while GAIA answers, above the composer, oldest first. */
export function QueuedMessages({ items, onRemove, onSteer, onRetry, replying = true, busyRetry = false }: QueuedMessagesProps) {
    const t = useT();
    // A message going out right now already shows in the chat.
    const shown = items.filter((m) => m.state !== 'starting');
    return (
        <AnimatedRows
            as="ul"
            rowAs="li"
            kind="height"
            className="queued-messages"
            containerProps={{ 'aria-label': t('queue.listAria'), 'aria-live': 'polite' }}
            items={shown}
            getKey={(item) => item.id}
            render={(item) => {
                const detail = item.state === 'failed' ? errorDetail(item.error) : undefined;
                const notSent = item.state === 'failed' ? notSentText(item.error, t) : undefined;
                const { text, images } = splitUploadedImages(item.text);
                const label = text || images.map((img) => img.name).join(', ');
                return (
                <div className={`queued-message is-${item.state}`}>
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
                    <span className="queued-message-state" title={notSent ? [notSent, detail && isolate(detail, 'ltr')].filter(Boolean).join('\n') : undefined}>
                        {item.state === 'failed'
                            ? <>{notSent}{detail && <bdi dir="ltr" className="queued-message-detail">{detail}</bdi>}</>
                            : item.state === 'queued'
                                ? (replying && item.note ? t(item.note) : '') || queuedLabel(replying, busyRetry, t)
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
                </div>
                );
            }}
        />
    );
}
