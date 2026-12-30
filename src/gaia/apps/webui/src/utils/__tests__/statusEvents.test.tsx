// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A warning status the agent raises is a row of its own while the turn runs. */

import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity } from '../../components/AgentActivity';
import { stripIsolates } from '../../i18n/registry';
import { useChatStore } from '../../stores/chatStore';
import type { StreamEvent } from '../../types';
import { applyStatusEvent, selectToolStatus } from '../statusEvents';
import { toolRowText } from '../../components/AgentActivity';
import { statusText } from '../streamSteps';

vi.mock('../../services/api');

const notice = 'MCP servers that could not start: weatherbox (not found).';

beforeEach(() => useChatStore.getState().resetStreaming());
afterEach(() => useChatStore.setState({ locale: 'en' }));

it('shows a warning while the turn runs', () => {
    const ids = { current: 0 };
    applyStatusEvent({ type: 'status', status: 'warning', message: notice } as StreamEvent, ids);

    render(<AgentActivity steps={useChatStore.getState().agentSteps} isActive />);
    expect(screen.getByText(notice)).toBeVisible();
});

it('shows the relayed model reload warning even while a thought is active', () => {
    useChatStore.setState({ locale: 'de' });
    const ids = { current: 0 };
    useChatStore.getState().addAgentStep({
        id: ++ids.current, type: 'thinking', label: 'Thinking', detail: 'Earlier reasoning', active: true, timestamp: 1,
    });
    applyStatusEvent({
        type: 'status', status: 'warning', key: 'live.modelReloading', params: {},
        message: 'The model stopped working and is being loaded again. The request is then sent once more; this can take a few minutes.',
    }, ids);

    const steps = useChatStore.getState().agentSteps;
    expect(steps[0].detail).toBe('Earlier reasoning');
    render(<AgentActivity steps={steps} isActive />);
    expect(screen.getByText(/Das Modell wurde unerwartet beendet und wird neu geladen/)).toBeVisible();
});

it('does not write a warning over the progress row before it', () => {
    const ids = { current: 0 };
    applyStatusEvent({ type: 'status', status: 'working', message: 'Waiting for another chat' } as StreamEvent, ids);
    applyStatusEvent({ type: 'status', status: 'warning', message: notice } as StreamEvent, ids);
    applyStatusEvent({ type: 'status', status: 'working', message: 'Reading your request' } as StreamEvent, ids);

    const warnings = useChatStore.getState().agentSteps.filter((s) => s.success === false);
    expect(warnings.map((s) => s.label)).toEqual([notice]);
    render(<AgentActivity steps={useChatStore.getState().agentSteps} isActive />);
    expect(screen.getByText(notice)).toBeVisible();
});

const downloading = 'Downloading the speech model, one time — 37% of 1.6 GB';

function runningTranscription(ids: { current: number }) {
    useChatStore.getState().addAgentStep({
        id: ++ids.current, type: 'tool', label: 'Using tool', tool: 'transcribe_media', active: true, timestamp: 1,
    });
}

it('shows the speech model download on the running call, as the sidecar relays it', () => {
    const ids = { current: 0 };
    runningTranscription(ids);
    // Relayed: a phase and a message, no `status` field.
    applyStatusEvent({ type: 'status', phase: 'recording', message: 'Audio ready' } as StreamEvent, ids);
    applyStatusEvent({ type: 'status', phase: 'speech_model_download', message: downloading } as StreamEvent, ids);

    const toolStatus = selectToolStatus(useChatStore.getState());
    expect(toolStatus).toBe(downloading);
    render(<AgentActivity steps={useChatStore.getState().agentSteps} isActive toolStatus={toolStatus} />);
    expect(screen.getByText(downloading)).toBeVisible();
    expect(screen.queryByText('Audio ready')).toBeNull();
});

