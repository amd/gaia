// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useRef, useState } from 'react';
import { useT } from '../i18n/useT';
import * as api from '../services/api';
import { useChatStore } from '../stores/chatStore';
import type { Message } from '../types';
import { log } from '../utils/logger';
import { requestErrorParam } from '../utils/requestErrors';
import { useUndoableDelete } from './useUndoableDelete';

/** The row's leaving animation. */
const LEAVE_MS = 250;

/** A message just deleted, with the ids that were below it, so Undo puts it back in place. */
interface DeletedMessage {
    message: Message;
    after: number[];
}

/** Deleting one message of the open chat, with Undo. */
export function useMessageDelete(sessionId: string, showError: (words: string) => void) {
    const t = useT();
    const setMessages = useChatStore((s) => s.setMessages);
    const removeMessage = useChatStore((s) => s.removeMessage);
    const [deletingMsgId, setDeletingMsgId] = useState<number | null>(null);

    const putBack = useCallback(({ message, after }: DeletedMessage) => {
        const shown = useChatStore.getState().messages;
        if (shown.some((m) => m.id === message.id)) return;
        const next = shown.findIndex((m) => after.includes(m.id));
        const at = next < 0 ? shown.length : next;
        setMessages([...shown.slice(0, at), message, ...shown.slice(at)]);
    }, [setMessages]);

    const { pending, gone, remove, undo, flush } = useUndoableDelete<DeletedMessage>(
        async ({ message }, keepalive) => {
            log.chat.info(`Deleting message ${message.id} from session=${sessionId}`);
            removeMessage(message.id);
            await api.deleteMessage(sessionId, message.id, { keepalive });
        },
        (err, deleted, viewOpen) => {
            log.chat.error(`Failed to delete message ${deleted.message.id}`, err);
            const words = t('msg.deleteFailed', { error: requestErrorParam(err) });
            if (viewOpen) {
                putBack(deleted);
                showError(words);
            }
            return words;
        },
    );
    const pendingRef = useRef(pending);
    pendingRef.current = pending;
    const goneRef = useRef(gone);
    goneRef.current = gone;
    const deletesUnsettledRef = useRef(false);
    deletesUnsettledRef.current = gone.length > 0;

    /** The server still has a message waiting on its Undo, so every read of the chat leaves it out. */
    const showServerMessages = useCallback((messages: Message[]) => {
        setMessages(messages.filter((m) => !goneRef.current.some((d) => d.message.id === m.id)));
    }, [setMessages]);

    const deleteMessage = useCallback((messageId: number) => {
        const { messages: shown, isStreaming } = useChatStore.getState();
        const at = shown.findIndex((m) => m.id === messageId);
        if (isStreaming || at < 0) return;
        setDeletingMsgId(messageId);
        remove({ message: shown[at], after: shown.slice(at + 1).map((m) => m.id) });
        // Animate first, then remove, unless Undo came sooner.
        setTimeout(() => {
            if (pendingRef.current?.message.id === messageId) removeMessage(messageId);
            setDeletingMsgId((id) => (id === messageId ? null : id));
        }, LEAVE_MS);
    }, [remove, removeMessage]);

    const undoDeleteMessage = useCallback(() => {
        const deleted = undo();
        setDeletingMsgId(null);
        if (deleted) putBack(deleted);
    }, [undo, putBack]);

    return { deletedMessage: pending, deletingMsgId, deleteMessage, undoDeleteMessage, flushMessageDelete: flush, deletesUnsettledRef, showServerMessages };
}
