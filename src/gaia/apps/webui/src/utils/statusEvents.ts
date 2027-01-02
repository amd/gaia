// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A `status` event's effect on the live line and the turn's timeline. */

import { toolRowText } from '../components/AgentActivity';
import { getT } from '../i18n/useT';
import { useChatStore } from '../stores/chatStore';
import type { AutoApprovalMode, StreamEvent } from '../types';
import { RECONNECTING_PHASE } from './constants';
import { agentEventToStep, isProgressTick, statusText } from './streamSteps';
import { AUTO_CHECKED_PHASE, isAutoCheck } from './streamSteps.core';

/** Same as SPEECH_MODEL_DOWNLOADED_PHASE in audio_tools.py. */
const SPEECH_MODEL_DOWNLOADED = 'speech_model_downloaded';

/** Same as COMMAND_OUTPUT_PHASE in live_output.py. */
export const COMMAND_OUTPUT_PHASE = 'command_output';

/** Live phases that are a call's own label or the client's own notice, not the call's progress. */
const CALL_LABEL_PHASES = new Set(['tool', 'waiting', RECONNECTING_PHASE]);

/** A phase sent while a call runs comes from that call's own model calls, not the turn's. */
export function selectToolStatus(s: { livePhase: string | null; liveStatus: string | null }): string | null {
    return s.livePhase && !CALL_LABEL_PHASES.has(s.livePhase) ? s.liveStatus : null;
}

/** Mark the call still running as one that ran without asking; false when none is running. */
function markRunningCallUnasked(mode: AutoApprovalMode): boolean {
    const store = useChatStore.getState();
    const call = [...store.agentSteps].reverse().find((s) => s.type === 'tool');
    if (!call || call.success != null || call.result) return false;
    store.updateLastToolStep({ autoApproved: mode });
    return true;
}

/** Show a phased status on the live line, and fold consecutive progress lines into one timeline step. */
export function applyStatusEvent(event: StreamEvent, stepIdRef: { current: number }): void {
    const store = useChatStore.getState();
    const status = event.status;
    // A command's latest lines belong in its own row, not on the live line.
    if (event.phase === COMMAND_OUTPUT_PHASE) {
        store.setRunningToolOutput(event.lines ?? []);
        return;
    }
    const msg = statusText(event);
    if (event.phase === 'recording_found' && event.section != null) {
        store.addRecordingSection({
            section: event.section,
            sections: event.sections ?? event.section,
            start: event.start ?? '',
            end: event.end ?? '',
            summary: event.summary ?? '',
            items: event.items ?? [],
        });
        return;
    }
    if (event.phase === 'recording' && event.stage != null) {
        store.setRecordingStage(event.stage, {
            state: event.state ?? 0,
            percent: event.percent,
            etaSeconds: event.eta_seconds,
        });
        return;
    }
    if (event.phase === SPEECH_MODEL_DOWNLOADED && msg) {
        // A download the user waited on stays in the turn's steps.
        const done = { label: msg, active: false, success: true, kept: true };
        const last = store.agentSteps[store.agentSteps.length - 1];
        if (last && last.type === 'status' && last.active) store.updateLastAgentStep({ ...done, detail: undefined });
        // It finished inside the running call, so it goes above that call's row, not under it.
        else store.addStepBeforeRunningCall({ id: ++stepIdRef.current, type: 'status', timestamp: Date.now(), ...done });
        store.setLiveStatus(null);
        return;
    }
    if (event.auto_approved && markRunningCallUnasked(event.auto_approved.mode ?? 'full_access')) return;
    if (event.phase === AUTO_CHECKED_PHASE) {
        const call = [...store.agentSteps].reverse().find((s) => s.type === 'tool');
        if (call?.active) store.setLiveStatus(toolRowText(call, getT()), 'tool');
        else store.setLiveStatus(null);
        return;
    }
    if (event.phase && msg) store.setLiveStatus(msg, event.phase);
    // The client's own wait notice is not a step of the turn.
    // Device login codes are live only. Never copy them to the saved timeline.
    if (isAutoCheck(event)) return;
    if (event.phase === 'waiting' || event.phase === 'device_login') return;
    if (isProgressTick(event)) return;
    // "Executing <tool>" repeats tool_start.
    if (msg.toLowerCase().startsWith('executing ')) return;
    if (status !== 'working' && status !== 'warning' && status !== 'info') return;
    const lastStep = store.agentSteps[store.agentSteps.length - 1];
    // A warning is its own row; written over a progress row, the next progress line erases it.
    if (lastStep && lastStep.type === 'status' && lastStep.active && status !== 'warning') {
        store.updateLastAgentStep({ label: msg || 'Working', detail: msg });
        return;
    }
    // Only the label: a thinking step's detail holds the reasoning so far.
    if (lastStep && lastStep.type === 'thinking' && lastStep.active && status !== 'warning') {
        store.updateLastAgentStep({ label: msg || 'Thinking' });
        return;
    }
    const step = agentEventToStep({ ...event, message: msg }, stepIdRef);
    if (step) store.addAgentStep(step);
}