it('keeps the finished download as a step of the turn, above the call still running', () => {
    const ids = { current: 0 };
    runningTranscription(ids);
    applyStatusEvent({ type: 'status', phase: 'speech_model_download', message: downloading } as StreamEvent, ids);
    applyStatusEvent({ type: 'status', phase: 'speech_model_downloaded', message: 'Downloaded the speech model (1.6 GB)' } as StreamEvent, ids);

    const steps = useChatStore.getState().agentSteps;
    // In time order: the download finished before the transcription it was part of (#7865).
    expect(steps.map((s) => [s.type, s.label, s.active])).toEqual([
        ['status', 'Downloaded the speech model (1.6 GB)', false],
        ['tool', 'Using tool', true],
    ]);
    expect(useChatStore.getState().liveStatus).toBeNull();

    const { container } = render(<AgentActivity steps={steps} isActive running toolStatus="Transcribing 14s of audio" />);
    fireEvent.click(container.querySelector('.flow-live-row')!);
    const rows = [...container.querySelectorAll('.flow-card .flow-done, .flow-card .flow-tool')].map((el) => el.className);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toContain('flow-done');
    expect(rows[1]).toContain('flow-tool');
});

const queued = (queue: NonNullable<StreamEvent['queue']>): StreamEvent => ({
    type: 'status',
    status: 'working',
    phase: 'model_queue',
    message: "Waiting for the model — 'gaia' is using it for 'Gemma-4-E4B-it-GGUF' (8s)",
    queue,
});

it('says a wait for the model without the agent id or model file', () => {
    applyStatusEvent(queued({ event: 'queued', holder: 'gaia', waited_s: 8 }), { current: 0 });

    const line = useChatStore.getState().liveStatus ?? '';
    expect(line).toBe('Waiting for the model to be free (8s)');
    expect(line).not.toMatch(/gaia|GGUF/);
});

it('says where the turn stands in line', () => {
    applyStatusEvent(queued({ event: 'queued', holder: 'gaia', position: 2, queue_length: 3, waited_s: 4 }), { current: 0 });

    expect(useChatStore.getState().liveStatus).toBe('Waiting for the model to be free, #2 of 3 in line (4s)');
});

it('says the setup and model-load waits in the interface language, never "another chat"', () => {
    const setup = { type: 'status', status: 'working', phase: 'setup_wait', message: 'backend words' } as StreamEvent;
    const load = { type: 'status', status: 'working', phase: 'model_load_wait', message: 'backend words' } as StreamEvent;

    applyStatusEvent(setup, { current: 0 });
    expect(useChatStore.getState().liveStatus).toBe('Waiting for GAIA to finish setting up');
    applyStatusEvent(load, { current: 0 });
    expect(useChatStore.getState().liveStatus).toBe('Waiting for a model to finish loading');

    useChatStore.setState({ locale: 'ar' });
    applyStatusEvent(setup, { current: 0 });
    expect(stripIsolates(useChatStore.getState().liveStatus ?? '')).toMatch(/^في انتظار أن ينتهي GAIA من الإعداد/);
    applyStatusEvent(load, { current: 0 });
    expect(stripIsolates(useChatStore.getState().liveStatus ?? '')).toMatch(/^في انتظار انتهاء تحميل نموذج/);
});

it('translates gaiacpp reasoning progress and uses singular for 1 word', () => {
    const oneWord = {
        type: 'status',
        phase: 'reasoning',
        words: 1,
        message: 'Reasoning - 1 words so far',
    } as StreamEvent;

    applyStatusEvent(oneWord, { current: 0 });
    expect(useChatStore.getState().liveStatus).toBe('Thinking it through — 1 word so far');

    useChatStore.setState({ locale: 'ar' });
    applyStatusEvent(oneWord, { current: 0 });
    const arOne = stripIsolates(useChatStore.getState().liveStatus ?? '');
    expect(arOne).toBe('جارٍ التفكير في الأمر — كلمة واحدة حتى الآن (Thinking it through — 1 word so far)');
    expect(arOne).not.toContain('1 words');

    applyStatusEvent({
        type: 'status',
        phase: 'reasoning',
        words: 1234,
        message: 'Reasoning - 1234 words so far',
    } as StreamEvent, { current: 0 });
    expect(stripIsolates(useChatStore.getState().liveStatus ?? ''))
        .toBe('جارٍ التفكير في الأمر — الكلمات حتى الآن: 1,234 (Thinking it through — 1,234 words so far)');
});

