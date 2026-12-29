// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { AlertCircle, ChevronDown, Clock, CornerDownRight, Image as ImageIcon, Layers, Paperclip, Pencil, RotateCw, X } from 'lucide-react';
import { splitAttachmentLinks } from '../utils/markdown';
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
    /** A private chat: its queue isn't saved, so closing the window loses it. */
    windowOnly?: boolean;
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

/** Show filenames without exposing the upload markdown. Leave the send/edit payload intact. */
function preview(content: string) {
    const { text, links } = splitAttachmentLinks(content);
    if (links.length) return {
        text,
        files: links.map((l) => ({ name: l.name, image: l.markdown.startsWith('!') })),
    };
    // Older messages can also have an uploaded picture inline.
    const inline = splitUploadedImages(content);
    return { text: inline.text, files: inline.images.map((img) => ({ name: img.name, image: true })) };
}

function QueuedFiles({ files }: Pick<ReturnType<typeof preview>, 'files'>) {
    const t = useT();
    if (!files.length) return null;
    const names = files.map((file, i) => {
        const Icon = file.image ? ImageIcon : Paperclip;
        return (
            <span key={i} className="queued-message-chip" title={file.name}>
                <Icon size={11} aria-hidden="true" />
                <span className="queued-message-chip-name" dir="auto">{file.name}</span>
            </span>
        );
    });
    if (names.length <= 2) return <>{names}</>;
    return (
        <details className="queued-files">
            <summary>{t.plural('chg.files', names.length)}</summary>
            <div>{names}</div>
        </details>
    );
}

type RowProps = Omit<QueuedMessagesProps, 'items' | 'windowOnly'> & { item: QueuedMessage; position?: number };

function QueueRow({ item, position, onRemove, onEdit, onSteer, onRetry, replying = true, busyRetry = false, starting = false }: RowProps) {
    const t = useT();
    const { text, files } = useMemo(() => preview(item.text), [item.text]);
    const label = text || files.map((f) => f.name).join(', ');
    return (
        <li className={`queued-message is-${item.state}`}>
            {position
                ? <span className="queued-position" aria-hidden="true">{position}</span>
                : item.state === 'failed'
                    ? <AlertCircle size={12} aria-hidden="true" />
                    : item.state === 'queued'
                        ? <Clock size={12} aria-hidden="true" />
                        : <CornerDownRight size={12} aria-hidden="true" />}
            {text && <span className="queued-message-text" dir="auto" title={label}>{text}</span>}
            <QueuedFiles files={files} />
            {!position && (
                <span className="queued-message-state" title={item.state === 'failed' ? notSentText(item.error, t) : undefined}>
                    {item.state === 'failed'
                        ? notSentText(item.error, t)
                        : item.state === 'queued'
                            ? (replying && item.note ? t(item.note) : '') || queuedLabel(replying, busyRetry, t, starting)
                            : t(STATE_LABEL[item.state as keyof typeof STATE_LABEL])}
                </span>
            )}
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
}

/** Fold only messages waiting for the same thing. Failures and distinct states stay in view. */
export function QueuedMessages({ items, windowOnly, ...props }: QueuedMessagesProps) {
    const t = useT();
    const shown = items.filter((m) => m.state !== 'starting');
    const firstFailure = shown.find((m) => m.state === 'failed')?.id;
    const list = useRef<HTMLUListElement>(null);
    const toggle = useRef<HTMLButtonElement>(null);
    const id = useId();
    const [open, setOpen] = useState(false);
    const first = shown[0]?.text;
    const stacked = shown.length > 2 && shown.every((m) => m.state === 'queued' && !(props.replying !== false && m.note));
    const summary = useMemo(() => stacked && first ? preview(first) : null, [first, stacked]);
    useLayoutEffect(() => {
        if (!stacked) setOpen(false);
    }, [stacked]);
    // Reveal a failure in this list only. The conversation may be scrolled back.
    useLayoutEffect(() => {
        const el = list.current;
        if (!el || firstFailure === undefined) return;
        // offsetTop is relative to the positioned list and ignores entrance transforms.
        const failure = el.querySelector<HTMLElement>('.is-failed');
        if (failure) el.scrollTop = failure.offsetTop;
    }, [firstFailure]);
    if (!shown.length) return null;
    const waiting = props.replying !== false ? t('queue.afterReply') : queuedLabel(false, !!props.busyRetry, t, props.starting);
    return (
        <div className={stacked ? 'queue-tray' : undefined} onKeyDown={(event) => {
            if (event.key !== 'Escape' || !stacked || !open) return;
            event.preventDefault();
            event.stopPropagation();
            setOpen(false);
            toggle.current?.focus();
        }}>
            {stacked && (
                <button ref={toggle} type="button" className="queue-tray-toggle" aria-expanded={open} title={waiting}
                    aria-controls={open ? id : undefined} onClick={() => setOpen(!open)}>
                    <Layers size={15} aria-hidden="true" />
                    <span className="queue-tray-count" aria-live="polite" title={t('queue.count', { n: shown.length })}>
                        <span key={shown.length}>{t.bare('queue.count', { n: shown.length })}</span>
                    </span>
                    {open
                        ? <span className="queue-tray-preview">{waiting}</span>
                        : <bdi className="queue-tray-preview">{summary && (summary.text || summary.files[0]?.name)}</bdi>}
                    <ChevronDown size={14} aria-hidden="true" />
                </button>
            )}
            {(!stacked || open) && (
                <ul id={id} ref={list} className="queued-messages" aria-label={t('queue.listAria')} aria-live="polite">
                    {shown.map((item, index) => (
                        <QueueRow key={item.id} item={item} position={stacked ? index + 1 : undefined} {...props}
                            onEdit={props.onEdit && ((messageId) => {
                                setOpen(false);
                                props.onEdit?.(messageId);
                            })} />
                    ))}
                </ul>
            )}
            {windowOnly && <p className="queue-window-only">{t('queue.windowOnly')}</p>}
        </div>
    );
}
