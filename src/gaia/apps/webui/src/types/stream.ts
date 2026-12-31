// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Events streamed over SSE during a chat turn. */

import type { SkillCard } from './skillCard';
import type { AutoApprovalMode, StageStatus, Document, InferenceStats, MCPServerStatus, McpOutput, TurnSummary } from './index';

/** Extended SSE event types for agent communication. */
export type StreamEventType =
    | 'chunk'        // Text content chunk
    | 'done'         // Stream complete
    | 'error'        // Error
    | 'status'       // Agent state change
    | 'step'         // Step progress
    | 'thinking'     // Agent reasoning
    | 'commentary'   // A note the agent wrote before a tool call
    | 'plan'         // Agent plan
    | 'tool_start'   // Tool execution started
    | 'tool_end'     // Tool execution completed
    | 'tool_result'  // Tool result summary
    | 'tool_args'    // Tool arguments detail
    | 'skill_use'    // A turn runs on a skill (skill, how, loaded)
    | 'answer'       // Final answer from agent
    | 'agent_error'  // Agent-level error (non-fatal)
    | 'permission_request' // Tool confirmation request
    | 'permission_resolved' // Tool confirmation answered or timed out
    | 'needs_confirmation' // Stateless confirmation card (sidecar relay, #2109) — informational, non-blocking
    | 'needs_input' // Mid-run question (#2595) — answerable; the run blocks until POST /chat/user-input
    | 'policy_alert' // Governance policy blocked a tool
    | 'mcp_status'   // MCP server connection status update
    | 'followup_taken'    // The running turn took a message sent mid-turn
    | 'followup_returned' // The turn ended without taking these mid-turn messages
    | 'followup_unavailable' // The running turn can't take a message mid-turn
    | 'context_usage'     // What this turn's model call holds, by kind
    | 'draft'             // A tool call's text so far, while the model writes it
    | 'token_removed'     // A pasted token went to a skill's setup; `text` is the message without it
    | 'speed';            // How fast a local model is writing, while it writes

/** One thing found in a recording section, before the whole recording is read. */
export interface FoundItem {
    title: string;
    /** `MM:SS` or `H:MM:SS`. */
    start: string;
    seconds: number;
}