const unasked = "Full access is on, so GAIA didn't ask first. Running command: ls";

function runningCommand(ids: { current: number }) {
    useChatStore.getState().addAgentStep({
        id: ++ids.current, type: 'tool', label: 'Using tool', tool: 'run_shell_command',
        narration: 'Running command: ls', active: true, timestamp: 1,
    });
}

it('marks a call Full access ran unasked on its own row, not with a second row', () => {
    const ids = { current: 0 };
    runningCommand(ids);
    applyStatusEvent({
        type: 'status', status: 'warning', message: unasked,
        auto_approved: { action: 'run_shell_command', mode: 'full_access' },
    } as StreamEvent, ids);

    const steps = useChatStore.getState().agentSteps;
    expect(steps.map((s) => [s.type, s.autoApproved])).toEqual([['tool', 'full_access']]);
    render(<AgentActivity steps={steps} isActive />);
    fireEvent.click(screen.getByRole('button', { expanded: false }));
    fireEvent.click(document.querySelector('.flow-card .flow-tool-header')!);
    expect(screen.getByText('Ran without asking: Full access was on')).toBeVisible();
    expect(screen.queryByText(unasked)).toBeNull();
});

it('names the mark in the interface language', () => {
    const ids = { current: 0 };
    runningCommand(ids);
    applyStatusEvent({
        type: 'status', status: 'info', message: unasked,
        auto_approved: { action: 'edit_file', mode: 'accept_edits' },
    } as StreamEvent, ids);
    useChatStore.setState({ locale: 'ar' });

    render(<AgentActivity steps={useChatStore.getState().agentSteps} isActive />);
    fireEvent.click(screen.getByRole('button', { expanded: false }));
    fireEvent.click(document.querySelector('.flow-card .flow-tool-header')!);
    expect(document.querySelector('.flow-tool-unasked')?.textContent).toMatch(/نُفّذ دون سؤال: كان قبول التعديلات مفعّلًا/);
});

it('keeps the notice as a row when no call is running to carry it', () => {
    const ids = { current: 0 };
    applyStatusEvent({
        type: 'status', status: 'warning', message: unasked,
        auto_approved: { action: 'run_shell_command', mode: 'full_access' },
    } as StreamEvent, ids);

    const steps = useChatStore.getState().agentSteps;
    expect(steps.map((s) => [s.type, s.label])).toEqual([['status', unasked]]);
});


describe('structured warning statuses (#7116)', () => {
    const warning = {
        type: 'status', status: 'warning',
        message: "Memory is unavailable this session: the embedding model 'embed-model' has not been pulled into Lemonade — Lemonade itself is running and reachable. Restart the agent to retry the download — a running session cannot recover memory on its own. See https://amd-gaia.ai/docs/reference/troubleshooting.",
        key: 'chat.memoryNotPulledRetry',
        params: { model: 'embed-model', detailSuffix: '', url: 'https://amd-gaia.ai/docs/reference/troubleshooting' },
    } as StreamEvent;

    it('renders the key with its params in English', () => {
        expect(statusText(warning)).toBe(
            "Memory is unavailable this session: the embedding model 'embed-model' has not been pulled into Lemonade — Lemonade itself is running and reachable. Restart the agent to retry the download — a running session cannot recover memory on its own. See https://amd-gaia.ai/docs/reference/troubleshooting."
        );
    });

    it('renders the key in Arabic, params preserved', () => {
        useChatStore.setState({ locale: 'ar' });
        const text = stripIsolates(statusText(warning));
        expect(text).toContain('الذاكرة غير متاحة في هذه الجلسة');
        expect(text).toContain('embed-model');
        expect(text).toContain('https://amd-gaia.ai/docs/reference/troubleshooting');
    });

    it('falls back to the backend sentence for a key this build does not know', () => {
        expect(statusText({ ...warning, key: 'chat.futureWarning' })).toBe(warning.message);
    });

    it('shows a structured warning as its translated row', () => {
        const ids = { current: 0 };
        applyStatusEvent(warning, ids);
        const warnings = useChatStore.getState().agentSteps.filter((s) => s.success === false);
        expect(warnings).toHaveLength(1);
        expect(warnings[0].label).toContain("embedding model 'embed-model'");
    });
});

