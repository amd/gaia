// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Opening or closing a main-area page cross-fades: the page being left stays, hidden from assistive tech, until its exit ends.

import { act, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DURATION, EXIT_MARGIN } from '../components/motion/spec';

vi.mock('../services/api');
vi.mock('../services/memoryApi');
vi.mock('../components/MemoryDashboard', () => ({
    MemoryDashboard: () => <div data-testid="memory-page">Memory</div>,
}));
vi.mock('../components/SkillsPage', () => ({
    SkillsPage: () => <div data-testid="skills-page">Skills</div>,
}));


import App from '../App';
import * as api from '../services/api';
import * as memoryApi from '../services/memoryApi';
import { useChatStore } from '../stores/chatStore';
import { useModelStore } from '../stores/modelStore';

const mocked = vi.mocked(api);
beforeEach(() => {
    // App opens an SSE channel on mount; jsdom has no EventSource.
    vi.stubGlobal('EventSource', class {
        close() { /* noop */ }
        addEventListener() { /* noop */ }
    });

    mocked.getActiveModel.mockResolvedValue({
        provider: 'local', model: 'Gemma-4-E4B-it-GGUF', label: 'Gemma', remote: false, is_default: true,
    });
    mocked.checkSetup.mockResolvedValue({ ready: true, steps: [] });
    mocked.requestWarmUp.mockResolvedValue({ state: 'ready' });
    mocked.getStartScreen.mockResolvedValue({ cards: [], working_folder: { path: '/w', name: 'w', gaia_folder: false, choosable: true } });
    mocked.getSetupPlan.mockRejectedValue(new Error('no plan'));
    mocked.getSystemStatus.mockResolvedValue({
        lemonade_running: true,
        model_loaded: 'Gemma-4-E4B-it-GGUF',
    } as never);
    mocked.listAgents.mockResolvedValue({ agents: [], total: 0 });
    mocked.listSessions.mockResolvedValue({ sessions: [], total: 0 });
    mocked.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {} });
    mocked.getContextUsage.mockResolvedValue({ available: false, reason: 'No answer yet.' });
    mocked.getTunnelStatus.mockResolvedValue({ active: false } as never);
    mocked.createSession.mockRejectedValue(new Error('not used'));
    mocked.getMessages.mockResolvedValue({ messages: [] } as never);
    mocked.getPermissions.mockResolvedValue({ session_id: 'sess-new-0001', mode: 'ask', grants: [] });
    mocked.setPermissionMode.mockResolvedValue({ session_id: 'sess-new-0001', mode: 'full_access', grants: [] });
    mocked.listAllPermissions.mockResolvedValue({ default_mode: 'ask', sessions: [] });
    mocked.sendMessageStream.mockImplementation(() => new AbortController());
    mocked.getOnboardingPreflight.mockResolvedValue({
        compatible: true, blockers: [], warnings: [], ram_gb: 32, gpu_name: null, npu_detected: false, disk_free_gb: 100,
    } as never);
    mocked.getSetupStatus.mockResolvedValue({ state: 'idle' });
    mocked.getLemonadeTarget.mockResolvedValue({
        mode: 'gaia', saved_mode: null, source: 'gaia', base_url: null, saved_base_url: null,
        api_key_stored: false, gaia_installed: false, offer: false, what_gaia_does: '',
    });
    // ChatView's mount effects chain off these; auto-mocked they return undefined.
    mocked.listDocuments.mockResolvedValue({ documents: [] } as never);
    mocked.getMessageCount.mockResolvedValue({ count: 0 } as never);
    vi.mocked(memoryApi.getMemorySettings).mockResolvedValue({
        memory_enabled: true, mcp_memory_enabled: false, system_discovery_consent: false,
    });

    useModelStore.setState({ active: null, error: null, restoreNotice: null });
    useChatStore.setState({
        sessions: [], currentSessionId: null, messages: [], agents: [], pendingPrompt: null,
        draftPermissionMode: 'ask', defaultPermissionMode: 'ask', showMemoryDashboard: false, showSchedules: false, showSkills: false, settingsSection: null,
        draftDocumentIds: [], draftPrivate: false, locale: 'en',
    });
});

let consoleError: ReturnType<typeof vi.spyOn>;
beforeEach(() => {
    consoleError = vi.spyOn(console, 'error').mockImplementation(() => {});
});

afterEach(() => {
    consoleError.mockRestore();
    vi.clearAllMocks();
    vi.unstubAllGlobals();
});

const EXIT_MS = DURATION.fast + EXIT_MARGIN;

describe('main-area page switch', () => {
    it('cross-fades from the chat to the Memory page and back', async () => {
        render(<App />);
        const box = await screen.findByLabelText('Message');
        await waitFor(() => expect(box).toBeEnabled());

        act(() => useChatStore.getState().setShowMemoryDashboard(true));
        // The chat is still there, hidden from assistive tech, while it fades out.
        expect(screen.getByLabelText('Message').closest('[aria-hidden="true"]')).not.toBeNull();
        expect(await screen.findByTestId('memory-page')).toBeInTheDocument();
        await waitFor(() => expect(screen.queryByLabelText('Message')).not.toBeInTheDocument(), { timeout: EXIT_MS + 1000 });

        act(() => useChatStore.getState().setShowMemoryDashboard(false));
        expect(screen.getByTestId('memory-page').closest('[aria-hidden="true"]')).not.toBeNull();
        expect(await screen.findByLabelText('Message')).toBeInTheDocument();
        await waitFor(() => expect(screen.queryByTestId('memory-page')).not.toBeInTheDocument(), { timeout: EXIT_MS + 1000 });
    });

    it('cross-fades into the Skills page and back out when it closes', async () => {
        render(<App />);
        const box = await screen.findByLabelText('Message');
        await waitFor(() => expect(box).toBeEnabled());

        act(() => useChatStore.getState().setShowSkills(true));
        expect(screen.getByLabelText('Message').closest('[aria-hidden="true"]')).not.toBeNull();
        expect(await screen.findByTestId('skills-page')).toBeInTheDocument();
        await waitFor(() => expect(screen.queryByLabelText('Message')).not.toBeInTheDocument(), { timeout: EXIT_MS + 1000 });

        act(() => useChatStore.getState().setShowSkills(false));
        expect(screen.getByTestId('skills-page').closest('[aria-hidden="true"]')).not.toBeNull();
        expect(await screen.findByLabelText('Message')).toBeInTheDocument();
        await waitFor(() => expect(screen.queryByTestId('skills-page')).not.toBeInTheDocument(), { timeout: EXIT_MS + 1000 });
    });
});
