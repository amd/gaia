// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** API client for GAIA Agent UI backend. */

import type { Session, Message, FeaturedLibrary, LinkAddResult, LinkPreview, Document, SystemStatus, Settings, StreamEvent, TunnelStatus, BrowseResponse, IndexFolderResponse, IndexJob, MCPServerStatus, AgentInfo, CloudPriceList, SpendingReport, ChatSpending, SkillInfo, WarmUpStatus, LemonadeTarget, LemonadeFound, LemonadeTargetBody, ResourceUsage, AgentPrograms, AgentDownload, UsageReport } from '../types';
import type { LogReadResponse, LogSourcesResponse, ModelServerInfo, SessionSearchResponse, SettingsUpdateRequest } from '../types/api.gen';
import type { FileDiff, TurnChanges, UndoResult, UndoSettings } from '../types/changes';
import type { PageElementWire } from '../../services/browser-pane/contract';
import { getApiBase } from '../utils/apiBase';
import { uploadName } from '../utils/markdown';
import { log } from '../utils/logger';
import { reportUnexpected } from '../utils/unexpectedErrors';
import { noteBackendAnswer } from '../stores/uiAuthStore';
import { chatDraftKey, clearSavedDraft } from '../utils/savedDraft';
import { StreamDroppedError, StreamStalledError, StreamTimeoutError } from './apiErrors';

// -- Helpers -------------------------------------------------------------------

export { parseErrorDetail, parseErrorStatus, parseErrorFields, ApiError, getFriendlyError, UI_HEADER, redactSecrets, apiFetch } from './apiFetch';
import { parseErrorDetail, parseErrorStatus, parseErrorBody, isBareInternalError, ApiError, getFriendlyError, shownErrorDetail, UI_HEADER, apiFetch } from './apiFetch';

export { StreamDroppedError, StreamStalledError, StreamTimeoutError } from './apiErrors';

// -- System --------------------------------------------------------------------

export async function getSystemStatus(signal?: AbortSignal): Promise<SystemStatus> {
    return apiFetch<SystemStatus>('GET', '/system/status', undefined, undefined, signal);
}

/** This PC's CPU, memory, GPU and NPU load, with about a minute of history. */
export async function getResourceUsage(signal?: AbortSignal): Promise<ResourceUsage> {
    return apiFetch<ResourceUsage>('GET', '/system/resources', undefined, undefined, signal);
}

/** Ask the backend to prime a new chat's prompt. Debounced and single-flight there. */
/** `fresh` retries a picked model's load, queued behind a warm-up already running. */
export async function requestWarmUp(fresh = false): Promise<WarmUpStatus> {
    return apiFetch<WarmUpStatus>('POST', fresh ? '/system/warm-up?fresh=true' : '/system/warm-up');
}

export async function getWarmUp(): Promise<WarmUpStatus> {
    return apiFetch<WarmUpStatus>('GET', '/system/warm-up');
}

/** Which Lemonade GAIA uses, where, and the backend each loaded model runs on. */
export async function getModelServer(): Promise<ModelServerInfo> {
    return apiFetch<ModelServerInfo>('GET', '/system/model-server');
}

/** Save the llama.cpp backend for chat models (`auto` or a name Lemonade offers). */
export async function setModelServerBackend(backend: string): Promise<ModelServerInfo> {
    return apiFetch<ModelServerInfo>('PUT', '/system/model-server/backend', { backend });
}

/** Offer backends GAIA hasn't tested, and their models, or stop offering them. */
export async function setExperimentalBackends(enabled: boolean): Promise<ModelServerInfo> {
    return apiFetch<ModelServerInfo>('PUT', '/system/model-server/experimental', { enabled });
}

// -- Settings ------------------------------------------------------------------

export async function getSettings(): Promise<Settings> {
    return apiFetch<Settings>('GET', '/settings');
}

export async function updateSettings(data: Partial<Settings> & Pick<SettingsUpdateRequest, 'expected_custom_model'>): Promise<Settings> {
    return apiFetch<Settings>('PUT', '/settings', data);
}

/** Native agent installation, size and any running download. */
export async function getAgentPrograms(): Promise<AgentPrograms> {
    return apiFetch<AgentPrograms>('GET', '/agent-programs');
}

/** Start downloading gaiacpp, or join the download already running. */
export async function startAgentDownload(): Promise<AgentDownload> {
    return apiFetch<AgentDownload>('POST', '/agent-programs/gaiacpp/download');
}

export async function getAgentDownload(): Promise<AgentDownload> {
    return apiFetch<AgentDownload>('GET', '/agent-programs/gaiacpp/download');
}

export async function loadModel(modelName: string, ctxSize?: number, force = false): Promise<{ status: string; model: string; ctx_size: number }> {
    return apiFetch('POST', '/system/load-model', { model_name: modelName, ctx_size: ctxSize, force });
}

/**
 * Load a model, asking first when a chat is answering: loading then can cut
 * that answer off. Resolves false when the user chose to wait.
 */
export async function loadModelAskingFirst(
    modelName: string,
    ctxSize?: number,
    confirmLoad: (question: string) => boolean = (q) => window.confirm(q),
): Promise<boolean> {
    try {
        await loadModel(modelName, ctxSize);
        return true;
    } catch (err) {
        if (!(err instanceof ApiError) || err.httpStatus !== 409) throw err;
        if (!confirmLoad(`${err.detail}

Load ${modelName} anyway?`)) return false;
        await loadModel(modelName, ctxSize, true);
        return true;
    }
}

