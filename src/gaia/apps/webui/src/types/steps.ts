// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Agent activity and step types shared across the GAIA Agent UI frontend. */

/** Structured command output for shell command results. */
export interface CommandOutput {
    command: string;
    stdout: string;
    stderr: string;
    returnCode: number;
    /** Why a non-zero exit is an answer, not a failure (grep's 1: no match). */
    expectedExit?: string | null;
    cwd?: string;
    durationSeconds?: number;
    truncated?: boolean;
}

/** A single retrieval chunk from RAG document search. */
export interface RetrievalChunk {
    id: number;
    source?: string;
    sourcePath?: string;
    page?: number | null;
    score?: number | null;
    preview: string;
    content: string;
}

/** The permission mode that let a call run without asking. */
export type AutoApprovalMode = 'full_access' | 'accept_edits';

/** A stage of the model's own plan (update_plan). */
export type StageStatus = 'pending' | 'in_progress' | 'completed';

/** A single step in the agent's execution. */
export interface AgentStep {
    /** Live desktop context without page text, prices or control references. */
    reusedWindow?: boolean;
    /** Index in a 3×3 grid over the observed window. No screen text or coordinates. */
    windowRegion?: number;
    desktopObservation?: 'grid' | 'prices' | 'search' | 'pending' | 'unconfirmed' | 'expanded' | 'collapsed' | 'transferred' | 'clicked_tab';
    id: number;
    type: 'thinking' | 'commentary' | 'tool' | 'plan' | 'status' | 'error' | 'policy_alert';
    /** Short label shown in collapsed view. */
    label: string;
    /** Localized warning message key (for type='warning'). */
    key?: string;
    /** Interpolation params for `key` (for type='warning'). */
    params?: Record<string, string>;
    /** Detailed content shown when expanded. */
    detail?: string;
    /** Tool name (for type='tool'). */
    tool?: string;
    /** Governance decision (for type='policy_alert'). */
    decision?: string;
    /** Governance policy reason (for type='policy_alert'). */
    reason?: string;
    /** Governance rule IDs (for type='policy_alert'). */
    ruleIds?: string[];
    /** Governance policy version (for type='policy_alert'). */
    policyVersion?: string;
    /** Governance receipt ID (for type='policy_alert'). */
    receiptId?: string;
    /** Tool result summary (for type='tool'). */
    result?: string;
    /** Whether this step completed successfully. */
    success?: boolean;
    /** A finished status the user waited on, such as a download; drawn with the turn (for type='status'). */
    kept?: boolean;
    /** The user said no to this call, so it never ran (for type='tool'). */
    declined?: boolean;
    /** Nobody answered its permission prompt in time, so it never ran (for type='tool'). */
    timedOut?: boolean;
    /** GAIA's own rule stopped this call; nobody was asked (for type='tool'). */
    refused?: boolean;
    /** GAIA turned this call down itself without asking, so it never ran (for type='tool'). */
    autoDeclined?: boolean;
    /** A memory save was refused (private chat, memory off): nothing stored, and not a failure (for type='tool'). */
    skipped?: boolean;
    /** It ran without asking because this mode was on (for type='tool'). */
    autoApproved?: AutoApprovalMode;
    /** Whether this step is currently running. */
    active?: boolean;
    /** Plan steps (for type='plan'). */
    planSteps?: string[];
    /** One plain line per plan step, parallel to planSteps (for type='plan'). */
    planNarrations?: string[];
    /** Zero-based index of the plan step being executed (for type='plan'). */
    currentStep?: number;
    /** The model's own stage list (update_plan): each stage's state, parallel to planSteps. */
    stageStatuses?: StageStatus[];
    /** What the tool call does, in plain words (for type='tool'). */
    narration?: string;
    /** The narration is the model's own words for the step, shown as written, untranslated. */
    modelTitle?: boolean;
    /** Timestamp when this step started. */
    timestamp: number;
    /** Structured command output (for run_shell_command). */
    commandOutput?: CommandOutput;
    /** The last lines its command has printed, while the call runs (for type='tool'). */
    liveOutput?: string[];
    /** Retrieved document chunks (for RAG query tools). */
    retrievalChunks?: RetrievalChunk[];
    /** File list from file search tools. */
    fileList?: {
        files: Array<Record<string, unknown>>;
        total: number;
    };
    /** MCP server name (for MCP tools). */
    mcpServer?: string;
    /** The connector's display name, e.g. "Git" (for MCP tools). */
    mcpServerLabel?: string;
    /** The server's own tool name, e.g. "git_log" (for MCP tools). */
    mcpTool?: string;
    /** The text an MCP tool returned. */
    mcpOutput?: McpOutput;
    /** Tool call latency in milliseconds. */
    permissionWaitMs?: number;
    latencyMs?: number;
    /** Card key the tool's result drew, persisted for reload (for type='tool'). */
    render?: string;
    /** That card's payload. */
    data?: unknown;
    /** A model the call needed and didn't find, so the row offers it (for type='tool'). */
    needsModel?: 'vision';
}

/** The text an MCP tool returned, capped by the server. */
export interface McpOutput {
    text: string;
    truncated?: boolean;
}
