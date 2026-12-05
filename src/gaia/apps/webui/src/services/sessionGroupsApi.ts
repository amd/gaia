// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Filing chats under named groups in the sidebar. */

import type { Session } from '../types';
import { apiFetch } from './api';

/** File a chat under `group` in the chat list; null takes it out of its group. */
export async function setSessionGroup(id: string, group: string | null): Promise<Session> {
    return apiFetch('PUT', `/sessions/${id}/group`, { group });
}

/** Rename a group of chats; a null `newName` takes every chat out of it. */
export async function renameSessionGroup(name: string, newName: string | null): Promise<{ changed: number }> {
    return apiFetch('PUT', '/session-groups', newName === null ? { name } : { name, new_name: newName });
}
