// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AddMenu } from '../AddMenu';
import { DraftMemoryChip, PrivateChip, useDraftPrivateItem } from '../PrivateChip';
import { addMenuRow, pickFromAddMenu } from '../../test/addMenu';
import { useChatStore } from '../../stores/chatStore';
import * as memoryApi from '../../services/memoryApi';
import { log } from '../../utils/logger';

vi.mock('../../services/memoryApi');
const getSettings = vi.mocked(memoryApi.getMemorySettings);

function memory(enabled: boolean) {
    return { memory_enabled: enabled, mcp_memory_enabled: false, system_discovery_consent: false };
}

/** A new chat's plus menu with its Private row, and the chip it puts in the box. */
function Privacy() {
    const item = useDraftPrivateItem();
    const on = useChatStore((s) => s.draftPrivate);
    return (
        <>
            <AddMenu groups={[[item]]} onPicked={() => {}} />
            <PrivateChip on={on} onOff={() => useChatStore.getState().setDraftPrivate(false)} />
            <DraftMemoryChip memory={item.memory} checking={item.checking} />
        </>
    );
}

const CHIP = { name: 'Memory for this chat: Private' };
const reopenSettings = () => {
    act(() => useChatStore.setState({ settingsSection: 'memory' }));
    act(() => useChatStore.setState({ settingsSection: null }));
};

beforeEach(() => {
    vi.clearAllMocks();
    useChatStore.setState({ draftPrivate: false, settingsSection: null });
    getSettings.mockResolvedValue(memory(true));
});

