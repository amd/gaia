// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { SETTINGS } from '../../../test/setupApiMocks';
import { MemorySettings } from '../MemorySettings';
import * as api from '../../../services/api';
import * as memoryApi from '../../../services/memoryApi';
import { useChatStore } from '../../../stores/chatStore';

vi.mock('../../../services/memoryApi');
vi.mock('../../../services/api', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../../services/api')>()),
    getHarness: vi.fn(),
    // Individual switches have their own tests.
    getSettings: vi.fn(() => new Promise(() => {})),
}));

const mockedApi = vi.mocked(memoryApi);
const REMEMBER = 'Remember across chats';

function memory(enabled: boolean): memoryApi.MemorySettings {
    return { memory_enabled: enabled, mcp_memory_enabled: false, system_discovery_consent: false };
}

beforeEach(() => {
    vi.clearAllMocks();
    useChatStore.setState({ settingsSection: null });
    mockedApi.getMemorySettings.mockResolvedValue(memory(true));
    mockedApi.updateMemorySettings.mockResolvedValue(memory(false));
    // The embedding-model card has its own tests.
    mockedApi.getEmbedder.mockReturnValue(new Promise(() => {}));
    harnessWithMemory(true);
});

/** GET /api/harness answering only what the Memory pane reads. */
function harnessWithMemory(on: boolean) {
    vi.mocked(api.getHarness).mockResolvedValue({ parts: { memory: on } } as Awaited<ReturnType<typeof api.getHarness>>);
}

describe('MemorySettings', () => {
    it('does not save until the current setting is known', () => {
        mockedApi.getMemorySettings.mockReturnValue(new Promise(() => {}));
        render(<MemorySettings />);
        const toggle = screen.getByRole('checkbox', { name: REMEMBER });
        expect(toggle).toBeDisabled();
        fireEvent.click(toggle);
        expect(mockedApi.updateMemorySettings).not.toHaveBeenCalled();
    });

    it('turns memory off through updateMemorySettings, once the save returns', async () => {
        let resolveSave: (value: memoryApi.MemorySettings) => void = () => {};
        mockedApi.updateMemorySettings.mockImplementation(
            () => new Promise((resolve) => { resolveSave = resolve; }),
        );
        render(<MemorySettings />);
        const toggle = await screen.findByRole('checkbox', { name: REMEMBER });
        await waitFor(() => expect(toggle).toBeEnabled());
        expect(toggle).toBeChecked();
        fireEvent.click(toggle);
        await waitFor(() => expect(mockedApi.updateMemorySettings).toHaveBeenCalledExactlyOnceWith({ memory_enabled: false }));
        expect(toggle).toBeChecked();
        expect(toggle).toBeDisabled();
        await act(async () => { resolveSave(memory(false)); });
        await waitFor(() => expect(toggle).not.toBeChecked());
        expect(toggle).toBeEnabled();
    });

    it('turns memory on through updateMemorySettings', async () => {
        mockedApi.getMemorySettings.mockResolvedValue(memory(false));
        mockedApi.updateMemorySettings.mockResolvedValue(memory(true));
        render(<MemorySettings />);
        const toggle = await screen.findByRole('checkbox', { name: REMEMBER });
        await waitFor(() => expect(toggle).toBeEnabled());
        expect(toggle).not.toBeChecked();
        fireEvent.click(toggle);
        await waitFor(() => expect(mockedApi.updateMemorySettings).toHaveBeenCalledExactlyOnceWith({ memory_enabled: true }));
        await waitFor(() => expect(toggle).toBeChecked());
    });

    it('keeps memory on and says why when the save fails', async () => {
        mockedApi.updateMemorySettings.mockRejectedValue(new Error('Memory service is down'));
        render(<MemorySettings />);
        const toggle = await screen.findByRole('checkbox', { name: REMEMBER });
        await waitFor(() => expect(toggle).toBeEnabled());
        fireEvent.click(toggle);
        expect(await screen.findByRole('alert')).toHaveTextContent('Memory service is down');
        expect(toggle).toBeChecked();
        expect(mockedApi.updateMemorySettings).toHaveBeenCalledExactlyOnceWith({ memory_enabled: false });
    });

    it('describes keyword memory without offering another agent', async () => {
        render(<MemorySettings />);
        const notice = screen.getByRole('status');
        expect(notice).toHaveTextContent('GAIA searches chat memory by words.');
        expect(notice.textContent).not.toMatch(/separate memory/i);
        expect(screen.queryByText(/gaiapy|Full-featured/)).toBeNull();
        expect(await screen.findByRole('checkbox', { name: REMEMBER })).toBeEnabled();
    });

    it('exposes native chat summaries and the document embedding device separately from memory', async () => {
        render(<MemorySettings />);
        expect(mockedApi.getEmbedder).toHaveBeenCalledOnce();
        expect(api.getSettings).toHaveBeenCalledOnce();
        expect(screen.getByText('Summarize long chats')).toBeInTheDocument();
        expect(screen.getByRole('region', { name: 'Embedding model' })).toBeInTheDocument();
        expect(await screen.findByRole('checkbox', { name: REMEMBER })).toBeEnabled();
    });

    it('loads learning and chat summaries together and refreshes both on reopening', async () => {
        const read = vi.mocked(api.getSettings);
        read.mockResolvedValueOnce({
            ...SETTINGS, learning_enabled: true, history_compaction: false,
        }).mockResolvedValueOnce({
            ...SETTINGS, learning_enabled: false, history_compaction: true,
        });
        const learning = () => screen.getByRole('switch', { name: 'Learn from experience' });
        const summaries = () => screen.getByRole('switch', { name: 'Summarize long chats' });
        const view = render(<MemorySettings />);
        await waitFor(() => expect(learning()).toBeChecked());
        expect(summaries()).toBeEnabled();
        expect(summaries()).not.toBeChecked();
        expect(read).toHaveBeenCalledOnce();
        view.unmount();

        render(<MemorySettings />);
        await waitFor(() => expect(summaries()).toBeChecked());
        expect(learning()).toBeEnabled();
        expect(learning()).not.toBeChecked();
        expect(read).toHaveBeenCalledTimes(2);
    });

    it('with memory off under Features, says so, keeps the switch but disables it, and opens Features', async () => {
        harnessWithMemory(false);
        render(<MemorySettings />);
        expect(await screen.findByText(/Memory is turned off under Features/)).toBeInTheDocument();
        const toggle = screen.getByRole('checkbox', { name: REMEMBER });
        await waitFor(() => expect(mockedApi.getMemorySettings).toHaveBeenCalled());
        expect(toggle).toBeDisabled();
        fireEvent.click(screen.getByRole('button', { name: 'Open Features' }));
        expect(useChatStore.getState().settingsSection).toBe('features');
    });

    it('with memory on under Features, shows no Features notice', async () => {
        render(<MemorySettings />);
        const toggle = await screen.findByRole('checkbox', { name: REMEMBER });
        await waitFor(() => expect(toggle).toBeEnabled());
        expect(screen.queryByText(/turned off under Features/)).toBeNull();
    });
});
