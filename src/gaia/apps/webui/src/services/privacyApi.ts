// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Settings › Safety and privacy: how long chats are kept. */

import type { ChatRetention, ChatRetentionSaved } from '../types/privacy';
import { apiFetch } from './api';

/** Days after which old chats are deleted; 0 keeps every chat. */
export async function getChatRetention(): Promise<ChatRetention> {
    return apiFetch('GET', '/settings/chat-retention');
}

/** Saves the retention days (0 = off) and deletes chats already past it. */
export async function updateChatRetention(days: number): Promise<ChatRetentionSaved> {
    return apiFetch('PUT', '/settings/chat-retention', { days });
}
