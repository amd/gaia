// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatRetentionSettings } from '../ChatRetentionSettings';
import * as api from '../../../services/api';
import { useChatStore } from '../../../stores/chatStore';
import type { Session } from '../../../types';

vi.mock('../../../services/api', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../../services/api')>();
    return { ...actual, getChatRetention: vi.fn(), updateChatRetention: vi.fn(), listSessions: vi.fn() };
});

const DAYS_ERROR = 'Enter a whole number of days from 1 to 3,650.';

async function renderLoaded() {
    render(<ChatRetentionSettings />);
    const toggle = await screen.findByLabelText('Delete chats older than') as HTMLInputElement;
    return {
        toggle,
        days: screen.getByLabelText('Days') as HTMLInputElement,
        save: screen.getByRole('button', { name: 'Save' }),
    };
}

beforeEach(() => {
    vi.mocked(api.getChatRetention).mockReset().mockResolvedValue({ days: 0 });
    vi.mocked(api.updateChatRetention).mockReset();
    vi.mocked(api.listSessions).mockReset().mockResolvedValue({ sessions: [], total: 0 });
});

describe('ChatRetentionSettings', () => {
    it('loads 0 as off, with the days input disabled and nothing to save', async () => {
        const { toggle, days, save } = await renderLoaded();
        expect(toggle).not.toBeChecked();
        expect(days).toBeDisabled();
        expect(save).toBeDisabled();
        expect(screen.getByText(/Off by default/)).toBeInTheDocument();
        expect(screen.getByText(/Pinned chats .* are kept/)).toBeInTheDocument();
        expect(screen.getByText(/can't be recovered/)).toBeInTheDocument();
        expect(screen.getByText(/Nothing changes until you press Save/)).toBeInTheDocument();
    });

    it('loads a saved value as on, with that many days', async () => {
        vi.mocked(api.getChatRetention).mockResolvedValue({ days: 90 });
        const { toggle, days } = await renderLoaded();
        expect(toggle).toBeChecked();
        expect(days).toBeEnabled();
        expect(days.value).toBe('90');
    });

    it('ticking offers 30 days and saving sends the days', async () => {
        vi.mocked(api.updateChatRetention).mockResolvedValue({ days: 14, deleted: 0 });
        const { toggle, days, save } = await renderLoaded();
        fireEvent.click(toggle);
        expect(days).toBeEnabled();
        expect(days.value).toBe('30');
        fireEvent.change(days, { target: { value: '14' } });
        fireEvent.click(save);

        await screen.findByText('Saved. No chat was older than 14 days, so none were deleted.');
        expect(api.updateChatRetention).toHaveBeenCalledWith(14);
        expect(api.listSessions).not.toHaveBeenCalled();
    });

    it.each([
        ['zero', '0'],
        ['above range', '3651'],
        ['decimal', '1.5'],
        ['cleared', ''],
    ])('days %s names the field and does not save', async (_name, value) => {
        const { toggle, days, save } = await renderLoaded();
        fireEvent.click(toggle);
        fireEvent.change(days, { target: { value } });

        const error = screen.getByText(DAYS_ERROR);
        expect(days).toHaveAttribute('aria-invalid', 'true');
        expect(days.getAttribute('aria-describedby')).toBe(error.id);
        expect(save).toBeDisabled();
        fireEvent.click(save);
        expect(api.updateChatRetention).not.toHaveBeenCalled();
    });

    it('rewords a backend 422 on days instead of showing pydantic text', async () => {
        vi.mocked(api.updateChatRetention).mockRejectedValue(new api.ApiError(
            'Input should be less than or equal to 3650', 422,
            'Input should be less than or equal to 3650', null, ['days'],
        ));
        const { toggle, days, save } = await renderLoaded();
        fireEvent.click(toggle);
        fireEvent.click(save);

        await waitFor(() => expect(screen.getByText(DAYS_ERROR)).toBeInTheDocument());
        expect(days).toHaveAttribute('aria-invalid', 'true');
        expect(screen.queryByText(/Input should be/)).toBeNull();
        expect(screen.getByRole('alert')).toHaveTextContent('Not saved. Fix the number of days marked above.');
    });

    it.each([
        [1, 'Saved. Deleted 1 chat older than 30 days.'],
        [4, 'Saved. Deleted 4 chats older than 30 days.'],
    ])('says how many chats it deleted (%i) and drops them from the sidebar', async (deleted, message) => {
        const kept = { id: 'kept', title: 'Kept' } as Session;
        const gone = { id: 'gone', title: 'Gone' } as Session;
        useChatStore.setState({ sessions: [kept, gone] });
        vi.mocked(api.listSessions).mockResolvedValue({ sessions: [kept], total: 1 });
        vi.mocked(api.updateChatRetention).mockResolvedValue({ days: 30, deleted });
        const { toggle, save } = await renderLoaded();
        fireEvent.click(toggle);
        fireEvent.click(save);

        expect(await screen.findByRole('status')).toHaveTextContent(message);
        expect(api.updateChatRetention).toHaveBeenCalledWith(30);
        await waitFor(() => expect(useChatStore.getState().sessions.map((s) => s.id)).toEqual(['kept']));
    });

    it('waits for the next poll to remove chats if the refresh was incomplete', async () => {
        const open = { id: 'open', title: 'Still here' } as Session;
        useChatStore.setState({ sessions: [open] });
        vi.mocked(api.listSessions).mockResolvedValue({ sessions: [], total: 0, partial: true });
        vi.mocked(api.updateChatRetention).mockResolvedValue({ days: 30, deleted: 1 });
        const { toggle, save } = await renderLoaded();
        fireEvent.click(toggle);
        fireEvent.click(save);
        await screen.findByRole('status');
        expect(api.listSessions).toHaveBeenCalled();
        expect(useChatStore.getState().sessions).toEqual([open]);
    });

    it('unticking saves 0 and says chats are kept', async () => {
        vi.mocked(api.getChatRetention).mockResolvedValue({ days: 30 });
        vi.mocked(api.updateChatRetention).mockResolvedValue({ days: 0, deleted: 0 });
        const { toggle, days, save } = await renderLoaded();
        fireEvent.click(toggle);
        expect(days).toBeDisabled();
        fireEvent.click(save);

        await screen.findByText('Saved. Chats are kept until you delete them.');
        expect(api.updateChatRetention).toHaveBeenCalledWith(0);
        expect(toggle).not.toBeChecked();
    });

    it('says when the setting could not be read', async () => {
        vi.mocked(api.getChatRetention).mockRejectedValue(new Error('offline'));
        render(<ChatRetentionSettings />);
        expect(await screen.findByRole('alert')).toHaveTextContent('Could not read the old-chat setting: offline');
        expect(screen.queryByRole('button', { name: 'Save' })).toBeNull();
    });
});
