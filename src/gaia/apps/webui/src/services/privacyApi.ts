// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Settings › Privacy: how long chats are kept, and what local models save of them. */

import type { ChatRetention, ChatRetentionSaved, SavedChats } from '../types/privacy';
import { apiFetch } from './api';

/** Days after which old chats are deleted; 0 keeps every chat. */
export async function getChatRetention(): Promise<ChatRetention> {
    return apiFetch('GET', '/settings/chat-retention');
}

/** Saves the retention days (0 = off) and deletes chats already past it. */
export async function updateChatRetention(days: number): Promise<ChatRetentionSaved> {
    return apiFetch('PUT', '/settings/chat-retention', { days });
}

export async function getSavedChats(): Promise<SavedChats> {
    return apiFetch('GET', '/settings/saved-chats');
}

export async function updateSavedChats(enabled: boolean, maxGb: number): Promise<SavedChats> {
    return apiFetch('PUT', '/settings/saved-chats', { enabled, max_gb: maxGb });
}

/** Deletes every saved file; the chats themselves stay. */
export async function clearSavedChats(): Promise<SavedChats> {
    return apiFetch('DELETE', '/settings/saved-chats');
}
