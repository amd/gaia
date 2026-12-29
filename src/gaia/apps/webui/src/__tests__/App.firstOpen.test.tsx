// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The pages kept out of the startup bundle open in the frame of the click, the first time too. */

import { act, fireEvent, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../services/api');
vi.mock('../utils/lazyPage', async (original) => {
    const real = await original<typeof import('../utils/lazyPage')>();
    return { ...real, warmPages: vi.fn(real.warmPages) };
});

import App from '../App';
import * as api from '../services/api';
import { warmPages } from '../utils/lazyPage';
import { useChatStore } from '../stores/chatStore';
import { useModelStore } from '../stores/modelStore';

const mocked = vi.mocked(api);
const never = () => new Promise<never>(() => {});

beforeEach(() => {
    vi.stubGlobal('EventSource', class {
        close() { /* noop */ }
        addEventListener() { /* noop */ }
    });
    mocked.getActiveModel.mockImplementation(never);
    mocked.checkSetup.mockImplementation(never);
    mocked.getUsage.mockImplementation(never);
    mocked.getSystemStatus.mockResolvedValue({
        lemonade_running: true, model_loaded: 'm', initialized: true, init_state: 'ready',
    } as never);
    mocked.listAgents.mockResolvedValue({ agents: [], total: 0 });
    mocked.listSessions.mockResolvedValue({ sessions: [], total: 0 } as never);
    mocked.listAllPermissions.mockResolvedValue({ default_mode: 'ask', sessions: [] });
    mocked.getStartScreen.mockResolvedValue({ cards: [], working_folder: { path: '/w', name: 'w', gaia_folder: false, choosable: true } });
    mocked.listDocuments.mockResolvedValue({ documents: [] } as never);
    mocked.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {} });
    mocked.getTunnelStatus.mockResolvedValue({ active: false } as never);
    mocked.requestWarmUp.mockResolvedValue({ state: 'ready' });
    mocked.getWarmUp.mockResolvedValue({ state: 'ready' });

    useModelStore.setState({ active: null, error: null, restoreNotice: null });
    useChatStore.setState({
        sessions: [], currentSessionId: null, messages: [], agents: [], pendingPrompt: null, systemStatus: null,
        backendConnected: true, showMemoryDashboard: false, showSchedules: false, settingsSection: null,
    });
});

afterEach(() => {
    vi.clearAllMocks();
    vi.unstubAllGlobals();
});

describe('the first open of a page', () => {
    it.each([['Memory', '.memory-dashboard-page'], ['Usage', '.usage-page'], ['Scheduled', '[role="dialog"]'], ['Documents', '[role="dialog"]']])(
        'shows %s without a loading state once the app is up',
        async (label, page) => {
            const { container } = render(<App />);
            await act(async () => {});
            expect(warmPages).toHaveBeenCalled();
            await act(async () => { await vi.mocked(warmPages).mock.results[0].value; });
            if (label === 'Usage' || label === 'Scheduled') {
                const toggle = container.querySelector('.sb-tools-toggle')!;
                if (toggle.getAttribute('aria-expanded') === 'false') fireEvent.click(toggle);
            }
            const nav = [...container.querySelectorAll<HTMLElement>('.sb-nav-item')].find((b) => b.textContent === label);
            fireEvent.click(nav!);
            // No await: React.lazy holds its fallback for 300 ms here.
            expect(document.querySelector(page)).not.toBeNull();
            await act(async () => {});
        },
    );
});