export async function downloadModel(
    modelName: string,
    force = false,
    loadAfter = false,
    acknowledgeLowDisk = false,
): Promise<{ status: string; model: string }> {
    return apiFetch('POST', '/system/download-model', {
        model_name: modelName,
        force,
        load_after: loadAfter,
        acknowledge_low_disk: acknowledgeLowDisk,
    });
}

/** Forget a failed download on the server, so it stays dismissed after a reload. */
export async function dismissDownloadFailure(
    modelName: string,
): Promise<{ status: string; model: string }> {
    return apiFetch('POST', '/system/download-progress/dismiss', {
        model_name: modelName,
    });
}

// -- Agents --------------------------------------------------------------------

export async function listAgents(): Promise<{ agents: AgentInfo[]; total: number }> {
    return apiFetch('GET', '/agents');
}

/** Progress of a hub install, as ``GET /api/agents/{id}/install-status`` reports it. */
export interface AgentInstallStatus {
    id: string;
    /** `queued`, a running phase, then `completed` or `failed`. */
    status: string;
    phase: string;
    percent: number;
    version: string | null;
    error: string | null;
}

/** Start installing an agent from the Agent Hub (202); poll getAgentInstallStatus. */
export async function installAgent(id: string): Promise<{ id: string; status: string }> {
    return apiFetch('POST', '/agents/install', { id });
}

export async function getAgentInstallStatus(id: string): Promise<AgentInstallStatus> {
    return apiFetch('GET', `/agents/${encodeURIComponent(id)}/install-status`);
}

// -- First-run setup and the GPU memory split: see setupApi.ts -----------------

export * from './setupApi';

// -- Which Lemonade Server GAIA uses ---------------------------------------------

export async function getLemonadeTarget(): Promise<LemonadeTarget> {
    return apiFetch('GET', '/lemonade/target');
}

/** Each log group (model server, GAIA, background service, agent, desktop app, other) and its files. */
export async function getLogSources(): Promise<LogSourcesResponse> {
    return apiFetch('GET', '/logs');
}

/** A log's last lines, redacted; with `after` (a cursor it returned), only the lines since. */
export async function getLog(source: string, { file, after }: { file?: string | null; after?: string | null } = {}): Promise<LogReadResponse> {
    const query = new URLSearchParams();
    if (file) query.set('file', file);
    if (after) query.set('after', after);
    const qs = query.toString();
    return apiFetch('GET', `/logs/${encodeURIComponent(source)}${qs ? `?${qs}` : ''}`);
}

/** A Lemonade the user already runs on this PC, or null. */
/** `unchecked` lists URLs that accepted a connection but didn't answer in time. */
export async function detectLemonade(): Promise<{ found: LemonadeFound | null; unchecked?: string[] }> {
    return apiFetch('GET', '/lemonade/detect');
}

/**
 * Switch servers. Nothing is saved unless the user's server checks out; a
 * rejection is an `ApiError` whose `reason` says why (`needs_key`, `bad_key`, …).
 */
export async function setLemonadeTarget(body: LemonadeTargetBody): Promise<LemonadeTarget & { daemon: unknown }> {
    try {
        return await apiFetch('POST', '/lemonade/target', body);
    } catch (err) {
        // A 502 here is "saved, but the daemon did not switch" — keep those words.
        if (err instanceof ApiError && err.httpStatus === 502 && err.detail) {
            throw new ApiError(err.detail, err.httpStatus, err.detail, err.reason, err.fields);
        }
        throw err;
    }
}

// -- AI providers, models, run modes and features (the TUI's /provider) --------

export * from './modelsApi';

// -- Cloud prices and spending (#5258) ------------------------------------------

export async function getCloudPrices(provider: string): Promise<CloudPriceList> {
    return apiFetch('GET', `/spending/prices/${encodeURIComponent(provider)}`);
}

export async function getSpending(): Promise<SpendingReport> {
    return apiFetch('GET', '/spending');
}

/** The last *days* days of answers, for the Usage panel. */
export async function getUsage(days: number): Promise<UsageReport> {
    return apiFetch('GET', `/usage?days=${days}`);
}

/** Forget the usage history; chats and their answers stay. */
export async function clearUsage(): Promise<{ cleared: number }> {
    return apiFetch('DELETE', '/usage');
}

/** This chat's cloud spending and every chat's since *since*, the local day's start. */
export async function getChatSpending(sessionId: string, since: string, model: string | null): Promise<ChatSpending> {
    const query = new URLSearchParams({ since });
    if (model) query.set('model', model);
    return apiFetch('GET', `/spending/chat/${encodeURIComponent(sessionId)}?${query}`);
}

/** Set the monthly limit for cloud chats; null removes it. */
export async function setSpendingLimit(limitUsd: number | null): Promise<SpendingReport> {
    return apiFetch('PUT', '/spending/limit', { limit_usd: limitUsd });
}

/** Let cloud chats go on past the limit until the month ends. */
export async function allowSpendingThisMonth(): Promise<SpendingReport> {
    return apiFetch('POST', '/spending/allow-month');
}

// -- Skills ----------------------------------------------------------------------

export async function listSkills(): Promise<{ skills: SkillInfo[]; invalid: Record<string, string> }> {
    return apiFetch('GET', '/skills');
}

/** Remove a skill you added from ~/.gaia/skills; the server refuses bundled and imported ones. */
export async function removeSkill(name: string): Promise<{ removed: string }> {
    return apiFetch('DELETE', `/skills/${encodeURIComponent(name)}`);
}

export async function listFeaturedSkillLibraries(): Promise<{ libraries: FeaturedLibrary[] }> {
    return apiFetch('GET', '/skills/featured');
}

