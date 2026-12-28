// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../../../services/api';
import { SETTINGS } from '../../../test/setupApiMocks';
import type { Settings } from '../../../types';
import { LearningSetting } from '../LearningSetting';

vi.mock('../../../services/api');
const mockedApi = vi.mocked(api);
const NAME = 'Learn from experience';

const settings = (over: Partial<Settings> = {}): Settings => ({ ...SETTINGS, learning_enabled: true, learning_locked: false, ...over });

describe('LearningSetting', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mockedApi.getSettings.mockResolvedValue(settings());
    });

    it('is on by default and saves turning it off', async () => {
        mockedApi.updateSettings.mockResolvedValue(settings({ learning_enabled: false }));
        render(<LearningSetting memoryOn />);
        const toggle = await screen.findByRole('switch', { name: NAME });
        await waitFor(() => expect(toggle).toBeEnabled());
        expect(toggle).toBeChecked();
        fireEvent.click(toggle);
        await waitFor(() => expect(mockedApi.updateSettings).toHaveBeenCalledWith({ learning_enabled: false }));
        await waitFor(() => expect(toggle).not.toBeChecked());
    });

    it('keeps the preference but disables learning while memory is off', async () => {
        render(<LearningSetting memoryOn={false} />);
        const toggle = await screen.findByRole('switch', { name: NAME });
        await waitFor(() => expect(toggle).toBeChecked());
        expect(toggle).toBeDisabled();
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
    });

    it('locks the switch while the environment variable decides', async () => {
        mockedApi.getSettings.mockResolvedValue(settings({ learning_locked: true }));
        render(<LearningSetting memoryOn />);
        expect(await screen.findByText(/GAIA_LEARNING/)).toBeInTheDocument();
        expect(screen.getByRole('switch', { name: NAME })).toBeDisabled();
    });

    it('puts the switch back and shows the error when saving fails', async () => {
        mockedApi.updateSettings.mockRejectedValue(new Error('config.json is read-only'));
        render(<LearningSetting memoryOn />);
        const toggle = await screen.findByRole('switch', { name: NAME });
        await waitFor(() => expect(toggle).toBeEnabled());
        fireEvent.click(toggle);
        expect(await screen.findByText(/config.json is read-only/)).toBeInTheDocument();
        expect(toggle).toBeChecked();
    });
});
