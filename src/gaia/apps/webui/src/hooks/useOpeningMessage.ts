// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState, type MutableRefObject } from 'react';
import { useChatStore, type PendingPrompt } from '../stores/chatStore';
import type { Message } from '../types';
import { mayBeStarting } from '../services/statusPoll';
import { log } from '../utils/logger';
import { enqueueFirst, item } from '../utils/messageQueue';
import { browserOpening, chatDraftKey, readDraft, writeSavedDraft } from '../utils/savedDraft';

/** A new chat's first message, drawn before it is sent; the sent copy keeps its key, so nothing redraws. */
const OPENING_MESSAGE_ID = -2;
const OPENING_KEY = 'opening';

function withOpening(messages: Message[], text: string | null | undefined, sessionId: string): Message[] {
    if (!text || messages.some((m) => m.role === 'user' && m.content.trim() === text)) return messages;
    return [...messages, {
        id: OPENING_MESSAGE_ID, session_id: sessionId, role: 'user', content: text, created_at: '', rag_sources: null,
    }];
}

export interface BrowserOpening {
    current: () => boolean;
    begin: () => void;
}

interface OpeningOptions {
    sessionId: string;
    pendingPrompt: PendingPrompt | null;
    messages: Message[];
    messageCount: number;
    isLoadingMessages: boolean;
    initializing: boolean;
    mountedRef: MutableRefObject<boolean>;
    send: MutableRefObject<(text: string, options: { opening: true; browser?: BrowserOpening; voice?: boolean }) => Promise<boolean>>;
    /** Puts a first message the chat didn't send back in its box. */
    keep: (text: string) => void;
    /** Remove just the submitted part after asynchronous checks. */
    consumeOpening: () => void;
    /** Restore a refused first message to a private chat in this window only. */
    isPrivate: boolean | undefined;
}

/**
 * Sends a prompt queued before the view mounted (a new chat's first message, or
 * "Ask GAIA" from the file browser), and draws it from the first frame.
 */
export function useOpeningMessage({
    sessionId, pendingPrompt, messages, messageCount, isLoadingMessages, initializing, mountedRef, send, keep, consumeOpening, isPrivate,
}: OpeningOptions) {
    // Left pendingPrompt, not yet sent.
    const openingRef = useRef(false);
    const keepRef = useRef(keep);
    keepRef.current = keep;
    const privateRef = useRef(isPrivate);
    privateRef.current = isPrivate;
    const [openingText, setOpeningText] = useState<string | null>(null);
    useEffect(() => {
        const pending = pendingPrompt?.text;
        // Queued items contain text only. Keep a spoken opening intact so
        // its first reply still plays when the model is ready.
        if (pending && initializing && !pendingPrompt.sending && !pendingPrompt.browser && !pendingPrompt.voice) {
            // The chat's queue is saved, so the message outlives a reload, and can be edited or removed.
            const store = useChatStore.getState();
            store.setPendingPrompt(null);
            store.updateQueue(pendingPrompt.sessionId, (q) => enqueueFirst(q, pending));
            return;
        }
        // Wait for the history load, or it would replace the message just sent.
        if (!pending || pendingPrompt.sending || useChatStore.getState().isLoadingMessages || initializing) return;
        // Marked, not cleared, so New chat in the tick before the send can still take it back.
        const handed = { ...pendingPrompt, sending: true };
        useChatStore.getState().setPendingPrompt(handed);
        openingRef.current = true;
        if (!handed.browser) setOpeningText(pending.trim());
        // A timer, not rAF: rAF never fires while the window is hidden, and
        // marking the prompt re-runs this effect, so no cleanup may cancel it.
        setTimeout(() => {
            openingRef.current = false;
            const store = useChatStore.getState();
            if (store.pendingPrompt !== handed) {
                if (mountedRef.current) setOpeningText(null);
                return;
            }
            if (!mountedRef.current || (handed.voice && mayBeStarting(store))) {
                // Left the chat or the model restarted just before sending.
                store.setPendingPrompt(pendingPrompt);
                return;
            }
            let began = !handed.browser;
            if (began) store.setPendingPrompt(null);
            const browser: BrowserOpening = {
                // Switching away and back can keep the very same component mounted.
                current: () => mountedRef.current && useChatStore.getState().pendingPrompt === handed,
                begin: () => {
                    began = true;
                    consumeOpening();
                    setOpeningText(pending.trim());
                    store.setPendingPrompt(null);
                },
            };
            // Refused before it went out (GAIA still starting, its model missing): the text is never dropped.
            const unsent = () => {
                if (!began) {
                    // The saved draft still owns the complete request.
                    if (useChatStore.getState().pendingPrompt === handed) store.setPendingPrompt(null);
                    return;
                }
                const text = [handed.text, ...(handed.followUps ?? [])].join('\n\n');
                if (mountedRef.current) {
                    if (handed.memoryOnly) writeSavedDraft(chatDraftKey(handed.sessionId), text, true);
                    keepRef.current(text);
                    return;
                }
                // Closed meanwhile: it waits in that chat's box and never goes out without Send.
                const session = useChatStore.getState().sessions.find((s) => s.id === handed.sessionId);
                if (!session) return; // The chat was deleted while the send was pending.
                const key = chatDraftKey(handed.sessionId);
                const current = readDraft(key);
                const restored = current.trim() ? `${text}\n\n${current}` : text;
                if (!writeSavedDraft(key, restored, privateRef.current || session.private || handed.memoryOnly)) {
                    log.chat.error(`The first message of chat ${handed.sessionId} was not sent and could not be saved as its draft`);
                }
            };
            void send.current(pending, { opening: true, ...(handed.voice && { voice: true }), ...(handed.browser && { browser }) })
                .then((sent) => {
                    if (!sent) return unsent();
                    const replies = handed.followUps;
                    if (replies?.length) {
                        store.updateQueue(handed.sessionId, (q) => [...replies.map((text) => item(text, 'queued')), ...q]);
                    }
                }, (err) => {
                    log.chat.error(`The first message of chat ${handed.sessionId} could not be sent`, err);
                    unsent();
                })
                .finally(() => { if (mountedRef.current) setOpeningText(null); });
        }, 0);
    }, [pendingPrompt, isLoadingMessages, initializing]);

    // A new chat's first message shows from the first frame, with no history to wait for.
    const openingShown = (!initializing || pendingPrompt?.browser || pendingPrompt?.voice) && messageCount === 0
        ? browserOpening(pendingPrompt) || pendingPrompt?.text.trim() || openingText
        : null;
    const openedTextRef = useRef<string | null>(null);
    if (openingShown && !openedTextRef.current) openedTextRef.current = openingShown;
    const openedMessage = openedTextRef.current
        ? messages.find((m) => m.role === 'user' && m.content.trim() === openedTextRef.current)
        : undefined;

    return {
        openingRef,
        openingShown,
        rows: withOpening(messages, openingShown, sessionId),
        isUnsent: (msg: Message) => msg.id === OPENING_MESSAGE_ID,
        openingKey: (msg: Message) => (msg.id === OPENING_MESSAGE_ID || msg === openedMessage ? OPENING_KEY : undefined),
    };
}