export async function previewSkillLink(url: string): Promise<LinkPreview> {
    return apiFetch('POST', '/skills/link/preview', { url });
}

export async function addSkillsFromLink(url: string, names: string[], allowCode: boolean, pin: string): Promise<LinkAddResult> {
    return apiFetch('POST', '/skills/link/add', { url, names, allow_code: allowCode, pin });
}

// -- Connections (issue #915): see connectorsApi.ts ----------------------------

export * from './connectorsApi';

// -- Sessions ------------------------------------------------------------------

/** The backend's largest page of chats. */
export const SESSION_PAGE_SIZE = 200;

/** A moving list can omit a chat even if the final count looks right.
 * Only a stable read can confirm deletions or document ownership. */
export async function listSessions(signal?: AbortSignal): Promise<{ sessions: Session[]; total: number; partial?: boolean }> {
    const byId = new Map<string, Session>();
    let total = 0;
    let partial = false;
    for (let offset = 0; ; offset += SESSION_PAGE_SIZE) {
        const page: { sessions: Session[]; total: number } = await apiFetch(
            'GET', `/sessions?limit=${SESSION_PAGE_SIZE}&offset=${offset}`, undefined, undefined, signal,
        );
        if (offset && page.total !== total) partial = true;
        total = page.total;
        for (const s of page.sessions) {
            const previous = byId.get(s.id);
            if (previous) partial = true;
            if (!previous || s.private) byId.set(s.id, s);
        }
        if (page.sessions.length < SESSION_PAGE_SIZE || offset + SESSION_PAGE_SIZE >= total) break;
    }
    return { sessions: [...byId.values()], total, partial: partial || byId.size !== total };
}

export async function createSession(data: Partial<Session> & { folders?: string[] } = {}): Promise<Session> {
    return apiFetch('POST', '/sessions', data);
}

export async function updateSession(id: string, data: { title?: string; title_is_custom?: boolean; icon?: string; icon_hue?: string; system_prompt?: string; private?: boolean; agent_type?: string }): Promise<Session> {
    return apiFetch('PUT', `/sessions/${id}`, data);
}

export async function deleteSession(id: string, options?: { keepalive?: boolean }): Promise<void> {
    await apiFetch('DELETE', `/sessions/${id}`, undefined, undefined, undefined, options?.keepalive);
    // Unsent text must not outlive the chat it was typed into.
    clearSavedDraft(chatDraftKey(id));
}

export async function getSession(id: string): Promise<Session> {
    return apiFetch('GET', `/sessions/${id}`);
}

export async function pinSession(id: string, pinned: boolean): Promise<Session> {
    return apiFetch('PUT', `/sessions/${id}/pin`, { pinned });
}

/**
 * Chats whose title or messages contain `query`, ignoring case and accents.
 * Eval and scheduled chats count only with `includeAutomated`.
 */
export async function searchSessions(
    query: string, includeAutomated: boolean, signal?: AbortSignal,
): Promise<SessionSearchResponse> {
    const params = new URLSearchParams({ q: query, include_automated: String(includeAutomated) });
    return apiFetch('GET', `/sessions/search?${params}`, undefined, undefined, signal);
}

/** Clear the chat's unread mark. */
export async function markSessionRead(id: string): Promise<Session> {
    return apiFetch('POST', `/sessions/${id}/read`);
}

export async function toggleSessionPrivacy(id: string): Promise<Session> {
    return apiFetch('PATCH', `/sessions/${id}/private`);
}

export async function getMessageCount(sessionId: string): Promise<number> {
    const { total } = await apiFetch<{ messages: Message[]; total: number }>(
        'GET', `/sessions/${sessionId}/messages?limit=1&offset=0`,
    );
    return total;
}

export async function getMessages(sessionId: string): Promise<{ messages: Message[]; total: number }> {
    // One request for nearly every chat: each further page is another round trip before anything shows.
    const pageSize = 1000;
    const path = `/sessions/${sessionId}/messages`;
    const first = await apiFetch<{ messages: Message[]; total: number }>(
        'GET', `${path}?limit=${pageSize}&offset=0`,
    );
    const messages = [...first.messages];
    // Bound this load to its initial count; a running agent may keep appending.
    // The next refresh retrieves those newer messages.
    const total = first.total;
    while (messages.length < total) {
        const limit = Math.min(pageSize, total - messages.length);
        const page = await apiFetch<{ messages: Message[]; total: number }>(
            'GET', `${path}?limit=${limit}&offset=${messages.length}`,
        );
        if (page.messages.length === 0) {
            throw new Error('Incomplete transcript received. Please reload the conversation.');
        }
        messages.push(...page.messages);
    }
    return { messages, total };
}

export async function exportSession(sessionId: string): Promise<{ content: string }> {
    return apiFetch('GET', `/sessions/${sessionId}/export?format=markdown`);
}

export async function deleteMessage(sessionId: string, messageId: number, options?: { keepalive?: boolean }): Promise<void> {
    return apiFetch('DELETE', `/sessions/${sessionId}/messages/${messageId}`, undefined, undefined, undefined, options?.keepalive);
}

// -- Chat (Streaming with Agent Events) ----------------------------------------

export * from './chatTurnApi';

/**
 * Callbacks for agent streaming events.
 *
 * The stream can produce both text chunks (for the response)
 * and agent activity events (steps, tool calls, thinking).
 */
