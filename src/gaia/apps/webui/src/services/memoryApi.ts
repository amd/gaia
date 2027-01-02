// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** API client for the GAIA memory dashboard endpoints. */

import { ApiError } from './apiErrors';
import { apiFetch } from './apiFetch';
import type { MemoryForgetSuggestion, MemoryKnowledgeItem } from '../types/api.gen';
import { getApiBase } from '../utils/apiBase';

function toQuery(params: Record<string, unknown>): string {
    const parts: string[] = [];
    for (const [k, v] of Object.entries(params)) {
        if (v === undefined || v === null || v === '') continue;
        if (Array.isArray(v)) {
            for (const item of v) {
                parts.push(`${encodeURIComponent(k)}=${encodeURIComponent(String(item))}`);
            }
        } else {
            parts.push(`${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`);
        }
    }
    return parts.length ? `?${parts.join('&')}` : '';
}

// ── Which agent's memory ────────────────────────────────────────────────────

export type MemoryAgent = 'gaiapy' | 'gaiacpp';

/** Capabilities reported by the memory store. */
export interface MemoryStoreSupports {
    /** The native agent supports goals. Older backends may not. */
    goals: boolean;
}

/** The agent name includes the legacy alias for compatibility with older backends. */
export interface MemoryStore {
    agent: MemoryAgent;
    supports: MemoryStoreSupports;
}

/** The backend answered without naming an agent. */
export class MemoryStoreUnknownError extends Error {
    constructor() {
        super('The memory store answer names no agent');
        this.name = 'MemoryStoreUnknownError';
    }
}

export async function getMemoryStore(): Promise<MemoryStore> {
    const store = await apiFetch<MemoryStore>('GET', '/memory/store');
    const known = store && (store.agent === 'gaiapy' || store.agent === 'gaiacpp')
        && store.supports && typeof store.supports.goals === 'boolean';
    // An older backend has no such endpoint; guessing an agent would show the wrong memory.
    if (!known) throw new MemoryStoreUnknownError();
    return store;
}

// ── Stats & Activity ────────────────────────────────────────────────────────

/** The damaged memory file no retry can load; `damaged` is false when it is sound. */
export function getMemoryHealth() {
    return apiFetch<{ damaged: boolean; path: string | null; reason: string | null }>('GET', '/memory/health');
}

/** Set a damaged memory file aside and keep the memories it still holds. */
export function repairMemory() {
    return apiFetch<{ kept_at: string; memories: number }>('POST', '/memory/repair');
}

export function getMemoryStats(signal?: AbortSignal) {
    return apiFetch<any>('GET', '/memory/stats', undefined, undefined, signal);
}

export function getMemoryActivity(days = 30) {
    return apiFetch<any[]>('GET', `/memory/activity?days=${days}`);
}

// ── Knowledge ───────────────────────────────────────────────────────────────

export interface KnowledgeListParams {
    category?: string | string[];
    context?: string;
    entity?: string;
    sensitive?: boolean;
    include_sensitive?: boolean;
    include_superseded?: boolean;
    search?: string;
    sort_by?: string;
    order?: 'asc' | 'desc';
    offset?: number;
    limit?: number;
    /** Only entries about the user: no tool lessons, session summaries, errors or system facts. */
    about_user?: boolean;
}

export function getKnowledge(params: KnowledgeListParams = {}) {
    return apiFetch<any>('GET', `/memory/knowledge${toQuery(params as Record<string, unknown>)}`);
}

export function getKnowledgeItem(id: string) {
    return apiFetch<MemoryKnowledgeItem>('GET', `/memory/knowledge/${encodeURIComponent(id)}`);
}

export interface KnowledgeCreateBody {
    content: string;
    category?: string;
    domain?: string;
    context?: string;
    entity?: string;
    sensitive?: boolean;
    due_at?: string;
}

/** A saved entry; `embedded` is absent when an edit left the content alone. */
export interface KnowledgeSaveResult {
    status: string;
    knowledge_id: string;
    embedded?: boolean;
    embed_error?: string;
}

