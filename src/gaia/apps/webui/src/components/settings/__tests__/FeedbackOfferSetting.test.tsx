// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import * as api from '../../../services/api';
import { useChatStore } from '../../../stores/chatStore';
import { SETTINGS } from '../../../test/setupApiMocks';
import { FeedbackOfferSetting } from '../FeedbackOfferSetting';

vi.mock('../../../services/api', async (importOriginal) => ({
    ...await importOriginal<typeof import('../../../services/api')>(),
    getSettings: vi.fn(),
    updateSettings: vi.fn(),
}));
const mocked = vi.mocked(api);
const toggle = () => screen.getByRole('switch', { name: 'Offer to send feedback after an error' });

beforeEach(() => {
    vi.resetAllMocks();
    useChatStore.setState({ locale: 'en' });
    mocked.getSettings.mockResolvedValue({ ...SETTINGS, feedback_after_errors: false });
});

it('turns the offer back on', async () => {
    mocked.updateSettings.mockResolvedValue({ ...SETTINGS, feedback_after_errors: true });
    await act(async () => { render(<FeedbackOfferSetting />); });
    expect(toggle()).not.toBeChecked();
    await act(async () => { fireEvent.click(toggle()); });
    expect(mocked.updateSettings).toHaveBeenCalledExactlyOnceWith({ feedback_after_errors: true });
    expect(toggle()).toBeChecked();
});

it('goes back, and says so, when the choice could not be saved', async () => {
    mocked.updateSettings.mockRejectedValue(new Error('disk is read-only'));
    await act(async () => { render(<FeedbackOfferSetting />); });
    await act(async () => { fireEvent.click(toggle()); });
    expect(toggle()).not.toBeChecked();
    expect(screen.getByRole('alert')).toHaveTextContent('disk is read-only');
});
