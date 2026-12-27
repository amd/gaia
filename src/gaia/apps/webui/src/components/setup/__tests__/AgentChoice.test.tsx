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
            current: 'gaiapy',
            programs: [...AGENT_PROGRAMS.programs, { ...AGENT_PROGRAMS.programs[0], id: 'gaiapy' }],
        });
        render(<AgentChoice />);
        expect(await screen.findByText('gaiacpp')).toBeVisible();
        expect(screen.queryByText('gaiapy')).toBeNull();
        expect(screen.queryByRole('radio')).toBeNull();
    });

    it('identifies a checkout build without guessing its size or offering a download', async () => {
        mockedApi.getAgentPrograms.mockResolvedValueOnce({
            ...AGENT_PROGRAMS,
            programs: [{ ...AGENT_PROGRAMS.programs[0], size_bytes: null, from_checkout: true }],
        });
        render(<AgentChoice />);
        expect(await screen.findByText('Built from this checkout')).toBeVisible();
        expect(document.querySelector('.agent-choice-size')).toBeNull();
        expect(screen.queryByRole('button')).toBeNull();
    });

    it('reports a failed lookup without offering an unverified download', async () => {
        mockedApi.getAgentPrograms.mockRejectedValueOnce(new Error('Service unavailable.'));
        render(<AgentChoice />);
        expect(await screen.findByRole('alert')).toHaveTextContent('Service unavailable.');
        expect(screen.queryByRole('button')).toBeNull();
    });

    it('explains a missing release in the chosen language without offering Python', async () => {
        const listing = withoutGaiacpp('a raw error from the server');
        listing.programs[0].unavailable_code = 'no_release';
        mockedApi.getAgentPrograms.mockResolvedValueOnce(listing);
        useChatStore.setState({ locale: 'ar' });
        render(<AgentChoice />);
        expect(await screen.findByText('gaiacpp')).toBeVisible();
        const section = screen.getByRole('region');
        // The two languages can be in separate spans. Each explanation should occur once.
        expect(section.textContent?.match(/هذا الإصدار/g)).toHaveLength(1);
        expect(section.textContent?.match(/Update GAIA/g)).toHaveLength(1);
        expect(section).not.toHaveTextContent(/a raw error|gaiapy/i);
        expect(screen.queryByRole('button')).toBeNull();
    });

    it('offers an update even if the installed version could not be read', async () => {
        mockedApi.getAgentPrograms.mockResolvedValueOnce({
            ...AGENT_PROGRAMS,
            programs: [{ ...AGENT_PROGRAMS.programs[0], update_available: true, can_download: true }],
        });
        render(<AgentChoice />);
        expect(await screen.findByRole('button', { name: 'Update gaiacpp' })).toBeVisible();
        expect(screen.getByText(/from another GAIA release/)).toBeVisible();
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

    it('follows an existing download through completion without changing settings', async () => {
        mockedApi.getAgentPrograms.mockResolvedValueOnce({ ...withoutGaiacpp(), download: job({ bytes_done: 2_720_000 }) });
        mockedApi.getAgentDownload.mockResolvedValueOnce(job({ state: 'done', bytes_done: 6_800_000 }));
        render(<AgentChoice />);
        expect(await screen.findByRole('progressbar', { name: /gaiacpp/ })).toHaveAttribute('aria-valuenow', '40');
        await waitFor(() => expect(mockedApi.getAgentPrograms).toHaveBeenCalledTimes(2), { timeout: 4000 });
        expect(screen.queryByRole('progressbar')).toBeNull();
        expect(screen.queryByRole('button')).toBeNull();
        expect(mockedApi.startAgentDownload).not.toHaveBeenCalled();
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
    });

    it('offers retry if GAIA restarts in the middle of a download', async () => {
        mockedApi.getAgentPrograms.mockResolvedValueOnce(withoutGaiacpp());
        mockedApi.startAgentDownload.mockResolvedValueOnce(job({ bytes_done: 2_720_000 }));
        mockedApi.getAgentDownload.mockResolvedValueOnce(AGENT_PROGRAMS.download);
        render(<AgentChoice />);
        fireEvent.click(await screen.findByRole('button', { name: 'Download gaiacpp' }));
        const alert = await screen.findByRole('alert', {}, { timeout: 4000 });
        expect(alert).toHaveTextContent("Fast and light didn't download.");
        expect(alert).toHaveTextContent('The download stopped because GAIA restarted.');
        expect(screen.getByRole('button', { name: /Retry/ })).toBeVisible();
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
    });
});
