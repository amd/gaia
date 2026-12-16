// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { SavedChatsSettings } from '../SavedChatsSettings';
import * as api from '../../../services/api';

vi.mock('../../../services/api', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../../services/api')>();
    return { ...actual, getSavedChats: vi.fn(), updateSavedChats: vi.fn(), clearSavedChats: vi.fn() };
});

const current = { enabled: true, max_gb: 10, chats: 3, bytes: 1.5 * 1024 ** 3 };

async function renderLoaded() {
    render(<SavedChatsSettings />);
    return (await screen.findByLabelText('Use at most (GB)')) as HTMLInputElement;
}

beforeEach(() => {
    vi.mocked(api.getSavedChats).mockReset().mockResolvedValue(current);
    vi.mocked(api.updateSavedChats).mockReset();
    vi.mocked(api.clearSavedChats).mockReset();
});

describe('SavedChatsSettings', () => {
    it('shows the space in use and clears it', async () => {
        vi.mocked(api.clearSavedChats).mockResolvedValue({ ...current, chats: 0, bytes: 0 });
        await renderLoaded();
        expect(screen.getByText('1.5 GB for 3 chats')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Clear' }));
        expect(await screen.findByText('Cleared. Your chats are still here.')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Clear' })).toBeDisabled();
    });

    it('saves the switch and the limit together', async () => {
        vi.mocked(api.updateSavedChats).mockResolvedValue({ ...current, enabled: false, max_gb: 20 });
        const limit = await renderLoaded();
        const save = screen.getByRole('button', { name: 'Save' });
        expect(save).toBeDisabled();
        fireEvent.click(screen.getByRole('checkbox'));
        fireEvent.change(limit, { target: { value: '20' } });
        fireEvent.click(save);
        expect(api.updateSavedChats).toHaveBeenCalledWith(false, 20);
        expect(await screen.findByRole('status')).toHaveTextContent('Saved.');
    });

    it.each(['0', '1001', '1.5', ''])('does not save a limit of "%s"', async (value) => {
        const limit = await renderLoaded();
        fireEvent.change(limit, { target: { value } });
        expect(screen.getByText('Use at most: enter a whole number of GB from 1 to 1,000.')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    });

    it('says why when the files could not be cleared', async () => {
        vi.mocked(api.clearSavedChats).mockRejectedValue(new Error('1 saved chats could not be deleted'));
        await renderLoaded();
        fireEvent.click(screen.getByRole('button', { name: 'Clear' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('could not be deleted');
        expect(screen.getByText('1.5 GB for 3 chats')).toBeInTheDocument();
    });
});
