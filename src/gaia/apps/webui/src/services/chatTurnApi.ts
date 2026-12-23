// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Controls for a chat's turns and its tool permissions; re-exported from `api`. */

import type {
  ActiveRuns,
  ChatCompacted,
  ChatPerformance,
  ContextFit,
  ContextUsageResult,
  DefaultPermissionMode,
  PermissionMode,
  RetryChoice,
  RetryResult,
  SessionPermissions,
} from '../types';
import type { FollowUpOutcome } from '../utils/messageQueue';
import { apiFetch } from './api';

/** An "always allow" kept for every chat, across restarts, until removed. */
export interface SavedGrant {
  key: string;
  label: string;
  /** When it was saved, in seconds since the epoch. */
  at: number;
}

/** Cancel an active streaming chat session (sets SSE handler cancelled flag). */
export async function cancelStream(sessionId: string): Promise<{ cancelled: boolean }> {
    return apiFetch('POST', '/chat/cancel', { session_id: sessionId });
}

/** Rejects when the running turn could not take the message. */
export async function sendFollowUp(sessionId: string, text: string): Promise<{ delivered: boolean }> {
    return apiFetch('POST', '/chat/followup', { session_id: sessionId, text });
}

/** What the chat's last finished turn did with the messages added to it; rejects (409) while one runs and (404) if the chat was deleted. */
export async function getFollowUpOutcome(sessionId: string): Promise<FollowUpOutcome> {
    return apiFetch('GET', `/chat/followup/${encodeURIComponent(sessionId)}`);
}

export async function getContextUsage(sessionId: string): Promise<ContextUsageResult> {
    return apiFetch('GET', `/chat/context/${encodeURIComponent(sessionId)}`);
}

/** How much history the chat replays, and with `ctxSize`, whether that window holds it. */
export async function getContextFit(sessionId: string, ctxSize?: number): Promise<ContextFit> {
    const query = ctxSize != null ? `?ctx_size=${ctxSize}` : '';
    return apiFetch('GET', `/chat/context-fit/${encodeURIComponent(sessionId)}${query}`);
}

/** Summarize the chat's older turns so its history fits a `ctxSize` window; rejects (409) while it answers. */
export async function compactChat(sessionId: string, ctxSize: number): Promise<ChatCompacted> {
    return apiFetch('POST', `/chat/compact/${encodeURIComponent(sessionId)}`, { ctx_size: ctxSize });
}

export async function getChatPerformance(sessionId: string): Promise<ChatPerformance> {
    return apiFetch('GET', `/chat/performance/${encodeURIComponent(sessionId)}`);
}

export async function retryWith(sessionId: string, messageId: number, model: string): Promise<RetryResult> {
    return apiFetch('POST', '/chat/retry-with', { session_id: sessionId, message_id: messageId, model });
}

export async function chooseRetry(sessionId: string, messageId: number, keep: 'original' | 'retry'): Promise<RetryChoice> {
    return apiFetch('POST', '/chat/retry-with/choose', { session_id: sessionId, message_id: messageId, keep });
}

/** List session ids that currently have a running chat turn (#1580). */
export async function getActiveRuns(): Promise<ActiveRuns> {
    return apiFetch('GET', '/chat/active');
}

/** Answer a tool confirmation: allow once, always allow this call (in this chat or every chat), or deny. */
export async function confirmTool(
    sessionId: string,
    approved: boolean,
    options: { always?: boolean; everywhere?: boolean; changes?: boolean; confirmId?: string } = {},
): Promise<{ status: string; approved: boolean; granted: string | null; everywhere?: boolean }> {
    return apiFetch('POST', '/chat/confirm-tool', {
        session_id: sessionId,
        approved,
        always: options.always ?? false,
        ...(options.always && options.everywhere ? { everywhere: true } : {}),
        ...(options.always && options.changes ? { changes: true } : {}),
        ...(options.confirmId ? { confirm_id: options.confirmId } : {}),
    });
}

/** Answer a pending mid-run `needs_input` question (#2595). The agent
 *  blocks server-side until this call lands, so the run continues once it
 *  resolves. */
export async function respondToInput(
    sessionId: string,
    requestId: string,
    value: string,
): Promise<{ status: string; request_id: string }> {
    return apiFetch('POST', '/chat/user-input', { session_id: sessionId, request_id: requestId, value });
}

export async function getPermissions(sessionId: string): Promise<SessionPermissions> {
    return apiFetch('GET', `/chat/permissions/${encodeURIComponent(sessionId)}`);
}

export async function listAllPermissions(): Promise<{ default_mode: DefaultPermissionMode; sessions: SessionPermissions[]; saved?: SavedGrant[] }> {
    return apiFetch('GET', '/chat/permissions');
}

/** Remove one "always allow" kept for every chat, or all of them when `key` is omitted. `keepalive` lets it finish while the page closes. */
export async function removeSavedGrants(key?: string, options?: { keepalive?: boolean }): Promise<{ saved: SavedGrant[] }> {
    const q = key ? `?key=${encodeURIComponent(key)}` : '';
    return apiFetch('DELETE', `/chat/permissions/saved${q}`, undefined, undefined, undefined, options?.keepalive);
}

/** Set the mode new chats start in (`full_access` and `auto_mode` in the config). */
export async function setDefaultPermissionMode(mode: DefaultPermissionMode): Promise<{ default_mode: DefaultPermissionMode }> {
    return apiFetch('PUT', '/chat/permissions', { mode });
}

export async function setPermissionMode(sessionId: string, mode: PermissionMode): Promise<SessionPermissions> {
    return apiFetch('PUT', `/chat/permissions/${encodeURIComponent(sessionId)}`, { mode });
}

/** Revoke one "always allow" grant, or all of them when `key` is omitted. `keepalive` lets it finish while the page closes. */
export async function revokeGrants(sessionId: string, key?: string, options?: { keepalive?: boolean }): Promise<SessionPermissions> {
    const q = key ? `?key=${encodeURIComponent(key)}` : '';
    return apiFetch('DELETE', `/chat/permissions/${encodeURIComponent(sessionId)}/grants${q}`, undefined, undefined, undefined, options?.keepalive);
}
