// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { Session } from '../types';

/** A delayed completion is evidence of a turn's outcome, not a new
 * privacy choice. Leave the chat's settings and files to the list poll. */
export function turnOutcome({ last_run_status, unread }: Session) {
    return { last_run_status, unread };
}

/** Compare two server snapshots in order, without building a string of every
 * title and file ID on every poll. */
export function sameChatList(previous: readonly Session[], next: readonly Session[]): boolean {
    if (previous.length !== next.length) return false;
    for (let i = 0; i < next.length; i++) {
        const a = previous[i], b = next[i];
        if (a.id !== b.id || a.updated_at !== b.updated_at || a.title !== b.title ||
            a.icon !== b.icon || a.icon_hue !== b.icon_hue || a.icon_is_custom !== b.icon_is_custom ||
            a.inference_remote !== b.inference_remote || a.inference_provider !== b.inference_provider ||
            a.inference_description !== b.inference_description || a.effective_model !== b.effective_model ||
            a.unread !== b.unread || a.pinned !== b.pinned || a.last_run_status !== b.last_run_status ||
            a.kind !== b.kind || a.private !== b.private || a.message_count !== b.message_count ||
            a.document_ids?.length !== b.document_ids?.length) return false;
        for (let j = 0; j < (a.document_ids?.length ?? 0); j++) {
            if (a.document_ids[j] !== b.document_ids[j]) return false;
        }
    }
    return true;
}
