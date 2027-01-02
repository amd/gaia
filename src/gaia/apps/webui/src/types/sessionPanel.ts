// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Wire shapes for the session panel's Environment, Outputs and Changes (#5279). */

import type { FileChangeKind, UntrackedWork } from './changes';

export type ScopeSource =
    | 'added' | 'gaia_documents' | 'scratch' | 'document' | 'working_folder' | 'approved'
    | 'allowed_paths';

export interface ScopeEntry {
    path: string;
    /** A document's own name; its library copy's file name carries an id prefix. */
    name?: string | null;
    kind: 'folder' | 'file';
    source: ScopeSource;
    removable: boolean;
}

export interface SessionEnvironment {
    session_id: string;
    folders: ScopeEntry[];
    removed: string[];
    /** Saved switch position. Off filters recognised online tools and commands. */
    internet: boolean;
    /** False when the chat's agent keeps its own file scope (a relayed sidecar). */
    enforced: boolean;
    /** Whether GAIA manages the filter, independent of the switch position. */
    internet_enforced: boolean;
}

export type OutputKind = 'file' | 'export' | 'image' | 'audio' | 'document' | 'memory' | 'schedule';

export interface OutputItem {
    id: string;
    kind: OutputKind;
    name: string;
    path: string | null;
    detail: string | null;
    message_id: number | null;
    /** UTC, `YYYY-MM-DD HH:MM:SS`. */
    created_at: string | null;
    change: FileChangeKind | null;
    state: 'present' | 'undone' | 'gone';
    openable: boolean;
    revealable: boolean;
    /** Seen in a folder while a command ran, with no recorded write. */
    observed_only?: boolean;
    /** Other spellings the server matched to this output in the same chat. */
    aliases?: string[];
}

export interface SessionOutputs {
    session_id: string;
    items: OutputItem[];
}

/** One tool the chat's agent can call (#440). */
export interface AgentTool {
    name: string;
    /** The description the model is given. */
    description: string;
    /** A KNOWN_TOOLS mixin name (`rag`, `file_io`, ...), `mcp`, `skill` or `agent`. */
    category: string;
}

/** How a skill came to be loaded in a chat. */
export type SkillOrigin = 'model' | 'user' | 'auto' | 'always';

export interface ActiveSkill {
    name: string;
    how: SkillOrigin;
}

export interface AgentCapabilities {
    session_id: string;
    agent_type: string;
    tools: AgentTool[];
    /** Loaded skills, in load order; null when the agent runs elsewhere and doesn't report them. */
    skills?: ActiveSkill[] | null;
    /** The program running the relayed GAIA agent; null for any other agent. */
    program?: 'gaiapy' | 'gaiacpp' | null;
}

export interface ChatFileChange {
    path: string;
    change: FileChangeKind;
    unified: string;
    binary: boolean;
    too_large: boolean;
    truncated: boolean;
    /** Null when the file is binary or too large to count. */
    additions: number | null;
    deletions: number | null;
    before_size: number;
    after_size: number;
    message_ids: number[];
    /** Why the file on disk no longer matches what the chat left, or null. */
    changed_since: string | null;
    /** The file from before the chat can come back instead of a version changed mid-turn. */
    turn_start?: 'restore' | 'remove' | null;
}

export interface SessionChanges {
    files: ChatFileChange[];
    totals: { files: number; additions: number; deletions: number; uncounted: number };
    turns: number;
    /** A turn is still running; its changes are not counted yet. */
    pending: boolean;
    untracked: UntrackedWork[];
    incomplete: boolean;
}

export interface UndoAllResult {
    turn_ids: string[];
    restored: string[];
    removed: string[];
    kept_folders: string[];
    kept_copies?: string[];
    untracked: UntrackedWork[];
    incomplete: boolean;
}

export interface GitRepo {
    root: string;
    branch: string;
    remote: string | null;
    default_branch: string | null;
    gh: boolean;
    files: string[];
    /** The chat's files git still sees as changed. */
    uncommitted: string[];
    /** The chat's files git ignores; never staged. */
    ignored: string[];
    draft: { title: string; body: string };
    pr_blocked: string | null;
    /** Why `uncommitted` is empty without asking git: its repo config names programs. */
    status_unchecked?: string | null;
}

export interface SessionGit {
    available: boolean;
    repos: GitRepo[];
    reason?: string;
}
