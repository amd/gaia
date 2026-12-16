// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Tool permission types (GET /api/chat/permissions), split out of index.ts to keep it under the size cap. */

export type PermissionMode = 'ask' | 'auto' | 'workspace' | 'full_access';

/** What a new chat can start in: Workspace covers a chat's own folders, so it is set per chat. */
export type DefaultPermissionMode = Exclude<PermissionMode, 'workspace'>;

/** Why commands still ask in Workspace mode: this PC has no sandbox to run them in. */
export type CommandsAskReason = 'unsupported_os' | 'not_installed' | 'blocked' | 'no_toolhost';

export interface SessionPermissions {
    session_id: string;
    mode: PermissionMode;
    grants: Array<{ key: string; label: string }>;
    /** Workspace mode only: the chat's folders it covers. */
    workspace_folders?: string[];
    /** Workspace mode only: why commands still ask; null when they run sandboxed. */
    commands_ask?: CommandsAskReason | null;
}