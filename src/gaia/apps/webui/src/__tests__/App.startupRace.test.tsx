// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The desktop window loads before the backend listens, so the first requests
 * are refused. That is "still starting", not an error: the startup screen stays
 * up until the backend answers, then the chat UI appears with its chats.
 */

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../services/api');

import App from '../App';
import * as api from '../services/api';
import { useChatStore } from '../stores/chatStore';
import { useBackendStore } from '../stores/backendStore';
import { useModelStore } from '../stores/modelStore';
import type { BackendLifecycle } from '../types/agent';
import type { Session, SetupCheck } from '../types';

const mocked = vi.mocked(api);

function session(over: Partial<Session> = {}): Session {
    return {
        id: 'sess-old-0001',
        title: 'Trip planning',
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        model: '',
        system_prompt: null,
        message_count: 4,
        document_ids: [],
        ...over,
    };
}

const realRestart = useBackendStore.getState().restart;
const READY: SetupCheck = { ready: true, steps: [] };

let backendUp = false;
function whenUp<T>(value: T): () => Promise<T> {
    return () => (backendUp ? Promise.resolve(value) : Promise.reject(new TypeError('Failed to fetch')));
}

beforeEach(() => {
    backendUp = false;
    vi.stubGlobal('EventSource', class {
        close() { /* noop */ }
        addEventListener() { /* noop */ }
    });

    mocked.getActiveModel.mockImplementation(whenUp({
        provider: 'local', model: 'Gemma-4-E4B-it-GGUF', label: 'Gemma', remote: false, is_default: true,
    }));
    mocked.checkSetup.mockImplementation(whenUp(READY));
    mocked.getSystemStatus.mockImplementation(whenUp({
        lemonade_running: true, model_loaded: 'Gemma-4-E4B-it-GGUF', initialized: true,
    } as never));
    mocked.listAgents.mockImplementation(whenUp({ agents: [], total: 0 }));
    mocked.listSessions.mockImplementation(whenUp({ sessions: [session()], total: 1 }));
    mocked.listAllPermissions.mockImplementation(whenUp({ default_mode: 'ask' as const, sessions: [] }));
    mocked.getStartScreen.mockImplementation(whenUp({ cards: [], working_folder: { path: '/w', name: 'w', gaia_folder: false, choosable: true } }));
    mocked.listDocuments.mockImplementation(whenUp({ documents: [] } as never));
    mocked.getActiveRuns.mockImplementation(whenUp({ session_ids: [], queued: [], awaiting_user: {} }));
    mocked.getTunnelStatus.mockImplementation(whenUp({ active: false } as never));
    mocked.requestWarmUp.mockImplementation(whenUp({ state: 'ready' as const }));
    mocked.getWarmUp.mockImplementation(whenUp({ state: 'ready' as const }));

    useModelStore.setState({ active: null, error: null, restoreNotice: null });
    useBackendStore.setState({ lifecycle: null, restartError: null, restart: realRestart });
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

describe('startup before the backend listens', () => {
    it('shows "Starting GAIA" until the backend answers, then the chats, with no error on the way', async () => {
        render(<App />);
        const seen: string[] = [];
        for (let t = 0; t < 1_500; t += 250) {
            await advance(250);
            seen.push(text());
        }
        expect(text()).toContain('Starting GAIA');

        backendUp = true;
        for (let t = 0; t < 20_000; t += 250) {
            await advance(250);
            seen.push(text());
        }

        expect(text()).not.toContain('Starting GAIA');
        expect(text()).toContain('Trip planning');
        for (const screen of seen) {
            expect(screen).not.toMatch(/Could not check whether GAIA is set up/);
            expect(screen).not.toMatch(/assistant didn/);
            expect(screen).not.toMatch(/No chats yet/);
            expect(screen).not.toMatch(/Can’t reach GAIA’s assistant/i);
        }
    });

    it('loads suggestions while hidden without waiting for a visible poll', async () => {
        const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
        mocked.getStartScreen.mockImplementation(whenUp({
            cards: [{ skill: 'research-report', title: 'Research a topic', note: 'A cited report', prompt: 'Research: ', needs_input: true }],
            working_folder: { path: '/w', name: 'w', gaia_folder: false, choosable: true },
        }));
        try {
            render(<App />);
            await advance(1_500);
            expect(text()).toContain('Starting GAIA');
            expect(mocked.getStartScreen).not.toHaveBeenCalled();
            backendUp = true;
            await advance(1_500);
            expect(text()).toContain('Trip planning');
            expect(mocked.getStartScreen).toHaveBeenCalledTimes(1);
            visibility.mockReturnValue('visible');
            act(() => { document.dispatchEvent(new Event('visibilitychange')); });
            await advance(0);
            expect(screen.getByRole('group', { name: 'Things to try' })).toHaveTextContent('Research a topic');
            expect(mocked.getStartScreen).toHaveBeenCalledTimes(1);
            expect(text()).not.toMatch(/assistant didn|No chats yet|Could not check whether GAIA is set up/);
        } finally {
            visibility.mockRestore();
        }
    });

    it('does not report empty history when status finishes before the chat list', async () => {
        mocked.listSessions.mockImplementation(() => backendUp
            ? new Promise(resolve => setTimeout(() => resolve({ sessions: [session()], total: 1 }), 1_000))
            : Promise.reject(new TypeError('Failed to fetch')));
        render(<App />);
        await advance(1_500);
        expect(text()).toContain('Starting GAIA');
        backendUp = true;
        await advance(750);
        const list = screen.getByRole('navigation', { name: 'Recent chats' });
        expect(list).not.toHaveTextContent('No chats yet');
        expect(list).toHaveTextContent('Loading');
        expect(screen.getByRole('button', { name: /settings/i })).toBeEnabled();
        mocked.searchSessions.mockResolvedValue({ query: 'trip', results: [] });
        fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'trip' } });
        await advance(250);
        expect(text()).not.toContain('No chats match');
        await advance(1_000);
        expect(list).toHaveTextContent('Trip planning');
        expect(list).not.toHaveTextContent('Loading');
    });

    it('shows an empty list only after a successful read, even after an error', async () => {
        backendUp = true;
        mocked.listSessions.mockRejectedValueOnce(new Error('Server error')).mockResolvedValue({ sessions: [], total: 0 });
        render(<App />);
        await advance(500);
        const list = screen.getByRole('navigation', { name: 'Recent chats' });
        expect(list).not.toHaveTextContent('No chats yet');
        expect(list).toHaveTextContent('Could not load chats');
        await advance(5_000);
        expect(list).toHaveTextContent('No chats yet');
        expect(list).not.toHaveTextContent('Could not load chats');
    });

    it('announces loading and retrying alongside a local row until the server answers', async () => {
        backendUp = true;
        mocked.listSessions.mockImplementationOnce(() =>
            new Promise((_, reject) => setTimeout(() => reject(new Error('Server error')), 1_000)));
        render(<App />);
        await advance(500);
        act(() => useChatStore.getState().addSession(session({ id: 'local', title: 'Fresh chat' })));
        const list = screen.getByRole('navigation', { name: 'Recent chats' });
        expect(list).toHaveTextContent('Fresh chat');
        expect(within(list).getByRole('status')).toHaveTextContent('Loading');
        await advance(600);
        expect(within(list).getByRole('status')).toHaveTextContent('Could not load chats');
        expect(list).toHaveTextContent('Fresh chat');
        await advance(4_000);
        expect(within(list).queryByRole('status')).toBeNull();
        expect(list).toHaveTextContent('Fresh chat');
        expect(list).toHaveTextContent('Trip planning');
    });

    it('does not wait for hung history after a refused launch, or collect overlapping polls', async () => {
        mocked.getSystemStatus.mockImplementation(whenUp({ lemonade_running: true, initialized: false } as never));
        mocked.listSessions.mockImplementation(() => backendUp
            ? new Promise(() => {})
            : Promise.reject(new TypeError('Failed to fetch')));
        render(<App />);
        await advance(1_500);
        backendUp = true;
        await advance(11_000);
        expect(screen.getByLabelText('Message')).toBeEnabled();
        expect(mocked.listSessions).toHaveBeenCalledTimes(2);
        const pending = mocked.listSessions.mock.calls[1][0]!;
        expect(pending.aborted).toBe(false);
        await advance(20_000);
        expect(pending.aborted).toBe(true);
        expect(text()).toContain('Could not load chats');
        mocked.listSessions.mockResolvedValue({ sessions: [session()], total: 1 });
        await advance(5_000);
        expect(text()).toContain('Trip planning');
        expect(text()).not.toContain('Could not load chats');
    });

    it('aborts on unmount and ignores a late result', async () => {
        backendUp = true;
        let finish!: () => void;
        mocked.listSessions.mockImplementationOnce(() => new Promise((resolve) => {
            finish = () => resolve({ sessions: [session()], total: 1 });
        }));
        const { unmount } = render(<App />);
        await advance(500);
        const pending = mocked.listSessions.mock.calls[0][0]!;
        unmount();
        expect(pending.aborted).toBe(true);
        await act(async () => finish());
        await advance(6_000);
        expect(useChatStore.getState().sessions).toEqual([]);
        expect(mocked.listSessions).toHaveBeenCalledTimes(1);
    });

    it('replaces a stalled read on reconnect and ignores its late empty response', async () => {
        backendUp = true;
        let finish!: () => void;
        mocked.listSessions.mockImplementationOnce(() => new Promise((resolve) => {
            finish = () => resolve({ sessions: [], total: 0 });
        }));
        render(<App />);
        await advance(500);
        backendUp = false;
        await advance(5_000);
        backendUp = true;
        await advance(5_000);
        expect(mocked.listSessions.mock.calls[0][0]!.aborted).toBe(true);
        expect(text()).toContain('Trip planning');
        await act(async () => finish());
        expect(text()).toContain('Trip planning');
    });

    it('opens within about a second of a slow backend starting to listen', async () => {
        render(<App />);
        await advance(20_000);
        expect(text()).toContain('Starting GAIA');

        backendUp = true;
        await advance(1_500);
        expect(text()).not.toContain('Starting GAIA');
        expect(text()).toContain('Trip planning');
    });

    it('still shows the setup banner when the backend answers with an HTTP error', async () => {
        backendUp = true;
        mocked.checkSetup.mockRejectedValue(
            Object.assign(new Error('Server error. Please try again.'), { name: 'ApiError', httpStatus: 500, detail: 'boom' }),
        );
        render(<App />);
        await advance(500);
        expect(text()).toMatch(/Could not check whether GAIA is set up: Server error/);
    });

    it('says how long it has been waiting once the start runs past 10 s', async () => {
        vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] });
        render(<App />);
        await advance(9_000);
        expect(text()).toContain('Starting GAIA');
        expect(text()).not.toContain('Still starting');
        await advance(5_000);
        expect(text()).toContain('Starting GAIA');
        expect(text()).toMatch(/Still starting · 1[34] s/);
    });

    it('says the background service did not start when the backend never starts, the error under Details', async () => {
        render(<App />);
        await advance(30_000);
        expect(text()).toContain('Starting GAIA');
        await advance(60_000);
        expect(screen.getByRole('heading', { name: "GAIA's background service didn't start" })).toBeInTheDocument();
        expect(text()).toContain('usually fixes this');
        expect(screen.getByRole('button', { name: 'Check again' })).toBeInTheDocument();
        const details = screen.getByText('Details').closest('details')!;
        expect(details).not.toHaveAttribute('open');
        expect(details.textContent).toContain('Failed to fetch');
        expect(text()).not.toMatch(/Could not check whether GAIA is set up/);
        // Outside the desktop app there is no backend to restart from here.
        expect(screen.queryByRole('button', { name: 'Restart GAIA' })).toBeNull();
    });
});

