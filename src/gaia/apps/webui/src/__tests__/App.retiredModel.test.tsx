// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// A saved cloud model its provider is retiring: GAIA moves it and says so until dismissed.

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

vi.mock('../services/api');
vi.mock('../services/memoryApi');

import App from '../App';
import * as api from '../services/api';
import * as memoryApi from '../services/memoryApi';
import { resetModelRetryForTests, useModelStore } from '../stores/modelStore';
import { AGENT_PROGRAMS } from '../test/setupApiMocks';

const mocked = vi.mocked(api);
const plain = (el: HTMLElement) => (el.textContent ?? '').replace(/[\u2066-\u2069]/g, '');

beforeEach(() => {
    localStorage.clear();
    resetModelRetryForTests();
    vi.stubGlobal('EventSource', class { close() { /* noop */ } addEventListener() { /* noop */ } });
    useModelStore.setState({ active: null, restoreNotice: null, retiredMove: null });
    mocked.getActiveModel.mockResolvedValue({
        provider: 'fireworks', model: 'fireworks.deepseek-v4p1-flash-1214', label: 'DeepSeek', remote: true, is_default: false,
        restore: {
            status: 'restored', message: null,
            moved_from: 'deepseek-v4p1-flash', moved_to: 'deepseek-v4p1-flash-1214',
        },
    });
    mocked.checkSetup.mockResolvedValue({ ready: true, steps: [] });
    mocked.requestWarmUp.mockResolvedValue({ state: 'ready' });
    mocked.getWarmUp.mockResolvedValue({ state: 'ready' });
    mocked.getStartScreen.mockResolvedValue({ cards: [], working_folder: { path: '/w', name: 'w', gaia_folder: false, choosable: true } });
    mocked.getSetupPlan.mockRejectedValue(new Error('no plan'));
    mocked.getSystemStatus.mockResolvedValue({ lemonade_running: true, model_loaded: 'Gemma-4-E4B-it-GGUF' } as never);
    mocked.listAgents.mockResolvedValue({ agents: [], total: 0 });
    mocked.listSessions.mockResolvedValue({ sessions: [], total: 0 });
    mocked.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {} });
    mocked.getContextUsage.mockResolvedValue({ available: false, reason: 'No answer yet.' });
    mocked.getTunnelStatus.mockResolvedValue({ active: false } as never);
    mocked.getMessages.mockResolvedValue({ messages: [] } as never);
    mocked.listAllPermissions.mockResolvedValue({ default_mode: 'ask', sessions: [] });
    mocked.getOnboardingPreflight.mockResolvedValue({
        compatible: true, blockers: [], warnings: [], ram_gb: 32, gpu_name: null, npu_detected: false, disk_free_gb: 100,
    } as never);
    mocked.getSetupStatus.mockResolvedValue({ state: 'idle' });
    mocked.getAgentPrograms.mockResolvedValue(AGENT_PROGRAMS);
    mocked.getLemonadeTarget.mockResolvedValue({
        mode: 'gaia', saved_mode: null, source: 'gaia', base_url: null, saved_base_url: null,
        api_key_stored: false, gaia_installed: false, offer: false, what_gaia_does: '',
    });
    mocked.listDocuments.mockResolvedValue({ documents: [] } as never);
    mocked.getMessageCount.mockResolvedValue({ count: 0 } as never);
    vi.mocked(memoryApi.getMemorySettings).mockResolvedValue({
        memory_enabled: true, mcp_memory_enabled: false, system_discovery_consent: false,
    });
});

afterEach(() => { resetModelRetryForTests(); vi.unstubAllGlobals(); });

it('names both models, stays put, and does not come back once dismissed', async () => {
    render(<App />);
    const text = 'Fireworks is retiring deepseek-v4p1-flash, so GAIA now uses its replacement, deepseek-v4p1-flash-1214.';
    const notice = await waitFor(() => {
        const found = screen.getAllByRole('status').find((el) => plain(el).includes(text));
        expect(found).toBeDefined();
        return found as HTMLElement;
    });
    await userEvent.click(notice.querySelector('.app-notice-close') as HTMLElement);
    await useModelStore.getState().refresh();
    expect(screen.queryAllByRole('status').some((el) => plain(el).includes('is retiring'))).toBe(false);

    // A reload starts the page's own state over.
    resetModelRetryForTests();
    await useModelStore.getState().refresh();
    expect(useModelStore.getState().retiredMove).toBeNull();
});
