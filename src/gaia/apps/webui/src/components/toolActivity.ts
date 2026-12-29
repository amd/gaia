// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { getT } from '../i18n/useT';
import { useChatStore } from '../stores/chatStore';
import type { AgentStep, StreamEvent } from '../types';
import { toolResultUpdates } from '../utils/toolEvents';
import { toolRowText } from './AgentActivity';

/** Call after adding the step so the timeline and the live line agree. */
export function startToolActivity(step: AgentStep, tool: StreamEvent['tool']): void {
    const store = useChatStore.getState();
    store.setLiveStatus(toolRowText(step, getT()), 'tool');
    // Relayed agents can load a skill without a separate skill_use event.
    if (tool === 'load_skill') store.addSkillStep(null);
}

function latestTool(): AgentStep | undefined {
    const steps = useChatStore.getState().agentSteps;
    for (let i = steps.length - 1; i >= 0; i--) {
        if (steps[i].type === 'tool') return steps[i];
    }
}

/** Return true for an event that belongs to an existing tool step. */
export function applyToolUpdate(event: StreamEvent): boolean {
    if (event.type !== 'tool_args' && event.type !== 'tool_end' && event.type !== 'tool_result') return false;
    // A status or thinking step may have arrived since the tool began.
    const { updateLastToolStep, appendCard, livePhase, setLiveStatus } = useChatStore.getState();
    if (event.type === 'tool_args') {
        // Preserve the initial label for an empty argument object.
        const hasArgs = !!event.args && Object.keys(event.args).length > 0;
        const detail = event.detail || (hasArgs ? JSON.stringify(event.args) : '');
        updateLastToolStep({
            ...(detail ? { detail } : {}),
            ...(event.narration ? { narration: event.narration } : {}),
            ...(event.model_title ? { modelTitle: true } : {}),
        }, event.tool);
        if (event.narration && livePhase === 'tool') {
            // The updated row contains the narration we just applied.
            const store = useChatStore.getState();
            const tool = latestTool();
            if (tool?.active && (!event.tool || event.tool === tool.tool) && store.livePhase === 'tool') {
                store.setLiveStatus(toolRowText(tool, getT()), 'tool');
            }
        }
        return true;
    }

    // Keep a newer model phase or another running tool on screen.
    if (livePhase === 'tool' && (!event.tool || event.tool === latestTool()?.tool)) setLiveStatus(null);
    if (event.type === 'tool_end') {
        updateLastToolStep({ active: false, success: event.success !== false, liveOutput: undefined }, event.tool);
    } else {
        if (typeof event.render === 'string' && event.render.length > 0) {
            appendCard({ render: event.render, data: event.data });
        }
        updateLastToolStep(toolResultUpdates(event), event.tool);
    }
    return true;
}
