// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Opening the panel: its code first, then a shell, then the panel, with no loading state in between. */

import { Suspense } from 'react';
import { act, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const fetchPanel = vi.hoisted(() => vi.fn<() => Promise<void>>());
const openTab = vi.hoisted(() => vi.fn());
const focusTab = vi.hoisted(() => vi.fn());

vi.mock('../terminalSessions', () => ({ openTab, focusTab }));
const TAB = { key: 'one', kind: 'user', shellName: 'PowerShell', integrated: true, status: { kind: 'idle' } } as const;

async function load() {
    vi.resetModules();
    // Not vi.mock: resetModules keeps its result, and with it a panel already fetched.
    vi.doMock('../../components/terminal/terminalPanelPage', async () => {
        const { lazyPage } = await import('../../utils/lazyPage');
        return {
            TerminalPanelPage: lazyPage(async () => {
                await fetchPanel();
                return () => <p>Panel</p>;
            }, { warm: false }),
        };
    });
    const { useTerminalStore } = await import('../../stores/terminalStore');
    const { showTerminal, toggleTerminal } = await import('../terminalActions');
    const { TerminalPanelPage } = await import('../../components/terminal/terminalPanelPage');
    const { log } = await import('../../utils/logger');
    openTab.mockImplementation(() => useTerminalStore.getState().addTab({ ...TAB }));
    const Host = () => (useTerminalStore((s) => s.open)
        ? <Suspense fallback={<p>Loading</p>}><TerminalPanelPage /></Suspense>
        : <p>Closed</p>);
    render(<Host />);
    return { store: useTerminalStore, showTerminal, toggleTerminal, error: vi.spyOn(log.ui, 'error').mockImplementation(() => {}) };
}

/** Lets the imports and promises behind a press finish. */
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)); });

beforeEach(() => {
    vi.clearAllMocks();
    fetchPanel.mockReset().mockResolvedValue();
});

it('waits for the terminal module before accepting commands that may print immediately', async () => {
    vi.resetModules();
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    const loading = vi.fn(() => pending);
    vi.doMock('../agentRuns', async () => {
        await loading();
        return { onAgentEvent: vi.fn(), restore: vi.fn() };
    });
    const agentRuns = vi.fn(async () => []);
    vi.stubGlobal('gaiaTerminal', { onAgent: vi.fn(), agentRuns });
    vi.stubGlobal('localStorage', { getItem: () => '1' });
    try {
        const { startAgentTerminal } = await import('../terminalActions');
        startAgentTerminal();
        await vi.waitFor(() => expect(loading).toHaveBeenCalled());
        expect(agentRuns).not.toHaveBeenCalled();
        release();
        await vi.waitFor(() => expect(agentRuns).toHaveBeenCalledWith(true));
    } finally {
        release();
        vi.doUnmock('../agentRuns');
        vi.unstubAllGlobals();
    }
});

describe('opening the terminal panel', () => {
    it('waits for the panel code, then starts one shell and shows the panel without a loading state', async () => {
        let arrive = () => {};
        fetchPanel.mockImplementation(() => new Promise((resolve) => { arrive = resolve; }));
        const { store, showTerminal } = await load();
        let sawLoading = false;
        const watch = new MutationObserver(() => { sawLoading ||= !!screen.queryByText('Loading'); });
        watch.observe(document.body, { childList: true, subtree: true });

        showTerminal();
        await settle();
        expect(fetchPanel).toHaveBeenCalledTimes(1);
        expect(store.getState().open).toBe(false);
        expect(openTab).not.toHaveBeenCalled();

        arrive();
        await settle();
        watch.disconnect();
        expect(screen.getByText('Panel')).toBeInTheDocument();
        expect(sawLoading).toBe(false);
        expect(openTab).toHaveBeenCalledTimes(1);
    });

    it('stays closed and says so in the log when the code fails to load, and opens on the next press', async () => {
        fetchPanel.mockRejectedValueOnce(new Error('chunk missing'));
        const { store, toggleTerminal, error } = await load();
        toggleTerminal();
        await settle();
        expect(store.getState().open).toBe(false);
        expect(openTab).not.toHaveBeenCalled();
        expect(error).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ message: 'chunk missing' }));

        toggleTerminal();
        await settle();
        expect(screen.getByText('Panel')).toBeInTheDocument();
    });

    it('shows the tabs already there again, and starts no other shell', async () => {
        const { store, toggleTerminal } = await load();
        toggleTerminal();
        await settle();
        act(() => toggleTerminal());
        expect(screen.getByText('Closed')).toBeInTheDocument();
        toggleTerminal();
        await settle();
        expect(screen.getByText('Panel')).toBeInTheDocument();
        expect(openTab).toHaveBeenCalledTimes(1);
        expect(focusTab).toHaveBeenLastCalledWith('one');
        expect(store.getState().tabs).toHaveLength(1);
    });
});