export interface StreamCallbacks {
    /** Text chunk for the response content. */
    onChunk: (event: StreamEvent) => void;
    /** Agent activity event (step, tool, thinking, plan, etc.). */
    onAgentEvent: (event: StreamEvent) => void;
    /** Stream complete with final response. */
    onDone: (event: StreamEvent) => void;
    /** Error occurred. */
    onError: (error: Error) => void;
    /** The backend answered the request; a wait shown before this is over. */
    onConnected?: () => void;
}

/** Agent event types that represent activity rather than content. */
const AGENT_EVENT_TYPES = new Set([
    'status', 'step', 'thinking', 'commentary', 'plan',
    'tool_start', 'tool_end', 'tool_result', 'tool_args', 'tool_confirm', 'skill_use', 'agent_error',
    'permission_request', 'permission_resolved', 'needs_confirmation', 'needs_input', 'policy_alert',
    'followup_taken', 'followup_returned', 'followup_unavailable', 'context_usage', 'draft', 'speed',
]);

/** What a send carries besides its text and callbacks. */
export interface SendExtras {
    /** Elements picked in the browser pane, sent as `page_elements`. */
    pageElements?: PageElementWire[];
    /** The question this message asks again, sent as `replace_from`: it gives way only once this one is answered. */
    replaceFrom?: number;
}

export function sendMessageStream(
    sessionId: string,
    message: string,
    onChunkOrCallbacks: ((event: StreamEvent) => void) | (StreamCallbacks & SendExtras),
    onDone?: (event: StreamEvent) => void,
    onError?: (error: Error) => void,
    agentType?: string,
    device?: string,
): AbortController {
    // Support both old 3-arg style and new callbacks style
    let callbacks: StreamCallbacks;
    if (typeof onChunkOrCallbacks === 'function') {
        callbacks = {
            onChunk: onChunkOrCallbacks,
            onAgentEvent: () => {},  // no-op if using old API
            onDone: onDone || (() => {}),
            onError: onError || ((err) => { log.stream.error('Unhandled stream error', err); }),
        };
    } else {
        callbacks = onChunkOrCallbacks;
    }

    const controller = new AbortController();
    const t = log.stream.time();

    log.stream.info(`Starting SSE stream for session=${sessionId}`, { messageLength: message.length });

    const headers = watchHeaders(controller, callbacks, SEND_HEADER_TIMEOUT_MS, SEND_WAITING_NOTICE_MS);
    fetch(`${getApiBase()}/chat/send`, {
        method: 'POST',
        headers: { ...UI_HEADER, 'Content-Type': 'application/json' },
        body: JSON.stringify({
            session_id: sessionId,
            message,
            stream: true,
            ...(typeof onChunkOrCallbacks !== 'function' && onChunkOrCallbacks.pageElements
                ? { page_elements: onChunkOrCallbacks.pageElements }
                : {}),
            ...(typeof onChunkOrCallbacks !== 'function' && onChunkOrCallbacks.replaceFrom != null
                ? { replace_from: onChunkOrCallbacks.replaceFrom }
                : {}),
            ...(agentType ? { agent_type: agentType } : {}),
            ...(device ? { device } : {}),
        }),
        signal: controller.signal,
    })
        .then((res) => {
            headers.received();
            headers.connected();
            return consumeSSEResponse(res, callbacks, t, sessionId, { silentCloseIsError: true });
        })
        .catch((err) => {
            headers.received();
            if (headers.timedOut()) {
                log.stream.error(`No answer to /chat/send within ${SEND_HEADER_TIMEOUT_MS / 1000}s`);
                callbacks.onError(new StreamTimeoutError('send', SEND_HEADER_TIMEOUT_MS));
            } else if (err.name === 'AbortError') {
                log.stream.warn('Stream aborted by user');
            } else {
                log.stream.error('Stream fetch error', err);
                callbacks.onError(err);
            }
        });

    return controller;
}

/** The backend sends a keepalive every 5 s, so this much silence means the connection is gone. */
export const STREAM_IDLE_MS = 30_000;
/** A turn waiting for the model hears nothing until its place in line changes. */
export const QUEUED_IDLE_MS = 10 * 60_000;
/** The backend may hold a send for 60 s while another chat has the model, then answers 429. */
export const SEND_HEADER_TIMEOUT_MS = 90_000;
/** When a send not yet started by the backend begins showing as waiting. */
export const SEND_WAITING_NOTICE_MS = 3_000;
export const SEND_WAITING_NOTICE_TEXT = 'Waiting for GAIA to start this answer…';
/** An attach replays at once; a slower answer means the backend is stuck or unreachable. */
export const ATTACH_HEADER_TIMEOUT_MS = 30_000;


/** Bound the wait for response headers, and say so when it runs long. */
function watchHeaders(
    controller: AbortController,
    callbacks: StreamCallbacks,
    timeoutMs: number,
    noticeMs?: number,
): { received: () => void; connected: () => void; timedOut: () => boolean } {
    let timedOut = false;
    const notice = noticeMs === undefined ? undefined : setTimeout(() => {
        callbacks.onAgentEvent({
            type: 'status',
            status: 'working',
            phase: 'waiting',
            message: SEND_WAITING_NOTICE_TEXT,
        } as StreamEvent);
    }, noticeMs);
    const limit = setTimeout(() => {
        timedOut = true;
        controller.abort();
    }, timeoutMs);
    let settled = false;
    return {
        received: () => {
            clearTimeout(notice);
            clearTimeout(limit);
        },
        connected: () => {
            if (settled) return;
            settled = true;
            callbacks.onConnected?.();
        },
        timedOut: () => timedOut,
    };
}

