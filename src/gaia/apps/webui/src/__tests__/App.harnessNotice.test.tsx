// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The Features mode notice belongs to the chat screen: never over first-run setup. */

import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../services/api');

import App from '../App';
import * as api from '../services/api';
import { useChatStore } from '../stores/chatStore';
import { useModelStore } from '../stores/modelStore';
import { AGENT_PROGRAMS } from '../test/setupApiMocks';
import type { HarnessView, SetupCheck } from '../types';

const mocked = vi.mocked(api);

const READY: SetupCheck = { ready: true, steps: [] };
const MISSING: SetupCheck = { ready: false, stage: 'setup', reasons: ['Model Gemma-4-E4B-it-GGUF is not downloaded'], steps: [] };

const LIGHT_UNTOLD = {
    mode: 'light', auto: true, auto_reason: 'ram', recommended: 'light', recommended_reason: 'ram', ram_gb: 16,
    chat_model: 'Qwen3.5 4B', image_reading_available: true, embedder_mb: 780, overrides: {},
    parts: { memory: false, document_search: false, image_reading: false, web: true, skills: false, pictures: false, media: false, email: false, helpers: false, full_model_server: false }, model_off: [], unreliable: {}, measured: true,
    part_ids: ['memory', 'document_search', 'image_reading', 'web', 'skills', 'pictures', 'media', 'email', 'helpers', 'full_model_server'],
    modes: {}, applies_to: {
        memory: ['gaiapy'], document_search: ['gaiapy'], image_reading: ['gaiapy'], web: ['gaiapy'],
        skills: ['gaiapy'], pictures: ['gaiapy', 'gaiacpp'], media: ['gaiapy'], email: ['gaiapy'], helpers: ['gaiacpp'], full_model_server: ['gaiapy'],
    },
    harness: 'gaiapy', saved_mb: 2930, mode_saved_mb: { light: 2930, balanced: 1090, full: 0 }, busy: false, notice: true,
} as unknown as HarnessView;

const TITLE = 'GAIA is running in Light on this PC to save memory.';

beforeEach(() => {
    vi.stubGlobal('EventSource', class {
        close() { /* noop */ }
        addEventListener() { /* noop */ }
    });
    mocked.getActiveModel.mockResolvedValue({ provider: 'lemonade', model: 'Qwen3.5-4B-GGUF', label: 'Qwen3.5 4B', remote: false, is_default: true } as never);
    mocked.getSystemStatus.mockResolvedValue({ lemonade_running: true, initialized: true } as never);
    mocked.listAgents.mockResolvedValue({ agents: [], total: 0 });
    mocked.listSessions.mockResolvedValue({ sessions: [], total: 0 });
    mocked.listAllPermissions.mockResolvedValue({ default_mode: 'ask' as const, sessions: [] });
    mocked.getStartScreen.mockResolvedValue({ cards: [], working_folder: { path: '/w', name: 'w', gaia_folder: false, choosable: true } });
    mocked.listDocuments.mockResolvedValue({ documents: [] } as never);
    mocked.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {} });
    mocked.getTunnelStatus.mockResolvedValue({ active: false } as never);
    mocked.requestWarmUp.mockResolvedValue({ state: 'ready' as const });
    mocked.getWarmUp.mockResolvedValue({ state: 'ready' as const });
    mocked.getHarness.mockResolvedValue(LIGHT_UNTOLD);
    // First-run setup reads these.
    mocked.getSetupPlan.mockRejectedValue(new Error('no plan'));
    mocked.getSetupStatus.mockResolvedValue({ state: 'idle' });
    mocked.getAgentPrograms.mockResolvedValue(AGENT_PROGRAMS);
    mocked.getOnboardingPreflight.mockResolvedValue({
        compatible: true, blockers: [], warnings: [], ram_gb: 32, gpu_name: null, npu_detected: false, disk_free_gb: 100,
    } as never);
    mocked.getLemonadeTarget.mockResolvedValue({
        mode: 'gaia', saved_mode: null, source: 'gaia', base_url: null, saved_base_url: null,
        api_key_stored: false, gaia_installed: false, offer: false, what_gaia_does: '',
    });

    useModelStore.setState({ active: null, error: null, restoreNotice: null });
    useChatStore.setState({
        sessions: [], currentSessionId: null, messages: [], agents: [], pendingPrompt: null, systemStatus: null,
        backendConnected: true, showMemoryDashboard: false, showSchedules: false, settingsSection: null,
    });
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
});

afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
    vi.unstubAllGlobals();
});

async function advance(ms: number) {
    await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
}

const text = () => document.body.textContent ?? '';

describe('the Features mode notice in the app', () => {
    it('shows on the chat screen of a set-up PC, read once', async () => {
        mocked.checkSetup.mockResolvedValue(READY);
        render(<App />);
        await advance(3_000);
        expect(text()).toContain(TITLE);
        expect(mocked.getHarness).toHaveBeenCalledTimes(1);
    });

    it('stays away, unread, while first-run setup is on screen', async () => {
        mocked.checkSetup.mockResolvedValue(MISSING);
        render(<App />);
        await advance(3_000);
        expect(text()).toMatch(/Checking this PC|This PC is checked|This PC can run GAIA/);
        expect(text()).not.toContain(TITLE);
        expect(mocked.getHarness).not.toHaveBeenCalled();
    });
});
