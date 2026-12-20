// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../../../services/api';
import { useChatStore } from '../../../stores/chatStore';
import { AGENT_PROGRAMS, SETTINGS, withoutGaiacpp } from '../../../test/setupApiMocks';
import type { AgentDownload } from '../../../types';
import { AgentChoice } from '../AgentChoice';

vi.mock('../../../services/api', async (importOriginal) => {
    const real = await importOriginal<typeof api>();
    return { ...real, getAgentPrograms: vi.fn(), updateSettings: vi.fn(), startAgentDownload: vi.fn(), getAgentDownload: vi.fn() };
});

const mockedApi = vi.mocked(api);

const job = (over: Partial<AgentDownload>): AgentDownload => ({ state: 'downloading', bytes_done: 0, bytes_total: 6_800_000, error: null, ...over });

beforeEach(() => {
    vi.clearAllMocks();
    useChatStore.setState({ locale: 'en' });
    mockedApi.getAgentPrograms.mockResolvedValue(AGENT_PROGRAMS);
    mockedApi.updateSettings.mockImplementation(async (body) => ({ ...SETTINGS, ...body }));
});

describe('Agent installation', () => {
    it('shows gaiacpp even with an older listing that includes Python', async () => {
        mockedApi.getAgentPrograms.mockResolvedValue({
            ...AGENT_PROGRAMS,
            programs: [...AGENT_PROGRAMS.programs, { ...AGENT_PROGRAMS.programs[0], id: 'gaiapy' }],
        });
        render(<AgentChoice />);
        expect(await screen.findByText('gaiacpp')).toBeVisible();
        expect(screen.queryByText('gaiapy')).toBeNull();
        expect(screen.queryByRole('radio')).toBeNull();
    });

    it.each(['Download', 'Update'])('%s refreshes the listing without switching agents', async (action) => {
        const listing = withoutGaiacpp();
        if (action === 'Update') Object.assign(listing.programs[0], { installed: true, update_available: true });
        mockedApi.getAgentPrograms.mockResolvedValueOnce(listing);
        mockedApi.startAgentDownload.mockResolvedValue(job({ state: 'done' }));
        render(<AgentChoice />);
        fireEvent.click(await screen.findByRole('button', { name: action + ' gaiacpp' }));
        await waitFor(() => expect(mockedApi.getAgentPrograms).toHaveBeenCalledTimes(2));
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
    });

    it('offers retry after a failed download', async () => {
        mockedApi.getAgentPrograms.mockResolvedValueOnce(withoutGaiacpp());
        mockedApi.startAgentDownload.mockResolvedValueOnce(job({ state: 'failed', error: 'offline' })).mockResolvedValue(job({ state: 'done' }));
        render(<AgentChoice />);
        fireEvent.click(await screen.findByRole('button', { name: 'Download gaiacpp' }));
        fireEvent.click(await screen.findByRole('button', { name: /retry/i }));
        await waitFor(() => expect(mockedApi.startAgentDownload).toHaveBeenCalledTimes(2));
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
    });
});
