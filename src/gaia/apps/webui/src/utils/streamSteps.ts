// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { getT } from '../i18n/useT';
import type { StreamEvent, AgentStep } from '../types';
import { agentEventToStep as buildStep, statusText as buildStatusText, warningText as warningTextFor } from './streamSteps.core';

export { isProgressTick } from './streamSteps.core';

/** A structured warning's text in the chosen language; see streamSteps.core. */
export function warningText(
    key: string | undefined,
    params: Record<string, string> | undefined,
    fallback: string,
): string {
    return warningTextFor(key, params, fallback, getT());
}

/** A status event's line for the user; known phases are said in their language. */
export function statusText(event: StreamEvent): string {
    return buildStatusText(event, getT());
}

/** Map an SSE agent event to an AgentStep for the UI. */
export function agentEventToStep(event: StreamEvent, stepIdRef: { current: number }): AgentStep | null {
    const step = buildStep(event, stepIdRef, getT());
    if (!step) return null;
    if (event.type === 'tool_start' && event.model_title) {
        return { ...step, modelTitle: true };
    }
    if (event.type === 'plan' && event.stage_statuses) {
        return { ...step, stageStatuses: event.stage_statuses };
    }
    return step;
}
