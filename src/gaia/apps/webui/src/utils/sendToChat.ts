// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Sending a message into a chat from outside its composer: a window event the
 * chat's view answers. The event names its chat, so a send can never land in
 * another one, and the view reports whether it took the message.
 */

export const SEND_MESSAGE_EVENT = 'gaia:send-message';

export interface SendMessageDetail {
    sessionId: string;
    text: string;
    /** Set by the view that takes the message, before it returns from the event. */
    taken?: boolean;
    done: (ok: boolean, reason?: string) => void;
}

export type SendResult = { ok: true } | { ok: false; reason: string | null };

/** Send *text* into chat *sessionId*; not sent when that chat is not the one on screen, or it refuses. */
export function sendToChat(sessionId: string, text: string): Promise<SendResult> {
    return new Promise((resolve) => {
        const detail: SendMessageDetail = {
            sessionId,
            text,
            done: (ok, reason) => resolve(ok ? { ok: true } : { ok: false, reason: reason ?? null }),
        };
        window.dispatchEvent(new CustomEvent<SendMessageDetail>(SEND_MESSAGE_EVENT, { detail }));
        if (!detail.taken) resolve({ ok: false, reason: null });
    });
}
