// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DamagedFileScreen } from '../DamagedFileScreen';
import { EngineInstallScreen } from '../EngineInstallScreen';
import { StartupFailed } from '../StartupScreen';
import { useBackendStore } from '../../stores/backendStore';
import type { BackendLifecycle, DamagedFile, DamagedFileRepair } from '../../types/agent';

const CHATS: DamagedFile = { kind: 'chats', path: 'C:\\Users\\you\\.gaia\\chat\\gaia_chat.db', reason: 'database disk image is malformed' };
const SETTINGS: DamagedFile = { kind: 'settings', path: '/home/you/.gaia/config.json', reason: 'it is not valid JSON' };
const KEPT = 'C:\\Users\\you\\.gaia\\chat\\gaia_chat.damaged-20261221-131500.db';

function mountBridge(repair: () => Promise<DamagedFileRepair>) {
    const repairDamaged = vi.fn(repair);
    window.gaiaAPI = { backend: { repairDamaged, restart: vi.fn() } } as never;
    return repairDamaged;
}

const click = (name: string) => act(async () => { fireEvent.click(screen.getByRole('button', { name })); });

beforeEach(() => useBackendStore.setState({ lifecycle: null, restartError: null, openingAfterRepair: false }));
afterEach(() => {
    delete (window as { gaiaAPI?: unknown }).gaiaAPI;
    delete (window as { gaiaInstall?: unknown }).gaiaInstall;
});

describe('DamagedFileScreen', () => {
    it('names the chat list, and repairs nothing until asked', () => {
        const repair = mountBridge(async () => ({ kind: 'chats', keptAt: KEPT, chats: 3, messages: 30 }));
        const { container } = render(<DamagedFileScreen file={CHATS} onOpen={() => {}} />);
        expect(screen.getByRole('heading', { name: "GAIA's chat list is damaged" })).toBeInTheDocument();
        expect(container).toHaveTextContent("Restarting or reinstalling GAIA won't fix it.");
        expect(container).not.toHaveTextContent('usually fixes this');
        expect(repair).not.toHaveBeenCalled();
    });

    it('says what came back and where the old file is, then opens GAIA', async () => {
        mountBridge(async () => ({ kind: 'chats', keptAt: KEPT, chats: 12, messages: 120 }));
        const onOpen = vi.fn();
        const { container } = render(<DamagedFileScreen file={CHATS} onOpen={onOpen} />);
        await click('Repair the chat list');
        expect(container).toHaveTextContent('Chats recovered: 12. Messages recovered: 120.');
        expect(container).toHaveTextContent(KEPT);
        expect(onOpen).not.toHaveBeenCalled();
        await click('Open GAIA');
        expect(onOpen).toHaveBeenCalledTimes(1);
    });

    it('says plainly when no chat came back', async () => {
        mountBridge(async () => ({ kind: 'chats', keptAt: KEPT, chats: 0, messages: 0 }));
        const { container } = render(<DamagedFileScreen file={CHATS} onOpen={() => {}} />);
        await click('Repair the chat list');
        expect(container).toHaveTextContent('No chats could be recovered, so your chat list starts empty.');
    });

    it('keeps the button after a failed repair and shows why', async () => {
        mountBridge(async () => { throw new Error("Error invoking remote method 'backend:repair-damaged': Error: No space left on device"); });
        const { container } = render(<DamagedFileScreen file={CHATS} onOpen={() => {}} />);
        await click('Repair the chat list');
        expect(container).toHaveTextContent("The repair didn't finish. Nothing was deleted.");
        expect(container).toHaveTextContent('No space left on device');
        expect(container).not.toHaveTextContent('invoking remote method');
        expect(screen.getByRole('button', { name: 'Repair the chat list' })).not.toBeDisabled();
    });

    it('opens GAIA at once when another window repaired it first', async () => {
        mountBridge(async () => ({ kind: 'settings', keptAt: null, chats: 0, messages: 0 }));
        const onOpen = vi.fn();
        render(<DamagedFileScreen file={SETTINGS} onOpen={onOpen} />);
        await click('Start with default settings');
        expect(onOpen).toHaveBeenCalledTimes(1);
    });
});

it('damaged settings during an update get their own screen, not the network advice', async () => {
    mountBridge(async () => ({ kind: 'settings', keptAt: '/home/you/.gaia/config.damaged-1.json', chats: 0, messages: 0 }));
    const retry = vi.fn(async () => true);
    window.gaiaInstall = {
        onProgress: () => () => {},
        retry,
        status: async () => ({
            phase: 'failed', stage: 'agent-refresh', percent: null, message: '',
            error: { stage: 'agent-refresh', reason: null, message: SETTINGS.reason, logTail: [], damagedFile: SETTINGS },
        }),
    } as never;
    const { container } = render(<EngineInstallScreen />);
    expect(await screen.findByRole('heading', { name: "GAIA's settings file is damaged" })).toBeInTheDocument();
    expect(container).not.toHaveTextContent('internet connection');
    await click('Start with default settings');
    await click('Open GAIA');
    expect(retry).toHaveBeenCalledTimes(1);
});

it('the start after a repair shows the launch wait, not a failure', async () => {
    const state = { status: 'restarting', lastError: null, damagedFile: null, apiBase: null } as unknown as BackendLifecycle;
    window.gaiaAPI = { backend: { restart: async () => state } } as never;
    await act(async () => { await useBackendStore.getState().openAfterRepair(); });
    render(<StartupFailed error="refused" onCheckAgain={() => {}} />);
    expect(screen.queryByRole('heading')).toBeNull();
    expect(screen.getByRole('status')).toHaveTextContent('Starting GAIA');
    act(() => useBackendStore.getState().apply({ ...state, status: 'stopped' }));
    expect(screen.getByRole('heading', { name: "GAIA's background service didn't start" })).toBeInTheDocument();
});
