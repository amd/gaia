// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { GpuDriverStatus } from '../../types/api.gen';
import type { SystemStatus } from '../../types';

vi.mock('../../services/api', () => ({
    setVulkanCoopmat: vi.fn(),
}));

import * as api from '../../services/api';
import { useChatStore } from '../../stores/chatStore';
import { GpuDriverWarning } from '../GpuDriverWarning';

const URL = 'https://www.amd.com/en/support/download/drivers.html';

function driver(over: Partial<GpuDriverStatus> = {}): GpuDriverStatus {
    return {
        gpu: { name: 'AMD Radeon(TM) 8060S Graphics', driver_version: '32.0.12078.30', driver_source: 'wmi', driver_readable: true, os: 'windows' },
        summary: '',
        problem: { id: 'coopmat', symptom: 'crash', known_good_driver: '32.0.13000.1', coopmat_workaround: true, download_url: URL },
        vulkan_coopmat: null,
        gaia_server: true,
        coopmat_off: false,
        workaround_in_effect: false,
        ...over,
    };
}

function withStatus(gpu_driver: GpuDriverStatus | null) {
    useChatStore.setState({ systemStatus: { gpu_driver } as SystemStatus });
}

beforeEach(() => {
    vi.mocked(api.setVulkanCoopmat).mockReset();
    useChatStore.setState({ systemStatus: null });
});

describe('GpuDriverWarning', () => {
    it.each(['chat', 'setup'] as const)('renders nothing without a known problem (%s)', (variant) => {
        withStatus(driver({ problem: null }));
        const { container } = render(<GpuDriverWarning variant={variant} />);
        expect(container).toBeEmptyDOMElement();
    });

    it('renders nothing without any driver status', () => {
        withStatus(null);
        const { container } = render(<GpuDriverWarning variant="chat" />);
        expect(container).toBeEmptyDOMElement();
    });

    it.each(['chat', 'setup'] as const)('offers safe GPU mode on GAIA’s own server (%s)', (variant) => {
        withStatus(driver());
        render(<GpuDriverWarning variant={variant} />);
        expect(screen.getByRole('alert')).toHaveTextContent('Your AMD graphics driver (32.0.12078.30) is known to crash local models on this GPU.');
        expect(screen.getByRole('button', { name: 'Use safe GPU mode' })).toBeInTheDocument();
        expect(screen.getByRole('link', { name: /Get the latest AMD driver/ })).toHaveAttribute('href', URL);
    });

    it('turns safe GPU mode on, shows it is busy, then re-reads status and steps aside', async () => {
        withStatus(driver());
        let finish: (v: never) => void = () => {};
        vi.mocked(api.setVulkanCoopmat).mockReturnValue(new Promise((r) => { finish = r; }));
        const onChanged = vi.fn();
        render(<GpuDriverWarning variant="chat" onChanged={onChanged} />);

        fireEvent.click(screen.getByRole('button', { name: 'Use safe GPU mode' }));
        expect(api.setVulkanCoopmat).toHaveBeenCalledWith('auto');
        expect(screen.getByRole('button', { name: /Restarting the model server/ })).toBeDisabled();

        finish({} as never);
        await waitFor(() => expect(onChanged).toHaveBeenCalledOnce());
        // Worked around: the chat banner goes away before the next poll says so.
        await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
    });

    it('shows the server’s error detail when safe mode fails', async () => {
        withStatus(driver());
        vi.mocked(api.setVulkanCoopmat).mockRejectedValue(new Error('model server did not restart'));
        render(<GpuDriverWarning variant="chat" />);
        fireEvent.click(screen.getByRole('button', { name: 'Use safe GPU mode' }));
        expect(await screen.findByText('Safe GPU mode couldn’t be turned on: model server did not restart')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Use safe GPU mode' })).toBeEnabled();
    });

    it('asks for a driver update, without a toggle, on a server GAIA does not run', () => {
        withStatus(driver({ gaia_server: false }));
        render(<GpuDriverWarning variant="chat" />);
        expect(screen.getByRole('alert')).toHaveTextContent('Update your AMD graphics driver (AMD Software: Adrenalin Edition) to 32.0.13000.1 or newer.');
        expect(screen.queryByRole('button')).toBeNull();
        expect(screen.getByRole('link', { name: /Get the latest AMD driver/ })).toHaveAttribute('href', URL);
    });

    it('keeps the explanation behind a disclosure', () => {
        withStatus(driver());
        const { container } = render(<GpuDriverWarning variant="chat" />);
        const details = container.querySelector('details')!;
        expect(details.open).toBe(false);
        expect(details).toHaveTextContent('turns off a faster GPU math path');
    });

    it('notes a workaround in effect during setup only', () => {
        withStatus(driver({ workaround_in_effect: true, coopmat_off: true }));
        const { container, unmount } = render(<GpuDriverWarning variant="chat" />);
        expect(container).toBeEmptyDOMElement();
        unmount();

        render(<GpuDriverWarning variant="setup" />);
        expect(screen.getByRole('note')).toHaveTextContent('GAIA is using a slower, safe GPU mode until your AMD graphics driver is updated.');
        expect(screen.queryByRole('button')).toBeNull();
        expect(screen.getByRole('link', { name: /Get the latest AMD driver/ })).toHaveAttribute('href', URL);
    });

    it('never names a command or environment variable', () => {
        withStatus(driver({ gaia_server: false }));
        const { container } = render(<GpuDriverWarning variant="setup" />);
        expect(container.textContent).not.toMatch(/gaia init|GGML_|coopmat|--/i);
    });
});

describe('GpuDriverWarning in setup', () => {
    it('switches to the calm note once safe mode is on', async () => {
        withStatus(driver());
        vi.mocked(api.setVulkanCoopmat).mockResolvedValue({} as never);
        render(<GpuDriverWarning variant="setup" />);
        fireEvent.click(screen.getByRole('button', { name: 'Use safe GPU mode' }));
        expect(await screen.findByRole('note')).toHaveTextContent('slower, safe GPU mode');
        expect(screen.queryByRole('alert')).toBeNull();
    });
});