/** The next chunk, or StreamStalledError after `idleMs` of silence. */
async function readWithin(
    reader: ReadableStreamDefaultReader<Uint8Array>,
    idleMs: number,
): Promise<ReadableStreamReadResult<Uint8Array>> {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const stalled = new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(new StreamStalledError(idleMs)), idleMs);
    });
    try {
        return await Promise.race([reader.read(), stalled]);
    } finally {
        clearTimeout(timer);
    }
}

/**
 * Read and dispatch an SSE response body against a set of StreamCallbacks.
 * Shared by ``sendMessageStream`` (POST /chat/send) and ``attachToRun``
 * (GET /chat/attach) so both parse events identically.
 */
async function consumeSSEResponse(
    res: Response,
    callbacks: StreamCallbacks,
    t: ReturnType<typeof log.stream.time>,
    sessionId: string,
    { silentCloseIsError = false }: { silentCloseIsError?: boolean } = {},
): Promise<void> {
    log.stream.info(`SSE connection opened -> HTTP ${res.status}`);

    if (!res.ok) {
        const errText = await res.text().catch(() => '');
        log.stream.error(`SSE connection failed: HTTP ${res.status}`, errText);
        noteBackendAnswer(res.status, errText);
        // The server's own words when it gave any, never a raw JSON body.
        const detail = parseErrorDetail(errText);
        const message = detail && !isBareInternalError(detail) ? detail : getFriendlyError(res.status, detail);
        callbacks.onError(new ApiError(message, res.status, detail, parseErrorStatus(errText)));
        return;
    }

    const reader = res.body?.getReader();
    if (!reader) {
        log.stream.error('No response body reader available');
        callbacks.onError(new Error('No response body'));
        return;
    }

    const decoder = new TextDecoder();
    let buffer = '';
    let doneReceived = false;
    let chunkCount = 0;
    let totalChars = 0;
    let agentEventCount = 0;
    let queued = false;
    // An `error` event already closed the turn through onError.
    let errorReceived = false;
    // A fatal agent_error ends the turn; the closing `done` may never come.
    let fatalAgentError = false;

    try {
        while (true) {
            let next: ReadableStreamReadResult<Uint8Array>;
            try {
                next = await readWithin(reader, queued ? QUEUED_IDLE_MS : STREAM_IDLE_MS);
            } catch (err) {
                if ((err as Error)?.name === 'AbortError') throw err;
                if (!(err instanceof StreamStalledError)) {
                    log.stream.error('SSE connection cut mid-stream', err);
                    if (doneReceived || errorReceived) return;
                    if (fatalAgentError) break;
                    throw new StreamDroppedError(err);
                }
                log.stream.error(`SSE stream silent for ${err.idleMs / 1000}s; dropping the connection`);
                await reader.cancel().catch((cancelErr) => log.stream.warn('Could not cancel the stalled stream', cancelErr));
                // The turn already ended for the caller; a dead connection after that changes nothing.
                if (doneReceived || errorReceived) return;
                if (fatalAgentError) break;
                throw err;
            }
            const { done, value } = next;
            if (done) {
                log.stream.debug('SSE reader done (stream ended)');
                break;
            }

            buffer += decoder.decode(value, { stream: true });
            const lines = buffer.split('\n');
            buffer = lines.pop() || '';

            for (const line of lines) {
                if (line.startsWith('data: ')) {
                    const raw = line.slice(6).trim();
                    if (!raw) continue;
                    try {
                        const event: StreamEvent = JSON.parse(raw);
                        queued = event.type === 'status' && event.phase === 'queued';

                        if (event.type === 'chunk') {
                            chunkCount++;
                            totalChars += (event.content || '').length;
                            if (chunkCount <= 3 || chunkCount % 50 === 0) {
                                log.stream.debug(`Chunk #${chunkCount} (+${(event.content || '').length} chars)`);
                            }
                            callbacks.onChunk(event);
                        } else if (event.type === 'answer') {
                            // Agent final answer - treat as content
                            callbacks.onChunk(event);
                        } else if (event.type === 'done') {
                            doneReceived = true;
                            log.stream.timed(`Stream complete: ${chunkCount} chunks, ${totalChars} chars, ${agentEventCount} agent events`, t);
                            callbacks.onDone(event);
                        } else if (event.type === 'error') {
                            log.stream.error(`Stream error event:`, event.content);
                            errorReceived = true;
                            if (event.unexpected && event.content) reportUnexpected(event.content, sessionId);
                            callbacks.onError(new Error(event.content || 'Unknown error'));
                        } else if (event.type === 'mcp_status') {
                            // Settings reads the same report from GET /mcp/status; here it is only logged.
                            const servers = event.servers ?? [];
                            log.stream.debug(`MCP status: ${servers.length} server(s)`, servers);
                            for (const s of servers) {
                                if (!s.connected) {
                                    log.stream.warn(`MCP server "${s.name}" is not connected: ${s.error ?? 'no error reported'}`);
                                }
                            }
                        } else if (AGENT_EVENT_TYPES.has(event.type)) {
                            agentEventCount++;
                            if (event.type === 'agent_error' && !(event as { recoverable?: boolean }).recoverable) {
                                fatalAgentError = true;
                            }
                            log.stream.debug(`Agent event: ${event.type}`, event);
                            callbacks.onAgentEvent(event);
                        } else {
                            log.stream.warn(`Unknown SSE event type: ${event.type}`, event);
                        }
                    } catch (parseErr) {
                        log.stream.warn(`Malformed SSE data, skipping`, { raw: raw.slice(0, 100) });
                    }
                }
            }
        }
    } finally {
        // Release the reader to free the underlying connection
        reader.releaseLock();
    }

    // An error event already closed the turn through onError; a done after it would add a second message.
    if (!doneReceived && !errorReceived) {
        log.stream.timed(`SSE connection closed without done event: ${chunkCount} chunks, ${agentEventCount} agent events`, t);
        // A send that closes having said nothing would otherwise leave the
        // message sitting there with no answer and no error.
        if (silentCloseIsError && chunkCount === 0 && agentEventCount === 0) {
            callbacks.onError(new Error(
                'GAIA closed the connection before any answer arrived. Send the message again; ' +
                'if it keeps happening, check the GAIA server log.',
            ));
            return;
        }
        callbacks.onDone({ type: 'done' });
    }
}