export function createKnowledge(body: KnowledgeCreateBody) {
    return apiFetch<KnowledgeSaveResult>('POST', '/memory/knowledge', body);
}

export interface KnowledgeUpdateBody {
    content?: string;
    category?: string;
    domain?: string;
    context?: string;
    entity?: string;
    sensitive?: boolean;
    due_at?: string;
    reminded_at?: string;
}

export function editKnowledge(id: string, body: KnowledgeUpdateBody) {
    return apiFetch<KnowledgeSaveResult>('PUT', `/memory/knowledge/${encodeURIComponent(id)}`, body);
}

export interface KnowledgeDeleteResult {
    status: string;
    knowledge_id?: string;
    /** Every row erased, when copies of the fact went with it. */
    knowledge_ids?: string[];
    /** One of the erased rows was sensitive. */
    sensitive?: boolean;
    /** The other rows erased, to restore on Undo; absent when any was sensitive. */
    copies?: ForgottenCopy[];
    /** Possible rewordings left in memory until the user picks one. */
    suggestions?: MemoryForgetSuggestion[];
}

export interface ForgottenCopy {
    content: string;
    category: string;
    domain?: string | null;
    context?: string | null;
    entity?: string | null;
    due_at?: string | null;
}

export function deleteKnowledge(id: string, options?: { keepalive?: boolean }) {
    return apiFetch<KnowledgeDeleteResult>('DELETE', `/memory/knowledge/${encodeURIComponent(id)}`, undefined, undefined, undefined, options?.keepalive);
}

export function forgetSuggestion({ id, revision }: MemoryForgetSuggestion) {
    return apiFetch<{ copies: [ForgottenCopy] }>(
        'DELETE', `/memory/knowledge/${encodeURIComponent(id)}/suggestion${toQuery({ revision })}`,
    );
}

// ── Entities & Contexts ─────────────────────────────────────────────────────

export function getEntities() {
    return apiFetch<any[]>('GET', '/memory/entities');
}

// ── Tools ───────────────────────────────────────────────────────────────────

export function getToolSummary() {
    return apiFetch<any[]>('GET', '/memory/tools');
}

// ── Conversations ───────────────────────────────────────────────────────────

export function getMemoryConversations(limit = 20) {
    return apiFetch<any[]>('GET', `/memory/conversations?limit=${limit}`);
}

export function searchMemoryConversations(query: string, limit = 20) {
    return apiFetch<any[]>('GET', `/memory/conversations/search?query=${encodeURIComponent(query)}&limit=${limit}`);
}

export function getConversationDetail(sessionId: string) {
    return apiFetch<any[]>('GET', `/memory/conversations/${encodeURIComponent(sessionId)}`);
}

// ── Temporal ────────────────────────────────────────────────────────────────

export function getUpcomingItems(days = 7) {
    return apiFetch<any[]>('GET', `/memory/upcoming?days=${days}`);
}

// ── Embedding Coverage ──────────────────────────────────────────────────────

export function getEmbeddingCoverage() {
    return apiFetch<{ total_items: number; with_embedding: number; without_embedding: number; coverage_pct: number }>(
        'GET', '/memory/embedding-coverage'
    );
}

// ── Maintenance ─────────────────────────────────────────────────────────────

export function consolidateSessions() {
    return apiFetch<{ status: string; consolidated: number; extracted_items: number }>(
        'POST', '/memory/consolidate'
    );
}

export function rebuildEmbeddings() {
    return apiFetch<{ backfilled: number; total_without: number }>(
        'POST', '/memory/rebuild-embeddings'
    );
}

export function reconcileMemory() {
    return apiFetch<{ pairs_checked: number; reinforced: number; contradicted: number; weakened: number; neutral: number }>(
        'POST', '/memory/reconcile'
    );
}

export function rebuildFts() {
    return apiFetch<{ status: string }>('POST', '/memory/rebuild-fts');
}