describe('a desktop app that gave up starting its backend', () => {
    const STOPPED: BackendLifecycle = {
        status: 'stopped', port: null, since: 1, attempt: 0, maxRestarts: 3, nextAttemptAt: null, lastExit: null,
        lastError: "GAIA's backend program is missing, so GAIA can't start: the app's files are incomplete. Reinstall GAIA.",
        apiBase: null,
    };

    it('shows the failure at once with Restart GAIA and the reason, without waiting out the minute', async () => {
        const restart = vi.fn(async () => {
            useBackendStore.setState({ lifecycle: { ...STOPPED, status: 'restarting', lastError: null } });
        });
        useBackendStore.setState({ lifecycle: STOPPED, restart });
        render(<App />);
        await advance(3_000);
        expect(screen.getByRole('heading', { name: "GAIA's background service didn't start" })).toBeInTheDocument();
        expect(screen.getByText('Details').closest('details')!.textContent).toContain("GAIA's backend program is missing");
        fireEvent.click(screen.getByRole('button', { name: 'Restart GAIA' }));
        await advance(100);
        expect(restart).toHaveBeenCalledTimes(1);
        expect(screen.getByRole('button', { name: 'Restarting…' })).toBeDisabled();
    });
});

describe('"Check again" on the failure screen', () => {
    async function bannerAfterNeverStarting() {
        render(<App />);
        await advance(61_000);
        expect(text()).toContain("GAIA's background service didn't start");
    }

    it('answers at once while the backend is still down, instead of waiting another 60 s', async () => {
        await bannerAfterNeverStarting();
        const before = mocked.checkSetup.mock.calls.length;
        fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
        await advance(500);
        expect(text()).toContain("GAIA's background service didn't start");
        await advance(5_000);
        // One click is one request; it does not start a background retry loop.
        expect(mocked.checkSetup.mock.calls.length).toBe(before + 1);
    });

    it('repeated clicks while down each answer once and never stack retry loops', async () => {
        await bannerAfterNeverStarting();
        const before = mocked.checkSetup.mock.calls.length;
        for (let i = 0; i < 3; i++) {
            fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
            await advance(100);
        }
        await advance(10_000);
        expect(mocked.checkSetup.mock.calls.length).toBe(before + 3);
        expect(text()).toContain("GAIA's background service didn't start");
    });

    it('opens the app once the backend is up', async () => {
        await bannerAfterNeverStarting();
        backendUp = true;
        fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
        await advance(500);
        expect(text()).not.toContain("GAIA's background service didn't start");
        expect(text()).toContain('Trip planning');
    });

    it('opens the app on its own when the backend answers late', async () => {
        await bannerAfterNeverStarting();
        backendUp = true;
        await advance(20_000);
        expect(text()).not.toContain("GAIA's background service didn't start");
        expect(text()).toContain('Trip planning');
    });
});