/**
 * Re-attach to an in-flight background run and stream its events (#1580).
 *
 * Used when the user revisits a session whose turn is still running. The
 * backend replays everything emitted so far, then streams live events.
 * Returns an AbortController so the caller can detach on unmount — that
 * does NOT cancel the run (it keeps going server-side), it only closes
 * this client's view of it.
 */
export function attachToRun(
    sessionId: string,
    callbacks: StreamCallbacks,
): AbortController {
    const controller = new AbortController();
    const t = log.stream.time();

    log.stream.info(`Attaching to background run for session=${sessionId}`);

    const headers = watchHeaders(controller, callbacks, ATTACH_HEADER_TIMEOUT_MS);
    fetch(`${getApiBase()}/chat/attach?session_id=${encodeURIComponent(sessionId)}`, {
        method: 'GET',
        signal: controller.signal,
    })
        .then((res) => {
            headers.received();
            headers.connected();
            // The run ended between the active-runs poll and this attach: its
            // answer is already saved, so close the view like any finished turn.
            if (res.status === 404) {
                log.stream.info(`Run for session=${sessionId} finished before the attach`);
                callbacks.onDone({ type: 'done', content: '' } as StreamEvent);
                return;
            }
            return consumeSSEResponse(res, callbacks, t, sessionId);
        })
        .catch((err) => {
            headers.received();
            if (headers.timedOut()) {
                log.stream.error(`No answer to /chat/attach within ${ATTACH_HEADER_TIMEOUT_MS / 1000}s`);
                callbacks.onError(new StreamTimeoutError('attach', ATTACH_HEADER_TIMEOUT_MS));
            } else if (err.name === 'AbortError') {
                log.stream.warn('Run attach detached by client');
            } else if (err instanceof TypeError) {
                // The run lives server-side; a failed attach is a connection problem, not a lost run.
                log.stream.error('Run attach could not connect', err);
                callbacks.onError(new StreamDroppedError(err, true));
            } else {
                log.stream.error('Run attach fetch error', err);
                callbacks.onError(err);
            }
        });

    return controller;
}

// -- Documents -----------------------------------------------------------------

export async function listDocuments(signal?: AbortSignal): Promise<{ documents: Document[]; total: number; total_size_bytes: number; total_chunks: number }> {
    return apiFetch('GET', '/documents', undefined, undefined, signal);
}

export async function uploadDocumentByPath(filepath: string): Promise<Document> {
    return apiFetch('POST', '/documents/upload-path', { filepath });
}

function uploadError(status: number, errorText: string): ApiError {
    const detail = shownErrorDetail(errorText);
    return new ApiError(getFriendlyError(status, detail), status, detail, parseErrorStatus(errorText), [], parseErrorBody(errorText));
}

/**
 * Upload a document as a multipart blob for indexing.
 *
 * Used by drag-and-drop in both the Document Library and ChatView.
 * Required for browser-mode users (and modern Electron versions, where
 * File.path is no longer populated for drag-drop) — there's no reliable
 * way to get an absolute filesystem path from a browser File object,
 * so we have to stream the content directly to the server.
 *
 * Errors are mapped through getFriendlyError so 404/413 messages are
 * consistent with the rest of the app.
 */
export async function uploadDocumentBlob(file: File): Promise<Document> {
    const url = `${getApiBase()}/documents/upload`;
    const t = log.api.time();
    log.api.info(`POST ${url}`, { fileName: file.name, size: file.size });

    const formData = new FormData();
    formData.append('file', file);

    let res: Response;
    try {
        res = await fetch(url, { method: 'POST', headers: UI_HEADER, body: formData });
    } catch (err) {
        log.api.error(`POST ${url} - network error`, err);
        throw err;
    }

    if (!res.ok) {
        const errorText = await res.text().catch(() => '');
        log.api.error(`POST ${url} - HTTP ${res.status}`, { errorText });
        throw uploadError(res.status, errorText);
    }

    const data = await res.json();
    log.api.timed(`POST ${url} -> ${res.status}`, t, data);
    return data;
}

export async function deleteDocument(id: string): Promise<void> {
    return apiFetch('DELETE', `/documents/${id}`);
}

import type { IndexProgress } from '../utils/documentLibrary.core';
export type { IndexProgress };

export async function getDocumentStatus(id: string, signal?: AbortSignal): Promise<{
    id: string;
    indexing_status: string;
    chunk_count: number;
    is_active: boolean;
    /** Null unless the document is being indexed right now. */
    progress: IndexProgress | null;
}> {
    return apiFetch('GET', `/documents/${id}/status`, undefined, undefined, signal);
}

/**
 * Where a library document opens, at `page` when given. Absolute, so it opens
 * the same in a browser tab and, from the desktop app's file:// page, in the
 * system browser (the shell hands http links to it). Away from the PC only the
 * chat `sessionId` names may open its documents.
 */