export function refreshSystemContext() {
    return apiFetch<{ stored: number; skipped: boolean; reason?: string }>(
        'POST', '/memory/refresh-system-context'
    );
}

// ── Profile Setup ─────────────────────────────────────────────────────────────

export interface DiscoveryFinding {
    content: string;
    category: string;
    context: string;
    sensitive?: boolean;
    confidence: number;
    domain?: string;
    entity?: string;
    _source_name?: string;
}

export interface InferenceInsight {
    content: string;
    confidence: number;
    domain: string;
}

/** Open an EventSource SSE stream for system discovery. */
export function openDiscoveryStream(): EventSource {
    return new EventSource(discoveryStreamUrl());
}

function discoveryStreamUrl(): string {
    return `${getApiBase()}/memory/stream-discovery`;
}

function inferenceStreamUrl(includeBrowser: boolean): string {
    return `${getApiBase()}/memory/stream-inference?include_browser=${includeBrowser}`;
}

/** Open an EventSource SSE stream for LLM profile inference. */
export function openInferenceStream(includeBrowser: boolean): EventSource {
    return new EventSource(inferenceStreamUrl(includeBrowser));
}

/**
 * Ask why a profile stream failed: an EventSource can't read the status, so this reads it
 * once and drops the body. True only for the server's 403.
 */
export async function streamRefusedAsPcOnly(kind: 'discovery' | 'inference', includeBrowser = false): Promise<boolean> {
    const ctrl = new AbortController();
    try {
        const res = await fetch(kind === 'discovery' ? discoveryStreamUrl() : inferenceStreamUrl(includeBrowser), { signal: ctrl.signal });
        return res.status === 403;
    } catch {
        return false; // unreachable server: the caller keeps its connection error
    } finally {
        ctrl.abort();
    }
}

/** The server's 403 on a profile route: that action is only for the person at the PC. */
export function isPcOnlyRefusal(err: unknown): boolean {
    return err instanceof ApiError && err.httpStatus === 403;
}

export function commitDiscovery(items: DiscoveryFinding[]) {
    return apiFetch<{ stored: number }>('POST', '/memory/commit-discovery', { items });
}

export function commitInference(insights: InferenceInsight[]) {
    return apiFetch<{ stored: number }>('POST', '/memory/commit-inference', { insights });
}

// ── Settings ─────────────────────────────────────────────────────────────────

export interface MemorySettings {
    memory_enabled: boolean;
    mcp_memory_enabled: boolean;
    system_discovery_consent: boolean;
}

export function getMemorySettings(signal?: AbortSignal) {
    return apiFetch<MemorySettings>('GET', '/memory/settings', undefined, undefined, signal);
}

/** Response from PUT /api/memory/settings — includes base settings plus
 *  optional fields when system discovery consent is toggled ON. */
export interface MemorySettingsUpdateResponse extends MemorySettings {
    system_context_refresh?: { stored: number; skipped?: boolean };
    system_context_error?: string;
}

export function updateMemorySettings(settings: Partial<MemorySettings>) {
    return apiFetch<MemorySettingsUpdateResponse>('PUT', '/memory/settings', settings);
}

/** Rows deleted per table by DELETE /api/memory/all. */
export interface MemoryCleared {
    knowledge: number;
    tool_history: number;
    conversations: number;
}

export interface MemoryReinitializeResult {
    cleared: MemoryCleared;
    /** ``error`` is set when memory was cleared but system discovery failed. */
    system_context: { stored: number; error?: string };
}

export type EmbedderDevice = 'npu' | 'gpu';

/** One device the embedder may run on; `available` null while the model server is starting. */
export interface EmbedderOption {
    device: EmbedderDevice;
    model: string;
    display_name: string;
    /** False for a device GAIA hasn't proven; it is shown but can't be chosen. */
    proven: boolean;
    /** Whether this PC's hardware can run it; null while the model server is starting. */
    present: boolean | null;
    available: boolean | null;
    reason: string | null;
    downloaded: boolean | null;
}

