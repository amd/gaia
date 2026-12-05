// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useChatStore } from '../stores/chatStore';
import { cleanupAbandonedDraft } from './sessionCleanup';

/** Open another chat from inside the one on screen. */
export function openChat(id: string): void {
    const { currentSessionId, setCurrentSession, setMessages } = useChatStore.getState();
    if (id === currentSessionId) return;
    void cleanupAbandonedDraft(currentSessionId);
    setCurrentSession(id);
    setMessages([]);
}
