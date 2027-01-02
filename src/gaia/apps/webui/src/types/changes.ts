// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** File changes a turn made, as the agent's snapshot store reports them (#5225). */

export type FileChangeKind = 'edited' | 'created' | 'deleted';

export interface TurnFileChange {
    path: string;
    change: FileChangeKind;
    tool: string | null;
    /** Offered only if a mid-turn re-read changed this file's undo baseline. */
    turn_start?: 'restore' | 'remove' | null;
}

/** Work that may have changed files without GAIA keeping a copy. */
export interface UntrackedWork {
    kind: string;
    /** A command line, a script path, or a one-line description of a snippet. */
    detail: string;
    /** Files GAIA saw it change, when it looked. */
    paths: string[];
    /** Always true in a listing; work known not to write files is left out. */
    may_write?: boolean;
    /** The call ended without saying whether it happened. */
    uncertain?: boolean | null;
}

export interface TurnChanges {
    turn_id: string;
    session_id: string;
    message_id: number | null;
    started_at: string;
    finished_at: string | null;
    restored_at: string | null;
    files: TurnFileChange[];
    untracked: UntrackedWork[];
    incomplete: boolean;
    /** A server-matched spelling of a path from this answer only. */
    aliases?: Record<string, string>;
}

export interface FileDiff {
    path: string;
    change: FileChangeKind;
    unified: string;
    binary: boolean;
    /** Too large to read for a diff. */
    too_large: boolean;
    truncated: boolean;
    before_size: number;
    after_size: number;
}

export interface UndoResult {
    turn_id: string;
    restored: string[];
    removed: string[];
    kept_folders: string[];
    /** Saved versions the undo did not put back. */
    kept_copies?: string[];
    untracked: UntrackedWork[];
    incomplete: boolean;
}

export interface UndoSettings {
    retention_days: number;
    max_mb: number;
    used_bytes: number;
    turns: number;
    path: string;
}