it('renders a saved structured warning from its key, not its English label', () => {
    useChatStore.setState({ locale: 'ar' });
    render(<AgentActivity isActive={false} steps={[{
        id: 1, type: 'status', success: false,
        label: "Memory is unavailable this session: the embedding model 'embed-model' has not been pulled into Lemonade",
        key: 'chat.memoryNotPulledRetry',
        params: { model: 'embed-model', detailSuffix: '', url: 'https://amd-gaia.ai/docs/reference/troubleshooting' },
        timestamp: 1,
    }]} />);
    expect(screen.getByText(/الذاكرة غير متاحة في هذه الجلسة/)).toBeVisible();
});

it('shows a device code only on the live line', () => {
    const message = 'Enter TEST-1234 on GitHub';
    applyStatusEvent({ type: 'status', status: 'working', message, phase: 'device_login' }, { current: 0 });
    const state = useChatStore.getState();
    expect(selectToolStatus(state)).toBe(message);
    expect(state.agentSteps).toHaveLength(0);
});

it('goes back to the running command once Auto has decided, twice in a row', () => {
    const ids = { current: 0 };
    const store = () => useChatStore.getState();
    const checking = 'Checking whether this needs your OK…';
    for (const narration of ['Checking folder sizes', 'Listing files in Downloads']) {
        store().addAgentStep({ id: ++ids.current, type: 'tool', label: 'Using tool', tool: 'bash_execute', narration, active: true, timestamp: 1 });
        applyStatusEvent({ type: 'status', status: 'working', phase: 'auto_check', message: checking }, ids);
        expect(store().liveStatus).toBe(checking);
        applyStatusEvent({ type: 'status', status: 'working', phase: 'auto_checked', message: narration }, ids);

        const call = store().agentSteps[store().agentSteps.length - 1];
        expect(call).toMatchObject({ type: 'tool', narration, active: true });
        expect(store().liveStatus).toBe(toolRowText(call));
        expect(store().liveStatus).toContain(narration);
        expect(selectToolStatus(store())).toBeNull();
        store().updateLastToolStep({ active: false, success: true });
    }
    expect(store().agentSteps.map((s) => s.type)).toEqual(['tool', 'tool']);
});

it("says in the reader's language that the model runs on the CPU, and which group to join", () => {
    useChatStore.setState({ locale: 'de' });
    applyStatusEvent({
        type: 'status', status: 'warning', key: 'chat.gpuBlocked.group',
        params: { model: 'Qwen4-35B-A3B-GGUF', device: '/dev/dri/renderD128', group: 'render' },
        message: 'Qwen4-35B-A3B-GGUF is running on the CPU, so replies are slow.',
    }, { current: 0 });

    render(<AgentActivity steps={useChatStore.getState().agentSteps} isActive />);
    const shown = screen.getByText(/Qwen4-35B-A3B-GGUF läuft auf der CPU/);
    expect(shown).toHaveTextContent('/dev/dri/renderD128');
    expect(shown).toHaveTextContent('Gruppe render');
});
