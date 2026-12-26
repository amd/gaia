// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useMemo, useRef } from 'react';
import { useChatStore } from '../stores/chatStore';
import { useNotificationStore, selectSessionPermissionPrompt } from '../stores/notificationStore';
import type { Message } from '../types';

/** When the running turn started, and how long it has waited on the user. */
export function useTurnTiming(sessionId: string, messages: Message[], isStreaming: boolean) {
    const awaitingUser = useChatStore((s) => s.awaitingUser);
    const sentAt = useChatStore((s) => s.turnStarts[sessionId]);
    // Sent from this window, else (after a reload) when its message was saved.
    const turnStartedAt = useMemo(() => {
        const asked = [...messages].reverse().find((m) => m.role === 'user');
        const askedAt = asked ? Date.parse(asked.created_at) : NaN;
        const known = [sentAt, Number.isFinite(askedAt) ? askedAt : undefined].filter((at): at is number => at != null);
        return known.length ? Math.max(...known) : undefined;
    }, [messages, sentAt]);
    // Other events can arrive while a question waits; it still waits on the user.
    const hasLiveQuestion = useChatStore((s) => Object.values(s.liveQuestions).some((q) => q.sessionId === sessionId));
    // An unanswered prompt means GAIA is waiting on the user, whatever event arrived last.
    const hasOpenPrompt = useNotificationStore((s) => selectSessionPermissionPrompt(sessionId)(s) !== null);
    const waitingOnUser = isStreaming && (awaitingUser || hasLiveQuestion || hasOpenPrompt);
    /** How long this turn has waited for the user, which is no part of how long the job took. */
    const waitedMsRef = useRef(0);
    useEffect(() => {
        if (!waitingOnUser) return;
        const from = Date.now();
        return () => { waitedMsRef.current += Date.now() - from; };
    }, [waitingOnUser]);
    return { turnStartedAt, waitingOnUser, waitedMsRef };
}
