// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Settings › Privacy: how long chats are kept. */

/** `GET /api/settings/chat-retention`: chats older than `days` are deleted; 0 keeps everything. */
export interface ChatRetention {
    days: number;
}

/** `GET /api/settings/saved-chats`: what local models keep on disk of each chat, and the space it takes. */
export interface SavedChats {
    enabled: boolean;
    max_gb: number;
    chats: number;
    bytes: number;
}

/** `PUT /api/settings/chat-retention`: the saved value and how many chats it deleted right away. */
export interface ChatRetentionSaved extends ChatRetention {
    deleted: number;
}
