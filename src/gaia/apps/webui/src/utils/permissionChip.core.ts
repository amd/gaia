// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * What the permission chip shows. A chat's saved mode is unknown until it is
 * read, and "Ask" shown early would promise a question that may never come.
 * No DOM, so the phone derives the same states.
 */

import type { MessageKey } from '../i18n/registry';
import type { CommandsAskReason, PermissionMode, SessionPermissions } from '../types';

export type PermissionChipState = 'checking' | 'unknown' | 'ask' | 'auto' | 'workspace' | 'full_access';

export interface PermissionChipView {
    state: PermissionChipState;
    /** The chip's visible label key. */
    labelKey: 'perm.checking' | 'perm.unknown' | 'env.ask' | 'env.auto' | 'perm.workspace' | 'perm.full';
    /** Full access (lasting) and a failed read use the warning icon and tone. */
    warning: boolean;
    /** The mode is not known yet, so the accessible label names the state, not a mode. */
    unread: boolean;
    /** The mode named in the accessible label once it is known. */
    modeKey: 'perm.fullLower' | 'perm.autoLower' | 'perm.workspaceLower' | 'perm.askLower';
}

/** `mode` is null while the saved mode is unread; `error` is set when that read failed. */
export function permissionChipView(mode: PermissionMode | null, error: boolean): PermissionChipView {
    const full = mode === 'full_access';
    const auto = mode === 'auto';
    const workspace = mode === 'workspace';
    const unread = mode === null;
    const state: PermissionChipState = full ? 'full_access' : auto ? 'auto' : workspace ? 'workspace' : unread ? (error ? 'unknown' : 'checking') : 'ask';
    const labelKey = full ? 'perm.full' : auto ? 'env.auto' : workspace ? 'perm.workspace' : unread ? (error ? 'perm.unknown' : 'perm.checking') : 'env.ask';
    const modeKey = full ? 'perm.fullLower' : auto ? 'perm.autoLower' : workspace ? 'perm.workspaceLower' : 'perm.askLower';
    return { state, labelKey, warning: full || (unread && error), unread, modeKey };
}

/** Why commands still ask in Workspace mode, in the person's words (the PC's COMMANDS_ASK). */
export const COMMANDS_ASK: Record<CommandsAskReason, MessageKey> = {
    unsupported_os: 'perm.commandsAsk.unsupportedOs',
    not_installed: 'perm.commandsAsk.notInstalled',
    blocked: 'perm.commandsAsk.blocked',
};

/** The note a Workspace chat shows when its commands still ask; null when they don't. */
export function commandsAskNote(p: Pick<SessionPermissions, 'mode' | 'commands_ask'>): MessageKey | null {
    return p.mode === 'workspace' && p.commands_ask ? COMMANDS_ASK[p.commands_ask] ?? null : null;
}