export interface StreamEvent {
    type: StreamEventType;
    content?: string;
    message_id?: number;
    /** On `done`: the user's Stop ended this run (absent when it completed normally). */
    cancelled?: boolean;
    /** On `done`: `content` is the reason the question was refused, not an answer. */
    no_answer?: boolean;
    /** On `done`: a model failure ended this run. */
    failed?: boolean;
    /** On a failed `done`: a cause the UI offers a fix for. */
    failure?: 'model_server_down' | 'reply_cut' | string;
    /** On a failed `done`: `gaiacpp` when the turn ran on the native agent. */
    agent_program?: string;
    /** On a failed `done`: whether asking again could succeed, when classified. */
    retryable?: boolean;
    /** On a failed `done` or an `error`: a failure that shouldn't happen, so feedback is offered. */
    unexpected?: boolean;
    /** On `followup_taken`: the message the running turn took. On `token_removed`: the message as saved. */
    text?: string;
    /** On `draft`: the file the text is for, when the tool names one. */
    target?: string;
    /** On `draft`: true when the write adds to the end of the file, so `text` is only the new part. */
    append?: boolean;
    /** On `followup_returned`: messages the turn ended without taking. */
    texts?: string[];
    // Agent-specific fields
    status?: string;
    message?: string;
    /** On a structured `status` warning: the locale key to render instead of `message` (#7116). */
    key?: string;
    /** Interpolation params for `key`, as the backend sent them. */
    params?: Record<string, string>;
    /** Model phase on a status event: reading, loading_tools, loading_model, reasoning, tool_call, … */
    phase?: string;
    /** On a `command_output` phase: the last lines the running command printed. */
    lines?: string[];
    /** On a `reasoning` phase: words of reasoning streamed so far. */
    words?: number;
    /** On `speed`: tokens written after the first, and milliseconds since it. */
    tokens?: number;
    ms?: number;
    /** On a `model_queue` phase: where the turn stands in line for the model. */
    queue?: { event?: string; scope?: string; position?: number; queue_length?: number; holder?: string | null; waited_s?: number };
    /** On a `recording` phase: which stage, and how it stands. */
    stage?: number;
    state?: number;
    percent?: number;
    eta_seconds?: number;
    /** On a `recording_found` phase: one section's results, while the rest are read. */
    section?: number;
    sections?: number;
    start?: string;
    end?: string;
    items?: FoundItem[];
    /** Drop the answer text streamed since the last tool. On `thinking`: it was this reasoning.
     *  On `status`: the reply was cut off (the model server stopped) and starts over. */
    retracts_answer?: boolean;
    /** On `status`: a gated call ran without asking; its step gets a mark, not a row. */
    auto_approved?: { action?: string; mode?: AutoApprovalMode };
    step?: number;
    total?: number;
    tool?: string;
    summary?: string;
    success?: boolean;
    /** On a `tool_result`: no answer came in time, so a "denied" status is not the user's no. */
    timed_out?: boolean;
    /** On a `tool_result`: "policy" when GAIA's own rule stopped the call, so "denied" is not the user's no. */
    denied_by?: string;
    /** On a `tool_result`: "agent" when GAIA turned the call down itself and showed no prompt. */
    declined_by?: string;
    steps?: string[];
    /** One plain line per plan step, parallel to `steps` (for plan events). */
    step_narrations?: string[];
    current_step?: number;
    /** On a `plan` from update_plan: each stage's state, parallel to `steps`. */
    stage_statuses?: StageStatus[];
    /** What a tool call does, in plain words (for tool_start and tool_args). */
    narration?: string;
    /** The narration is the model's own words for the step (tool_start, tool_args): shown as written. */
    model_title?: boolean;
    /**
     * The skill a turn runs on (skill_use, a name); or the added skill a command belongs to
     * (permission_request) and how it ended (tool_result).
     */
    skill?: string | SkillCard;
    /** How that skill came to be loaded (skill_use): 'model', 'user' (typed /name), 'auto' or 'loaded'. */
    how?: 'model' | 'user' | 'auto' | 'loaded';
    /** Every skill now loaded in the chat (skill_use). */
    loaded?: string[];
    title?: string;
    detail?: string;
    args?: Record<string, unknown>;
    model?: string;
    elapsed?: number;
    tools_used?: number;
    /** Inference stats from the LLM backend (attached to done events). */
    stats?: InferenceStats;
    /** Per-turn sources, files and data flow (attached to done events). */
    turn_summary?: TurnSummary;
    /** Library documents the agent indexed and attached to the chat (done events). */
    documents_added?: Document[];
    /** Notices explaining files that were kept or could not be added (done events). */
    library_notices?: string[];
    /** Why the reply couldn't be saved; it then has no `message_id` (for done events). */
    not_saved?: string;
    /** MCP server statuses (for mcp_status events). */
    servers?: MCPServerStatus[];
    /** Structured command output (for tool_result of run_shell_command). */
    command_output?: {
        command: string;
        stdout: string;
        stderr: string;
        return_code: number;
        expected_exit?: string | null;
        cwd?: string;
        duration_seconds?: number;
        truncated?: boolean;
    };
    /** Confirmation ID (for permission_request events). */
    confirm_id?: string;
    /** What "always allow" would grant for this call; absent means it is not offered. */
    always_scope?: string;
    /** `always_scope` in plain words, e.g. "editing notes.txt" (for permission_request events). */
    always_label?: string;
    /** The wider "changes to files in <folder>" the same prompt also offers. */
    changes_scope?: string;
    /** What a command does in words, and whose words they are (for permission_request events). */
    in_words?: { text: string; by: 'review' | 'model'; label?: string; show_command?: boolean };
    /** The tool in plain words, e.g. "writing file" (for permission_request events). */
    tool_label?: string;
    /** A re-run of a call the user declined: what the card asks (#9855). */
    rerun_question?: string;
    /** What the call does: read, write, execute, or destructive (for permission_request events). */
    risk?: string;
    /** Why Auto mode asked about this call instead of running it (for permission_request events). */
    auto_reason?: string;
    /** Which kind of reason: always_asked, too_long, no_model, check_failed, flagged or flagged_blank. */
    auto_reason_code?: string;
    /** For check_failed, what went wrong. */
    auto_reason_detail?: string;
    /** Machine tool name a confirmation is about (for needs_confirmation events). */
    action?: string;
    /** Question id to echo back on POST /chat/user-input (for needs_input events). */
    request_id?: string;
    /** The question text (for needs_input events). */
    question?: string;
    /** 2-4 mutually-exclusive answer options (for needs_input events). */
    options?: Array<{ value: string; label: string; description: string }>;
    /** Whether a free-text answer is also accepted (for needs_input events). */
    allow_free_text?: boolean;
    /** Whether the answer must never be echoed into visible history (for needs_input events). */
    sensitive?: boolean;
    /** Timeout in seconds (for tool_confirm events). */
    timeout_seconds?: number;
    /** When that timeout ends, in Unix seconds, so a replayed prompt keeps counting from it. */
    expires_at?: number;
    /** MCP server name (for tool_start of MCP tools). */
    mcp_server?: string;
    /** The connector's display name (for tool_start of MCP tools). */
    mcp_server_label?: string;
    /** The server's own tool name (for tool_start of MCP tools). */
    mcp_tool?: string;
    /** The text an MCP tool returned (for tool_result of MCP tools). */
    mcp_output?: McpOutput;
    /** Tool call latency in milliseconds (for tool_result). */
    latency_ms?: number;
    /** agent_error the agent recovers from by retrying, rather than a turn-ending one. */
    recoverable?: boolean;
    /** Governance decision (for policy_alert). */
    decision?: string;
    /** Governance policy reason (for policy_alert). */
    reason?: string;
    /** Governance rule IDs (for policy_alert). */
    rule_ids?: string[];
    /** Governance policy version (for policy_alert). */
    policy_version?: string;
    /** Governance receipt ID (for policy_alert). */
    receipt_id?: string;
    /** Structured result data (for tool_result with search results, file lists, etc.). */
    result_data?: {
        type: string;
        count?: number;
        source_files?: string[];
        chunks?: Array<{
            id: number;
            source?: string;
            sourcePath?: string;
            page?: number | null;
            score?: number | null;
            preview: string;
            content: string;
        }>;
        files?: Array<Record<string, unknown>>;
        total?: number;
    };
    /**
     * Card render key (issue #2108, additive on `tool_result`). Non-empty
     * string means the frontend should mount a registered card via
     * RenderCard against `data`. Absent on every other event type.
     */
    render?: string;
    /** Card payload for `render` (issue #2108, additive on `tool_result`). */
    data?: unknown;
    /** On a `tool_result`: a model the call needed and didn't find, e.g. "vision". */
    needs_model?: string;
}
