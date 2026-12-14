// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useChatStore } from '../stores/chatStore';
import { holdUndo } from '../stores/undoStore';
import * as messageQueue from './messageQueue';

/** Takes a queued message out of its chat's line and offers Undo for 5 s; it is out of the line meanwhile, so nothing sends it. */
export function removeQueuedWithUndo(chat: string, id: number): void {
    const at = (useChatStore.getState().messageQueues[chat] ?? []).findIndex((m) => m.id === id);
    if (at < 0) return;
    const gone = useChatStore.getState().messageQueues[chat][at];
    useChatStore.getState().updateQueue(chat, (q) => messageQueue.remove(q, id));
    holdUndo({
        message: { key: 'undo.queuedRemoved' },
        onUndo: () => {
            const { sessions, updateQueue } = useChatStore.getState();
            if (sessions.some((s) => s.id === chat)) updateQueue(chat, (q) => messageQueue.putBack(q, gone, at));
        },
    });
}
