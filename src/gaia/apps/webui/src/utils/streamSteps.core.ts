// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { getLocale, isolate, type MessageKey } from '../i18n/registry';
import type { Translate } from '../i18n/translator';
import { PROGRESS_TICK_PREFIX } from './constants';
import type { StreamEvent, AgentStep } from '../types';

/** The backend's periodic "Model is processing... (Ns)" tick; the live line beside GAIA's name already times that wait. */
export function isProgressTick(event: StreamEvent): boolean {
    return event.type === 'status' && event.status === 'working' && !event.phase
        && (event.message ?? '').startsWith(PROGRESS_TICK_PREFIX);
}

/** Status phase for a tool approval nobody answered in time. */
export const CONFIRM_TIMEOUT_PHASE = 'confirm_timeout';

/** A status event's line for the user; the tool-list re-read is said in their language. */
export function statusText(event: StreamEvent, t: Translate): string {
    if (event.phase === CONFIRM_TIMEOUT_PHASE) return t('activity.confirmTimedOut');
    if (event.phase === 'loading_tools') return t('chat.loadingTools');
    if (event.phase === 'setup_wait') return t('chat.setupWait');
    if (event.phase === 'model_load_wait') return t('chat.modelLoadWait');
    if (event.phase === 'queued' && typeof event.queue_position === 'number') {
        return t('chat.status.queuedGpu', { position: isolate(String(event.queue_position), 'ltr') });
    }
    if (event.phase === 'model_queue' && event.queue) return queueText(event.queue, t);
    if (event.phase === 'reasoning' && typeof event.words === 'number') {
        return t.plural('chat.reasoningWords', event.words, { n: event.words.toLocaleString('en-US') });
    }
    // A structured warning (#7116): render its key in the user's language, and
    // fall back to the backend's English sentence for a key this build lacks.
    return warningText(event.key, event.params, (event.message || '').trim(), t);
}

/** A structured warning's text: its key in the user's language when this build
 * knows it, otherwise the backend's English sentence. Shared by the live
 * stream (`statusText`) and saved steps drawn from history alike. */
export function warningText(
    key: string | undefined,
    params: Record<string, string> | undefined,
    fallback: string,
    t: Translate,
): string {
    if (key && key in getLocale(t.locale).messages) {
        return t(key as MessageKey, params);
    }
    return fallback;
}

function queueText(queue: NonNullable<StreamEvent['queue']>, t: Translate): string {
    const seconds = String(Math.floor(queue.waited_s ?? 0));
    if (queue.event === 'granted') return t('chat.modelQueue.granted', { seconds });
    const length = queue.queue_length ?? 1;
    if (length > 1 && queue.position != null) {
        return t('chat.modelQueue.waitingInLine', { position: String(queue.position), length: String(length), seconds });
    }
    if (!queue.holder && queue.scope !== 'process') return t('chat.modelQueue.priority', { seconds });
    return t('chat.modelQueue.waiting', { seconds });
}

/** Map an SSE agent event to an AgentStep for the UI. */
export function agentEventToStep(event: StreamEvent, stepIdRef: { current: number }, t: Translate): AgentStep | null {
    const id = ++stepIdRef.current;
    const ts = Date.now();

    switch (event.type) {
        case 'thinking':
            return {
                id, type: 'thinking', label: t('activity.thinking'),
                detail: event.content, active: true, timestamp: ts,
            };
        case 'commentary':
            return {
                id, type: 'commentary', label: t('activity.commentary'),
                detail: event.content, active: false, timestamp: ts,
            };
        case 'tool_start':
            return {
                id, type: 'tool',
                // Label is determined by AgentActivity based on tool name
                label: t('tool.default.active'),
                tool: event.tool,
                detail: event.detail,
                narration: event.narration,
                active: true, timestamp: ts,
                mcpServer: event.mcp_server,
                mcpServerLabel: event.mcp_server_label,
                mcpTool: event.mcp_tool,
            };
        case 'skill_use':
            return {
                id, type: 'tool', label: t('tool.default.active'), tool: 'use_skill',
                detail: event.skill, narration: t('activity.usingSkill', { name: isolate(event.skill ?? '', 'ltr') }),
                active: false, success: true, timestamp: ts,
            };
        case 'plan':
            return {
                id, type: 'plan', label: t('activity.createdPlan'),
                planSteps: event.steps, planNarrations: event.step_narrations,
                currentStep: event.current_step, active: false,
                success: true, timestamp: ts,
            };
        case 'step':
            return {
                id, type: 'status',
                label: event.total
                    ? t('cards.stepOf', { n: String(event.step), total: String(event.total) })
                    : t('cards.stepTitle', { n: String(event.step) }),
                active: true, timestamp: ts,
            };
        case 'status':
            if (event.message?.startsWith('Agent: ')) return null;
            return {
                id, type: 'status',
                label: statusText(event, t) || event.status || t('activity.working'),
                active: event.status === 'working',
                ...(event.status === 'warning' ? { success: false } : {}),
                // The server's raw English line, for the Details disclosure.
                ...(event.phase === CONFIRM_TIMEOUT_PHASE && event.message ? { detail: event.message } : {}),
                timestamp: ts,
            };
        case 'agent_error':
            return {
                id, type: 'error', label: t('activity.detail.error'),
                detail: event.content, success: false,
                active: false, timestamp: ts,
            };
        case 'policy_alert': {
            const toolName = event.tool || t('activity.policy.unknownTool');
            const reason =
                event.reason ||
                event.message ||
                event.content ||
                t('activity.policy.defaultReason');
            return {
                id,
                type: 'policy_alert',
                label: t('activity.policy.blockedTool', { tool: toolName }),
                detail: reason,
                tool: toolName,
                decision: event.decision || 'BLOCK',
                reason,
                ruleIds: event.rule_ids ?? [],
                policyVersion: event.policy_version,
                receiptId: event.receipt_id,
                success: false,
                active: false,
                timestamp: ts,
            };
        }
        default:
            return null;
    }
}