/** Where every chat embeds documents and memory. */
export interface EmbedderView {
    device: EmbedderDevice;
    /** True when the user chose the device; false when it is the default. */
    chosen: boolean;
    default_device: EmbedderDevice;
    options: EmbedderOption[];
    /** Set by a change: false when the embedder stayed the same. */
    changed?: boolean;
}

export function getEmbedder() {
    return apiFetch<EmbedderView>('GET', '/memory/embedder');
}

/** `null` returns to the PC's setup. */
export function setEmbedder(device: EmbedderDevice | null) {
    return apiFetch<EmbedderView>('PUT', '/memory/embedder', { device });
}

export function clearAllMemory(expectedCount?: number) {
    return apiFetch<MemoryCleared>('DELETE', `/memory/all${toQuery({ expected_count: expectedCount })}`);
}

export function reinitializeMemory() {
    return apiFetch<MemoryReinitializeResult>('POST', '/memory/reinitialize');
}

// ── Goals & Tasks ────────────────────────────────────────────────────────────

export type GoalStatus =
    | 'pending_approval'
    | 'queued'
    | 'in_progress'
    | 'completed'
    | 'failed'
    | 'rejected'
    | 'cancelled';

export type TaskStatus =
    | 'queued'
    | 'in_progress'
    | 'completed'
    | 'failed'
    | 'blocked'
    | 'cancelled';

export type GoalSource = 'user' | 'agent_inferred' | 'agent_scheduled';
export type AgentMode = 'manual' | 'goal_driven' | 'autonomous';
export type Priority = 'low' | 'medium' | 'high';

export interface GoalTask {
    id: string;
    goal_id: string;
    description: string;
    status: TaskStatus;
    order_index: number;
    result: string | null;
    created_at: string;
    updated_at: string;
}

export interface Goal {
    id: string;
    title: string;
    description: string;
    status: GoalStatus;
    source: GoalSource;
    mode_required: AgentMode;
    approved_for_auto: boolean;
    priority: Priority;
    progress_notes: string;
    created_at: string;
    updated_at: string;
    tasks: GoalTask[];
}

export interface GoalStats {
    goals: Partial<Record<GoalStatus, number>>;
    tasks: Partial<Record<TaskStatus, number>>;
}

/** Why the background loop could not read the goal store; null when it can. */
export function getGoalStoreHealth() {
    return apiFetch<{ error: string | null; damaged: boolean }>('GET', '/goals/health');
}

/** Move a damaged goal list aside and start an empty one; returns the kept file's name. */
export function resetGoalStore() {
    return apiFetch<{ kept: string }>('POST', '/goals/store/reset');
}

export function getGoalStats() {
    return apiFetch<GoalStats>('GET', '/goals/stats');
}

export function listGoals(params: {
    status?: GoalStatus;
    source?: GoalSource;
    approved_only?: boolean;
} = {}) {
    return apiFetch<{ goals: Goal[]; total: number }>(
        'GET', `/goals${toQuery(params as Record<string, unknown>)}`
    );
}

export function createGoal(body: {
    title: string;
    description: string;
    priority?: Priority;
    mode_required?: AgentMode;
}) {
    return apiFetch<Goal>('POST', '/goals', body);
}

export function approveGoal(goalId: string) {
    return apiFetch<Goal>('PUT', `/goals/${encodeURIComponent(goalId)}/approve`);
}

export function rejectGoal(goalId: string) {
    return apiFetch<Goal>('PUT', `/goals/${encodeURIComponent(goalId)}/reject`);
}

export function cancelGoal(goalId: string) {
    return apiFetch<Goal>('PUT', `/goals/${encodeURIComponent(goalId)}/cancel`);
}

export function retryGoal(goalId: string) {
    return apiFetch<Goal>('PUT', `/goals/${encodeURIComponent(goalId)}/retry`);
}

export function deleteGoal(goalId: string, options?: { keepalive?: boolean }) {
    return apiFetch<void>('DELETE', `/goals/${encodeURIComponent(goalId)}`, undefined, undefined, undefined, options?.keepalive);
}