export function documentFileUrl(id: string, sessionId?: string | null, page?: number): string {
    const url = new URL(`${getApiBase()}/documents/${encodeURIComponent(id)}/file`, window.location.href);
    if (sessionId) url.searchParams.set('session_id', sessionId);
    if (page) url.hash = `page=${page}`;
    return url.href;
}

export async function cancelIndexing(id: string): Promise<{ cancelled: boolean; id: string }> {
    return apiFetch('POST', `/documents/${id}/cancel`);
}

export async function reindexDocument(id: string): Promise<Document> {
    return apiFetch('POST', `/documents/${id}/reindex`);
}

export async function attachDocument(sessionId: string, documentId: string): Promise<void> {
    return apiFetch('POST', `/sessions/${sessionId}/documents`, { document_id: documentId });
}

export async function detachDocument(sessionId: string, documentId: string): Promise<void> {
    return apiFetch('DELETE', `/sessions/${sessionId}/documents/${documentId}`);
}

// -- File Browser -----------------------------------------------------------------

/** On a paired device, file reads name the chat and see only its folders. */
function withChat(params: URLSearchParams, sessionId?: string | null): URLSearchParams {
    if (sessionId) params.set('session_id', sessionId);
    return params;
}

export async function browseFiles(path?: string, sessionId?: string | null): Promise<BrowseResponse> {
    const params = withChat(new URLSearchParams(path ? { path } : {}), sessionId).toString();
    return apiFetch('GET', `/files/browse${params ? `?${params}` : ''}`);
}

/** Start adding a folder's documents; the server indexes them one at a time as a job. */
export async function startIndexFolder(folderPath: string, recursive: boolean = true): Promise<IndexJob> {
    return apiFetch('POST', '/documents/index-folder', { folder_path: folderPath, recursive });
}

/** How far a folder job has got, file by file. */
export async function getIndexJob(jobId: string): Promise<IndexJob> {
    return apiFetch('GET', `/documents/index-jobs/${encodeURIComponent(jobId)}`);
}

/** The folder jobs the server knows: running ones first, then recent finished ones. */
export async function listIndexJobs(): Promise<{ jobs: IndexJob[] }> {
    return apiFetch('GET', '/documents/index-jobs');
}

/** Stop a folder job: the file it is on and the rest are left; the files already added stay. */
export async function cancelIndexJob(jobId: string): Promise<{ cancelled: boolean; job_id: string }> {
    return apiFetch('POST', `/documents/index-jobs/${encodeURIComponent(jobId)}/cancel`);
}

/** How often a running folder job is asked for its progress. */
export const INDEX_JOB_POLL_MS = 1000;
/** Reports in a row the server may fail to give before the watch gives up. */
export const INDEX_JOB_MAX_MISSED_REPORTS = 30;

/**
 * Follow a folder job until it ends, calling `onProgress` with each report,
 * and resolve with the final one. A report the server can't give (it is
 * restarting, say) is retried on the next tick, up to
 * `INDEX_JOB_MAX_MISSED_REPORTS` in a row; a job it no longer knows rejects.
 */
export async function watchIndexJob(job: IndexJob, onProgress?: (job: IndexJob) => void): Promise<IndexJob> {
    let current = job;
    let missed = 0;
    onProgress?.(current);
    while (current.state === 'running') {
        await new Promise((resolve) => setTimeout(resolve, INDEX_JOB_POLL_MS));
        try {
            current = await getIndexJob(current.job_id);
        } catch (err) {
            if ((err as { httpStatus?: number } | null)?.httpStatus === 404) throw err;
            if (++missed >= INDEX_JOB_MAX_MISSED_REPORTS) throw err;
            continue;
        }
        missed = 0;
        onProgress?.(current);
    }
    return current;
}

/**
 * Add a folder's documents and wait for the job to end. `onProgress` sees each
 * report meanwhile; the result carries the same counts the one-shot call had.
 */
export async function indexFolder(
    folderPath: string,
    recursive: boolean = true,
    onProgress?: (job: IndexJob) => void,
): Promise<IndexFolderResponse> {
    return watchIndexJob(await startIndexFolder(folderPath, recursive), onProgress);
}

export async function openFileOrFolder(path: string, reveal: boolean = true, sessionId?: string): Promise<{ status: string; path: string }> {
    return apiFetch('POST', '/files/open', { path, reveal, session_id: sessionId });
}

/** Open a file in its default app. The server refuses scripts and programs. */
export async function openFileInApp(path: string, sessionId?: string): Promise<{ status: string; path: string }> {
    return apiFetch('POST', '/files/open', { path, launch: true, session_id: sessionId });
}

/** Whether each path still exists and when it last changed (unchecked outside home). */
export async function getFileStatus(paths: string[]): Promise<{
    files: Array<{ path: string; exists?: boolean | null; mtime?: number | null }>;
}> {
    return apiFetch('POST', '/files/status', { paths });
}

interface UploadedFile {
    filename: string;
    original_name: string;
    url: string;
    size: number;
    content_type: string;
    is_image: boolean;
}

/** Without a link the file would be listed as ready but missing from the message. */
function parseUpload(body: string): UploadedFile {
    const data = JSON.parse(body);
    if (typeof data?.url !== 'string' || !uploadName(data.url)) {
        throw new SyntaxError('The upload response has no usable file link.');
    }
    return data;
}

