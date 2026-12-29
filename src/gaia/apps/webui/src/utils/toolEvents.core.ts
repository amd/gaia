// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { CONNECTOR_QUESTION, PATH_ACCESS_TOOL, PROJECT_TRUST_TOOL, pathAccessQuestion, pathAccessTitle, isPathAccessFollowUp } from './permissionPrompts.core';
import type { GaiaNotification } from '../types/agent';
import type { StreamEvent, AgentStep } from '../types';
import type { Translate } from '../i18n/translator';
import { APP_NAME } from './constants';

/** The prompt a re-attach replays for a `permission_request` already known, if any. */
export function knownPermissionPrompt(event: StreamEvent, notifications: readonly GaiaNotification[]): GaiaNotification | undefined {
    return event.confirm_id ? notifications.find((n) => n.id === event.confirm_id) : undefined;
}

/** The notification for a `permission_request` that is not already known. */
export function permissionRequestNotification(
    event: StreamEvent,
    sessionId: string,
    notifications: GaiaNotification[],
    t: Translate,
): GaiaNotification {
    const toolName = event.tool || '';
    const toolLabel = event.tool_label || toolName;
    const connectorTitle = toolName === CONNECTOR_QUESTION ? t('prompt.title.connectorQuestion') : undefined;
    const isPathAccess = toolName === PATH_ACCESS_TOOL;
    const followUp = isPathAccess && isPathAccessFollowUp(notifications, sessionId, event.args);
    // A re-run of a declined call: the backend writes what the card asks; blank is no question.
    const rerunQuestion = typeof event.rerun_question === 'string' && event.rerun_question.trim()
        ? event.rerun_question
        : undefined;
    // A re-run is allowed once or not at all, so no scope is offered for it.
    const scope = rerunQuestion ? undefined : event.always_scope;
    return {
        id: event.confirm_id ?? `perm-${Date.now()}`,
        type: 'permission_request',
        agentId: sessionId,
        sessionId,
        agentName: APP_NAME,
        title: connectorTitle ?? (isPathAccess
            ? pathAccessTitle(event.args, followUp, t)
            : toolName === PROJECT_TRUST_TOOL ? t('prompt.trust.title') : t('prompt.title.tool', { tool: toolLabel })),
        message: connectorTitle ? event.summary || connectorTitle : isPathAccess
            ? pathAccessQuestion(event.args, followUp, t)
            : rerunQuestion
                ?? (toolName === PROJECT_TRUST_TOOL
                    ? t('prompt.trust.ask')
                    : t('prompt.needsOk', { tool: toolLabel })),
        timestamp: Date.now(),
        read: false,
        dismissed: false,
        priority: 'high',
        tool: toolName,
        toolArgs: event.args as Record<string, unknown> | undefined,
        confirmId: event.confirm_id,
        alwaysScope: typeof scope === 'string' ? scope : undefined,
        // Nor is the label for a scope that is not on offer.
        alwaysLabel: rerunQuestion || !(typeof event.always_label === 'string' && event.always_label)
            ? undefined
            : event.always_label,
        changesScope: !rerunQuestion && typeof event.changes_scope === 'string' && event.changes_scope ? event.changes_scope : undefined,
        toolLabel: event.tool_label || undefined,
        // Which connector an MCP call reaches, so the card names it instead of the raw id.
        mcpServer: event.mcp_server,
        mcpServerLabel: event.mcp_server_label,
        mcpTool: event.mcp_tool,
        risk: typeof event.risk === 'string' ? event.risk : undefined,
        rerunQuestion,
        autoReason: typeof event.auto_reason === 'string' && event.auto_reason.trim() ? event.auto_reason.trim() : undefined,
        autoReasonCode: typeof event.auto_reason_code === 'string' && event.auto_reason_code ? event.auto_reason_code : undefined,
        autoReasonDetail: typeof event.auto_reason_detail === 'string' && event.auto_reason_detail.trim() ? event.auto_reason_detail.trim() : undefined,
        // A relayed agent sends a summary of the call instead of its args.
        summary: typeof event.summary === 'string' && event.summary ? event.summary : undefined,
        pathFollowUp: followUp || undefined,
        // No timeout from the backend means it waits; don't invent one.
        timeoutSeconds: event.timeout_seconds,
        expiresAt: typeof event.expires_at === 'number' ? event.expires_at * 1000 : undefined,
    };
}

/** The notification for a tool call that governance policy blocked. */
export function policyAlertNotification(
    event: StreamEvent,
    sessionId: string,
    fallbackId: string,
    t: Translate,
): GaiaNotification & { tool: string } {
    const toolName = event.tool || t('activity.policy.unknownTool');
    const reason =
        event.reason ||
        event.message ||
        event.content ||
        t('activity.policy.defaultReason');
    return {
        id: event.receipt_id ?? fallbackId,
        type: 'policy_alert',
        agentId: sessionId,
        agentName: APP_NAME,
        title: t('activity.policy.blocked', { tool: toolName }),
        message: reason,
        timestamp: Date.now(),
        read: false,
        dismissed: false,
        priority: 'critical',
        tool: toolName,
        decision: event.decision || 'BLOCK',
        reason,
        ruleIds: event.rule_ids ?? [],
        policyVersion: event.policy_version,
        receiptId: event.receipt_id,
    };
}

