// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../../../services/api';
import { SETTINGS } from '../../../test/setupApiMocks';
import type { Settings } from '../../../types';
import { ChatSummarySetting } from '../ChatSummarySetting';

vi.mock('../../../services/api');
const mockedApi = vi.mocked(api);
const NAME = 'Summarize long chats';

const settings = (over: Partial<Settings> = {}): Settings => ({ ...SETTINGS, ...over });

describe('ChatSummarySetting', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mockedApi.getSettings.mockResolvedValue(settings());
    });

    it('is on by default and saves turning it off', async () => {
        mockedApi.updateSettings.mockResolvedValue(settings({ history_compaction: false }));
        render(<ChatSummarySetting />);
        const toggle = await screen.findByRole('switch', { name: NAME });
        await waitFor(() => expect(toggle).toBeEnabled());
        expect(toggle).toBeChecked();
        fireEvent.click(toggle);
        await waitFor(() => expect(mockedApi.updateSettings).toHaveBeenCalledWith({ history_compaction: false }));
        await waitFor(() => expect(toggle).not.toBeChecked());
    });

    it('says it does not apply in Light mode', async () => {
        mockedApi.getSettings.mockResolvedValue(settings({ history_compaction_light: true }));
        render(<ChatSummarySetting />);
        expect(await screen.findByText(/Not used in Light mode/)).toBeInTheDocument();
    });

    it('locks the switch while the environment variable decides', async () => {
        mockedApi.getSettings.mockResolvedValue(settings({ history_compaction_locked: true }));
        render(<ChatSummarySetting />);
        expect(await screen.findByText(/GAIA_HISTORY_COMPACTION/)).toBeInTheDocument();
        expect(screen.getByRole('switch', { name: NAME })).toBeDisabled();
    });

    it('puts the switch back and shows the error when saving fails', async () => {
        mockedApi.updateSettings.mockRejectedValue(new Error('config.json is read-only'));
        render(<ChatSummarySetting />);
        const toggle = await screen.findByRole('switch', { name: NAME });
        await waitFor(() => expect(toggle).toBeEnabled());
        fireEvent.click(toggle);
        expect(await screen.findByText(/config.json is read-only/)).toBeInTheDocument();
        expect(toggle).toBeChecked();
    });
});