/** Upload a file (image/document) to the server. */
export async function uploadFile(file: File, signal?: AbortSignal): Promise<UploadedFile> {
    const url = `${getApiBase()}/files/upload`;
    const t = log.api.time();
    log.api.info(`POST ${url}`, { fileName: file.name, size: file.size });

    const formData = new FormData();
    formData.append('file', file);

    const res = await fetch(url, {
        method: 'POST',
        headers: UI_HEADER,
        body: formData,
        signal,
    });

    if (!res.ok) {
        const errorText = await res.text().catch(() => '');
        log.api.error(`POST ${url} - HTTP ${res.status}`, { errorText });
        throw uploadError(res.status, errorText);
    }

    const data = parseUpload(await res.text());
    log.api.timed(`POST ${url} -> ${res.status}`, t, data);
    return data;
}

/** Upload a recording, reporting progress: it can take minutes, and fetch cannot say. */
export async function uploadMedia(file: File, onProgress: (percent: number) => void, signal?: AbortSignal): Promise<UploadedFile> {
    const url = `${getApiBase()}/files/upload-media?name=${encodeURIComponent(file.name)}`;
    log.api.info(`POST ${url}`, { fileName: file.name, size: file.size });

    const body = await new Promise<string>((resolve, reject) => {
        const request = new XMLHttpRequest();
        request.open('POST', url);
        for (const [name, value] of Object.entries(UI_HEADER)) request.setRequestHeader(name, value);
        request.upload.onprogress = (event) => {
            if (event.lengthComputable) onProgress(Math.floor((event.loaded / event.total) * 100));
        };
        request.onerror = () => reject(new ApiError(getFriendlyError(0, 'network error'), 0, 'network error', null));
        request.onabort = () => reject(new DOMException('Upload cancelled', 'AbortError'));
        signal?.addEventListener('abort', () => request.abort());
        request.onload = () => {
            if (request.status >= 200 && request.status < 300) {
                resolve(request.responseText);
                return;
            }
            log.api.error(`POST ${url} - HTTP ${request.status}`, { errorText: request.responseText });
            const detail = shownErrorDetail(request.responseText);
            reject(new ApiError(getFriendlyError(request.status, detail), request.status, detail, parseErrorStatus(request.responseText), [], parseErrorBody(request.responseText)));
        };
        request.send(file);
    });
    // Parsing inside onload would leave the upload pending if the response is incomplete.
    return parseUpload(body);
}

// -- File Search & Preview ----------------------------------------------------------

export async function searchFiles(query: string, fileTypes?: string, maxResults?: number, sessionId?: string | null): Promise<{
    results: Array<{ name: string; path: string; size: number; size_display: string; extension: string; modified: string; directory: string }>;
    total: number;
    query: string;
    searched_locations: string[];
    truncated: boolean;
}> {
    const params = new URLSearchParams({ query });
    if (fileTypes) params.set('file_types', fileTypes);
    if (maxResults) params.set('max_results', String(maxResults));
    return apiFetch('GET', `/files/search?${withChat(params, sessionId)}`);
}

export async function previewFile(path: string, lines?: number, sessionId?: string | null): Promise<{
    path: string;
    name: string;
    size: number;
    size_display: string;
    extension: string;
    modified: string;
    is_text: boolean;
    preview_lines: string[];
    total_lines: number | null;
    columns: string[] | null;
    row_count: number | null;
}> {
    const params = new URLSearchParams({ path });
    if (lines) params.set('lines', String(lines));
    return apiFetch('GET', `/files/preview?${withChat(params, sessionId)}`);
}

// -- Mobile Access / Tunnel -------------------------------------------------------

export async function startTunnel(): Promise<TunnelStatus> {
    return apiFetch('POST', '/tunnel/start');
}

export async function stopTunnel(): Promise<{ active: boolean }> {
    return apiFetch('POST', '/tunnel/stop');
}

export async function getTunnelStatus(): Promise<TunnelStatus> {
    return apiFetch('GET', '/tunnel/status');
}

// -- MCP Server Management -------------------------------------------------------

// MCP server configuration moved to the connectors framework (#927):
//   - Catalog tiles  → POST /api/connectors/{id}/configure
//   - Custom servers → an entry in ~/.gaia/mcp_servers.json; CLI and UI in #977
//   - Catalog list   → GET /api/connectors/catalog (filter by type='mcp_server')
// Only read-only runtime endpoints remain:

export async function getMCPRuntimeStatus(): Promise<{ servers: MCPServerStatus[] }> {
    return apiFetch('GET', '/mcp/status');
}

// -- Undo a turn's file changes (#5225) --------------------------------------

export async function listTurnChanges(sessionId: string): Promise<{ turns: TurnChanges[] }> {
    return apiFetch('GET', `/sessions/${encodeURIComponent(sessionId)}/changes`);
}

export async function getTurnDiff(sessionId: string, turnId: string): Promise<{ turn_id: string; files: FileDiff[] }> {
    return apiFetch('GET', `/sessions/${encodeURIComponent(sessionId)}/changes/${encodeURIComponent(turnId)}/diff`);
}

export async function undoTurn(sessionId: string, turnId: string, force = false, originalPaths: string[] = []): Promise<UndoResult> {
    return apiFetch('POST', `/sessions/${encodeURIComponent(sessionId)}/changes/${encodeURIComponent(turnId)}/undo`, {
        force, ...(originalPaths.length ? { original_paths: originalPaths } : {}),
    });
}

export async function getUndoSettings(): Promise<UndoSettings> {
    return apiFetch('GET', '/settings/undo');
}

export async function updateUndoSettings(retentionDays: number, maxMb: number): Promise<UndoSettings> {
    return apiFetch('PUT', '/settings/undo', { retention_days: retentionDays, max_mb: maxMb });
}

// -- Session panel: Environment, Outputs, Changes (#5279): see sessionPanelApi.ts

export * from './sessionPanelApi';
export * from './privacyApi';