/** How a gated call ended without running: the user said no, its prompt timed out, GAIA's own rule stopped it, or GAIA turned it down unasked. */
export function denial(event: StreamEvent): 'declined' | 'timedOut' | 'refused' | 'autoDeclined' | null {
    const data = (event.data && typeof event.data === 'object' ? event.data : {}) as {
        status?: unknown;
        timed_out?: unknown;
        denied_by?: unknown;
        declined_by?: unknown;
    };
    const status = event.status ?? data.status;
    if (status !== 'denied') return null;
    if (event.timed_out === true || data.timed_out === true) return 'timedOut';
    if ((event.denied_by ?? data.denied_by) === 'policy') return 'refused';
    return (event.declined_by ?? data.declined_by) === 'agent' ? 'autoDeclined' : 'declined';
}

const windowRegions = [
    'top left', 'top center', 'top right',
    'middle left', 'center', 'middle right',
    'bottom left', 'bottom center', 'bottom right',
];

/** What a `tool_result` adds to the tool step it finishes. */
export function toolResultUpdates(event: StreamEvent): Partial<AgentStep> {
    const updates: Partial<AgentStep> = {
        result: event.summary || event.title || 'Done',
        active: false,
        success: event.success !== false,
        latencyMs: event.latency_ms,
    };
    if (event.tool === 'pc_app' && event.permission_wait_ms != null && event.permission_wait_ms > 0)
        updates.permissionWaitMs = event.permission_wait_ms;
    // A forget result names the memory its call only identified by id.
    if (event.narration) updates.narration = event.narration;
    // Sent only to take a private memory's text off the step.
    if (event.detail) updates.detail = event.detail;
    if (event.tool === 'pc_app' && (event.data as { unconfirmed_change?: unknown } | undefined)?.unconfirmed_change === true) {
        updates.desktopObservation = 'unconfirmed';
        updates.success = false;
    }
    if (event.tool === 'pc_app' && updates.success && event.data && typeof event.data === 'object') {
        const observation = event.data as Record<string, unknown>;
        if (observation.reused === true && observation.running === true && observation.confirmed === true)
            updates.reusedWindow = true;
        if (Array.isArray(observation.results) && observation.results.length === 1 && !observation.more) {
            const props = observation.results[0]?.properties;
            if (props?.source === 'window image' && typeof props.window_region === 'string') {
                const index = windowRegions.indexOf(props.window_region);
                if (index >= 0) updates.windowRegion = index;
            }
        }
        const menuClick = observation.action === 'click' && observation.menu_click === true;
        if (observation.confirmed === true && (menuClick || observation.action === 'expand') && observation.now === 'expanded')
            updates.desktopObservation = 'expanded';
        else if (observation.confirmed === true && (menuClick || observation.action === 'collapse') && observation.now === 'collapsed')
            updates.desktopObservation = 'collapsed';
        else if (observation.confirmed === true && observation.action === 'click' && observation.now === 'selected'
            && (observation.already_selected === undefined || observation.already_selected === false))
            updates.desktopObservation = 'clicked_tab';
        else if (observation.confirmed === true && observation.action === 'reorder' && observation.transferred === true)
            updates.desktopObservation = 'transferred';
        else if (observation.calendar) updates.desktopObservation = 'prices';
        else if (observation.calendar_status === 'loading' || (observation.status === 'loading'
            && observation.app === 'app:managedchrome')) updates.desktopObservation = 'pending';
        else if (observation.flight_search) updates.desktopObservation = 'search';
    }
    const denied = denial(event);
    if (denied) updates[denied] = true;
    if ((event.status ?? (event.data as { status?: unknown } | undefined)?.status) === 'skipped') updates.skipped = true;
    // Pass through structured command output if available
    if (event.command_output) {
        updates.commandOutput = {
            command: event.command_output.command,
            stdout: event.command_output.stdout,
            stderr: event.command_output.stderr,
            returnCode: event.command_output.return_code,
            expectedExit: event.command_output.expected_exit,
            cwd: event.command_output.cwd,
            durationSeconds: event.command_output.duration_seconds,
            truncated: event.command_output.truncated,
        };
    }
    if (event.mcp_output?.text) updates.mcpOutput = event.mcp_output;
    // Pass through retrieval chunks if available
    if (event.result_data?.chunks && event.result_data.chunks.length > 0) {
        updates.retrievalChunks = event.result_data.chunks.map((c) => ({
            id: c.id,
            source: c.source,
            sourcePath: c.sourcePath,
            page: c.page,
            score: c.score,
            preview: c.preview,
            content: c.content,
        }));
    }
    // Pass through file list if available
    if (event.result_data?.type === 'file_list' &&
        (event.result_data as any).files?.length > 0) {
        updates.fileList = {
            files: (event.result_data as any).files,
            total: (event.result_data as any).total ??
                (event.result_data as any).files.length,
        };
    }
    // A relayed result carries it inside `data`.
    const relayed = event.data && typeof event.data === 'object' ? (event.data as { needs_model?: unknown }).needs_model : undefined;
    if ((event.needs_model ?? relayed) === 'vision') updates.needsModel = 'vision';
    return updates;
}
