// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../../services/api';
import * as feedbackApi from '../../../services/feedbackApi';
import { useChatStore } from '../../../stores/chatStore';
import { FeedbackIdSettings } from '../FeedbackIdSettings';

vi.mock('../../../services/feedbackApi', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../../services/feedbackApi')>()),
    getFeedbackIdentity: vi.fn(),
    renewFeedbackIdentity: vi.fn(),
    forgetFeedbackIdentity: vi.fn(),
    deleteMyFeedbackReports: vi.fn(),
}));
const mocked = vi.mocked(feedbackApi);

const ID = '1b4e28ba-2fa1-41d2-883f-0016d3cca427';
const NEW_ID = '6f1c2d3e-4b5a-4c6d-8e7f-0123456789ab';

beforeEach(() => {
    vi.clearAllMocks();
    act(() => useChatStore.setState({ locale: 'en' }));
    mocked.getFeedbackIdentity.mockResolvedValue({ id: ID });
});

const sheet = () => screen.getByRole('alertdialog');

describe('FeedbackIdSettings', () => {
    it('says there is no ID yet and offers nothing to change', async () => {
        mocked.getFeedbackIdentity.mockResolvedValue({ id: null });
        render(<FeedbackIdSettings />);
        expect(await screen.findByText('None yet. Sending feedback makes one.')).toBeInTheDocument();
        for (const name of ['New ID', 'Delete ID', 'Delete my reports']) {
            expect(screen.getByRole('button', { name })).toBeDisabled();
        }
    });

    it('shows the ID as plain text, and says what it is for', async () => {
        render(<FeedbackIdSettings />);
        expect(await screen.findByTestId('feedback-id')).toHaveTextContent(ID);
        expect(screen.getByText(/isn't made from anything about you or this PC/)).toBeInTheDocument();
    });

    it('New ID keeps old reports unless the box is ticked, and says past reports keep the old ID', async () => {
        mocked.renewFeedbackIdentity.mockResolvedValue({ id: NEW_ID, deleted: null });
        render(<FeedbackIdSettings />);
        fireEvent.click(await screen.findByRole('button', { name: 'New ID' }));
        expect(within(sheet()).getByText(/changing it doesn't delete them/)).toBeInTheDocument();
        expect(within(sheet()).getByRole('checkbox')).not.toBeChecked();
        await act(async () => { fireEvent.click(within(sheet()).getByRole('button', { name: 'New ID' })); });
        expect(mocked.renewFeedbackIdentity).toHaveBeenCalledWith(false);
        expect(await screen.findByTestId('feedback-id')).toHaveTextContent(NEW_ID);
        expect(screen.getByRole('status')).toHaveTextContent('You have a new feedback ID.');
    });

    it('New ID can delete the old reports first, and says how many went', async () => {
        mocked.renewFeedbackIdentity.mockResolvedValue({ id: NEW_ID, deleted: 3 });
        render(<FeedbackIdSettings />);
        fireEvent.click(await screen.findByRole('button', { name: 'New ID' }));
        fireEvent.click(within(sheet()).getByRole('checkbox'));
        await act(async () => { fireEvent.click(within(sheet()).getByRole('button', { name: 'New ID' })); });
        expect(mocked.renewFeedbackIdentity).toHaveBeenCalledWith(true);
        expect(await screen.findByRole('status')).toHaveTextContent('Deleted 3 reports. You have a new feedback ID.');
    });

    it('Delete ID removes it; the next report makes a new one', async () => {
        mocked.forgetFeedbackIdentity.mockResolvedValue({ id: null, deleted: null });
        render(<FeedbackIdSettings />);
        fireEvent.click(await screen.findByRole('button', { name: 'Delete ID' }));
        await act(async () => { fireEvent.click(within(sheet()).getByRole('button', { name: 'Delete ID' })); });
        expect(mocked.forgetFeedbackIdentity).toHaveBeenCalledWith(false);
        expect(await screen.findByText('None yet. Sending feedback makes one.')).toBeInTheDocument();
    });

    it('Delete my reports asks first, says it cannot be undone, and can be cancelled', async () => {
        render(<FeedbackIdSettings />);
        fireEvent.click(await screen.findByRole('button', { name: 'Delete my reports' }));
        expect(within(sheet()).getByText(/This can't be undone/)).toBeInTheDocument();
        fireEvent.click(within(sheet()).getByRole('button', { name: 'Cancel' }));
        expect(mocked.deleteMyFeedbackReports).not.toHaveBeenCalled();
        expect(screen.queryByRole('alertdialog')).toBeNull();
    });

    it('Delete my reports deletes them and keeps the ID', async () => {
        mocked.deleteMyFeedbackReports.mockResolvedValue({ id: ID, deleted: 1 });
        render(<FeedbackIdSettings />);
        fireEvent.click(await screen.findByRole('button', { name: 'Delete my reports' }));
        await act(async () => { fireEvent.click(within(sheet()).getByRole('button', { name: 'Delete reports' })); });
        expect(await screen.findByRole('status')).toHaveTextContent('Deleted 1 report.');
        expect(screen.getByTestId('feedback-id')).toHaveTextContent(ID);
    });

    it('says why when offline or the server refuses, and keeps the ID', async () => {
        const why = "Couldn't reach amd-gaia.ai to delete your reports (ConnectionError). Check the internet connection and try again; nothing was deleted.";
        mocked.deleteMyFeedbackReports.mockRejectedValue(new ApiError(why, 502, why, null));
        render(<FeedbackIdSettings />);
        fireEvent.click(await screen.findByRole('button', { name: 'Delete my reports' }));
        await act(async () => { fireEvent.click(within(sheet()).getByRole('button', { name: 'Delete reports' })); });
        await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('nothing was deleted'));
        expect(screen.getByTestId('feedback-id')).toHaveTextContent(ID);
    });

    it('shows a hostile ID as text, never as markup', async () => {
        mocked.getFeedbackIdentity.mockResolvedValue({ id: '<img src=x onerror=alert(1)>' });
        const { container } = render(<FeedbackIdSettings />);
        expect(await screen.findByTestId('feedback-id')).toHaveTextContent('<img src=x onerror=alert(1)>');
        expect(container.querySelector('img')).toBeNull();
    });
});