describe('a private new chat', () => {
    it('is chosen from a menu that says what it does, and shows as a chip that turns it off', async () => {
        render(<Privacy />);
        const row = await addMenuRow('Private chat');
        expect(row).toHaveAttribute('aria-pressed', 'false');
        expect(row).toHaveAccessibleDescription('Not saved to memory, not even its first message.');
        expect(screen.queryByRole('button', CHIP)).not.toBeInTheDocument();

        await userEvent.click(row);
        expect(useChatStore.getState().draftPrivate).toBe(true);
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
        const chip = screen.getByRole('button', CHIP);
        expect(chip).toHaveTextContent('Private');
        expect(chip).toHaveClass('is-on');

        await userEvent.click(chip);
        expect(useChatStore.getState().draftPrivate).toBe(false);
        expect(screen.queryByRole('button', CHIP)).not.toBeInTheDocument();
    });

    it('is disabled, and says why, when memory is turned off in Settings', async () => {
        getSettings.mockResolvedValue(memory(false));
        render(<Privacy />);
        const row = await addMenuRow('Private chat');
        await waitFor(() => expect(row).toBeDisabled());
        expect(row).toHaveAccessibleDescription(/is off in Settings/i);
    });

    it('allows Private while another window may have turned Memory back on', async () => {
        getSettings.mockResolvedValueOnce(memory(false));
        render(<Privacy />);
        await screen.findByRole('button', { name: 'Remember across chats: off' });
        let resolve!: () => void;
        getSettings.mockImplementationOnce(() => new Promise(done => { resolve = () => done(memory(true)); }));
        act(() => { window.dispatchEvent(new Event('focus')); });
        expect(screen.queryByRole('button', { name: 'Remember across chats: off' })).not.toBeInTheDocument();
        const choice = await addMenuRow('Private chat');
        expect(choice).toBeEnabled();
        await userEvent.click(choice);
        await act(async () => resolve());
        expect(useChatStore.getState().draftPrivate).toBe(true);
    });

    it('checks again after Settings and keeps the visible chip stable during focus', async () => {
        render(<Privacy />);
        const on = { name: 'Remember across chats: on' };
        expect(await screen.findByRole('button', on)).toBeVisible();
        let finish!: () => void;
        getSettings.mockImplementationOnce(() => new Promise(resolve => { finish = () => resolve(memory(true)); }));
        reopenSettings();
        expect(screen.queryByRole('button', on)).not.toBeInTheDocument();
        await act(async () => finish());
        expect(screen.getByRole('button', on)).toBeVisible();
        let late!: () => void;
        getSettings.mockImplementationOnce(() => new Promise(resolve => { late = () => resolve(memory(true)); }));
        const chip = screen.getByRole('button', on);
        act(() => { window.dispatchEvent(new Event('focus')); });
        expect(screen.getByRole('button', { name: /Checking whether GAIA/ })).toBe(chip);
        expect(chip).toHaveAttribute('aria-busy', 'true');
        getSettings.mockResolvedValueOnce(memory(false));
        act(() => { window.dispatchEvent(new Event('focus')); });
        expect(await screen.findByRole('button', { name: 'Remember across chats: off' })).toBeVisible();
        await act(async () => late());
        expect(screen.queryByRole('button', on)).not.toBeInTheDocument();
    });

    it('picks up memory being switched off once Settings closes', async () => {
        render(<Privacy />);
        expect(await addMenuRow('Private chat')).toBeEnabled();
        getSettings.mockResolvedValue(memory(false));
        reopenSettings();
        await waitFor(async () => expect(await addMenuRow('Private chat')).toBeDisabled());
    });

    it('drops a Private choice once memory is switched off, so the next chat is not silently private', async () => {
        render(<Privacy />);
        await pickFromAddMenu('Private chat');
        expect(useChatStore.getState().draftPrivate).toBe(true);

        getSettings.mockResolvedValue(memory(false));
        reopenSettings();
        await waitFor(() => expect(useChatStore.getState().draftPrivate).toBe(false));
        expect(screen.queryByRole('button', CHIP)).not.toBeInTheDocument();

        // Memory back on: the menu and the draft agree the chat is not private.
        getSettings.mockResolvedValue(memory(true));
        reopenSettings();
        await waitFor(async () => expect(await addMenuRow('Private chat')).toBeEnabled());
        expect(await addMenuRow('Private chat')).toHaveAttribute('aria-pressed', 'false');
        expect(useChatStore.getState().draftPrivate).toBe(false);
    });

    it('drops a Private choice left over from before the screen opened with memory off', async () => {
        useChatStore.setState({ draftPrivate: true });
        getSettings.mockResolvedValue(memory(false));
        render(<Privacy />);
        await waitFor(() => expect(useChatStore.getState().draftPrivate).toBe(false));
    });

    it('keeps a Private choice while memory is on', async () => {
        useChatStore.setState({ draftPrivate: true });
        render(<Privacy />);
        const chip = await screen.findByRole('button', CHIP);
        await act(async () => { await Promise.resolve(); });
        expect(chip).toHaveTextContent('Private');
        expect(useChatStore.getState().draftPrivate).toBe(true);
    });

    it('says it does not know when the memory setting cannot be read, and still works', async () => {
        const logged = vi.spyOn(log.ui, 'error').mockImplementation(() => {});
        getSettings.mockRejectedValue(new Error('backend down'));
        render(<Privacy />);
        const row = await addMenuRow('Private chat');
        await waitFor(() => expect(row).toHaveAccessibleDescription(/couldn't read the memory setting/i));
        expect(logged).toHaveBeenCalledWith(expect.stringMatching(/memory setting/i), expect.any(Error));

        await userEvent.click(row);
        expect(screen.getByRole('button', CHIP)).toHaveTextContent('Private');
        expect(useChatStore.getState().draftPrivate).toBe(true);
        logged.mockRestore();
    });

    it('drops a stale "couldn\'t read" once a later read succeeds', async () => {
        vi.spyOn(log.ui, 'error').mockImplementation(() => {});
        getSettings.mockRejectedValueOnce(new Error('backend down'));
        render(<Privacy />);
        const row = await addMenuRow('Private chat');
        await waitFor(() => expect(row).toHaveAccessibleDescription(/couldn't read/i));
        reopenSettings();
        await waitFor(() => expect(row).toHaveAccessibleDescription(/Not saved to memory/));
    });
});

describe('whether a new chat will be remembered, said without opening anything', () => {
    it('says memory is on, and its menu makes the chat private', async () => {
        render(<Privacy />);
        await userEvent.click(await screen.findByRole('button', { name: 'Remember across chats: on' }));
        expect(screen.getByRole('button', { name: /Remember this chat/ })).toHaveAttribute('aria-pressed', 'true');
        await userEvent.click(screen.getByRole('button', { name: /^Private chat/ }));
        expect(useChatStore.getState().draftPrivate).toBe(true);
        // One statement at a time: the Private chip takes over.
        expect(screen.getByRole('button', CHIP)).toBeInTheDocument();
        expect(screen.queryByText(/Remember across chats/)).not.toBeInTheDocument();
    });

    it('says memory is off, and opens the setting', async () => {
        getSettings.mockResolvedValue(memory(false));
        render(<Privacy />);
        await userEvent.click(await screen.findByRole('button', { name: 'Remember across chats: off' }));
        expect(useChatStore.getState().settingsSection).toBe('memory');
    });

    it('says it does not know when the setting cannot be read, never that memory is on', async () => {
        const logged = vi.spyOn(log.ui, 'error').mockImplementation(() => {});
        getSettings.mockRejectedValue(new Error('backend down'));
        render(<Privacy />);
        expect(screen.queryByText(/Remember across chats/)).not.toBeInTheDocument();
        await userEvent.click(await screen.findByRole('button', { name: 'Remember across chats: unknown' }));
        await userEvent.click(screen.getByRole('button', { name: /^Private chat/ }));
        expect(useChatStore.getState().draftPrivate).toBe(true);
        logged.mockRestore();
    });
});
