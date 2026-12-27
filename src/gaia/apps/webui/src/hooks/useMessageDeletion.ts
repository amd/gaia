// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { useT } from '../i18n/useT';
import * as api from '../services/api';
import { useChatStore } from '../stores/chatStore';
import type { Message } from '../types';
import { log } from '../utils/logger';
import { requestErrorParam } from '../utils/requestErrors';
import { useUndoableDelete } from './useUndoableDelete';

interface DeletedMessage {
    message: Message;
    after: number[];
}

// Restore just this row. Reloading the whole chat would also restore other pending deletes.
function restore({ message, after }: DeletedMessage) {
    const { messages, setMessages } = useChatStore.getState();
    if (messages.some((m) => m.id === message.id)) return;
    const next = messages.findIndex((m) => after.includes(m.id));
    const at = next < 0 ? messages.length : next;
    setMessages([...messages.slice(0, at), message, ...messages.slice(at)]);
}

export function useMessageDeletion(sessionId: string, isStale: () => boolean, showError: (error: string) => void) {
    const t = useT();
    const [deletingMsgId, setDeletingMsgId] = useState<number | null>(null);
    // A poll that began before a delete must not put the old server snapshot back on screen.
    const revision = useRef(0);
    const active = useRef(new Set<number>());
    const order = useRef<number[]>([]);
    const exitTimers = useRef(new Set<number>());
    const lastFailure = useRef<{ error: string } | null>(null);
    const hasDeletes = useCallback(() => active.current.size > 0, []);
    const { pending, remove, undo, flush } = useUndoableDelete<DeletedMessage>(
        async (item, keepalive) => {
            const id = item.message.id;
            if (!isStale()) useChatStore.getState().removeMessage(id);
            try {
                await api.deleteMessage(sessionId, id, { keepalive });
            } catch (err) {
                log.chat.error(`Failed to delete message ${id}`, err);
                const error = t('msg.deleteFailed', { error: requestErrorParam(err) });
                lastFailure.current = { error };
                if (!isStale()) {
                    restore(item);
                    showError(error);
                }
                return error;
            } finally {
                active.current.delete(id);
                revision.current++;
            }
        },
    );

    // Closing the chat already commits the delete, so only the animation is dropped.
    useEffect(() => {
        const timers = exitTimers.current;
        return () => {
            timers.forEach((timer) => window.clearTimeout(timer));
            timers.clear();
        };
    }, []);

    const handleDeleteMessage = useCallback((id: number) => {
        const { messages, isStreaming } = useChatStore.getState();
        const at = messages.findIndex((m) => m.id === id);
        if (isStale() || isStreaming || at < 0 || active.current.has(id)) return;
        // Keep the order before the first delete, including rows that might still be restored.
        if (!active.current.size) order.current = messages.map((m) => m.id);
        const original = order.current.indexOf(id);
        const after = original < 0 ? messages.slice(at + 1).map((m) => m.id) : order.current.slice(original + 1);
        active.current.add(id);
        revision.current++;
        setDeletingMsgId(id);
        remove({ message: messages[at], after });
        // Let the exit animation finish unless the user has already undone this deletion.
        const timer = window.setTimeout(() => {
            exitTimers.current.delete(timer);
            if (!isStale() && active.current.has(id)) useChatStore.getState().removeMessage(id);
            setDeletingMsgId((current) => current === id ? null : current);
        }, 250);
        exitTimers.current.add(timer);
    }, [isStale, remove]);

    const undoDeleteMessage = useCallback(() => {
        const item = undo();
        if (!item) return;
        active.current.delete(item.message.id);
        setDeletingMsgId(null);
        if (!isStale()) restore(item);
    }, [isStale, undo]);

    const flushMessageDelete = useCallback(async () => {
        // Another delete can start and finish before the first response comes back.
        const before = lastFailure.current;
        do {
            const error = await flush();
            if (error) return error;
            if (lastFailure.current !== before) return lastFailure.current?.error;
        } while (hasDeletes());
    }, [flush, hasDeletes]);

    return {
        deletedMessage: pending, deletingMsgId, handleDeleteMessage, undoDeleteMessage,
        flushMessageDelete, hasDeletes, revision, lastFailure,
    };
}
