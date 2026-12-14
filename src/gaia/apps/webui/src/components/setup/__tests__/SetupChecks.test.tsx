// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { PreflightReport, SetupPlan, SetupRunStatus } from '../../../types';
import { SetupChecks } from '../SetupChecks';
import { COLD_BIG } from './fixtures';

const HARDWARE = {
    compatible: true, blockers: [], warnings: [], ram_gb: 96, gpu_name: 'AMD Radeon 8060S',
    npu_detected: true, disk_free_gb: 399.6, lemonade_running: true,
} as unknown as PreflightReport;

const DOWN: SetupPlan = {
    ...COLD_BIG(),
    lemonade: { mode: 'gaia', url: null, reachable: false },
    memory_gb: null,
    capacity_gb: null,
};
const row = (name: string) => screen.getByText(name).closest('li') as HTMLElement;

function show(over: { hardware?: PreflightReport | null; hardwareError?: string | null; plan?: SetupPlan | null; serverRun?: SetupRunStatus | null; awaitingChoice?: boolean } = {}) {
    render(<SetupChecks hardware={null} hardwareError={null} plan={null} serverRun={null} {...over} />);
}

describe('Checking this PC', () => {
    it('keeps the failed first row\'s label in the same wrapper as every other row', () => {
        show({ hardwareError: 'timed out' });
        const failed = row('Processor, GPU and NPU');
        expect(failed).toHaveClass('is-failed');
        expect(failed.querySelector(':scope > .setup-result-label')).not.toBeNull();
        expect(failed.querySelector(':scope > .setup-result-value')).toHaveTextContent('timed out');
        expect(row('Memory for models').querySelector(':scope > .setup-result-label')).not.toBeNull();
    });

    it('shows the server check as a question, not work, while it waits on the user', () => {
        show({ hardware: HARDWARE, plan: DOWN, awaitingChoice: true });
        const server = row('Model server');
        expect(server).toHaveClass('is-question');
        expect(server).toHaveTextContent('Choose below');
        expect(server.querySelector('.spin')).toBeNull();
    });

    it('says it waits for the user instead of a count that stops moving', () => {
        show({ hardware: HARDWARE, plan: DOWN, awaitingChoice: true });
        expect(screen.getByText('Waiting for your choice below')).toBeInTheDocument();
        expect(screen.queryByText(/Checks done/)).toBeNull();
        expect(screen.queryByText('40%')).toBeNull();
    });

    it('starts with the hardware being read and the server waiting its turn', () => {
        show();
        expect(row('Processor, GPU and NPU')).toHaveClass('is-active');
        expect(row('Memory for models')).toHaveClass('is-active');
        expect(row('Model server')).toHaveClass('is-waiting');
        expect(screen.getByText('Checks done: 0 of 5')).toBeInTheDocument();
    });

    it('fills in what it found and counts the finished checks', () => {
        show({ hardware: HARDWARE, plan: DOWN });
        expect(row('Processor, GPU and NPU')).toHaveTextContent('AMD Radeon 8060S · Ryzen AI NPU');
        expect(row('Memory for models')).toHaveClass('is-active');
        expect(row('Memory for models')).not.toHaveTextContent('GB');
        expect(row('Disk space')).toHaveTextContent('400 GB free');
        expect(row('Model server')).toHaveClass('is-active');
        expect(screen.getByText('Checks done: 2 of 5')).toBeInTheDocument();
        expect(screen.getByRole('progressbar', { name: 'Check this PC' })).toHaveAttribute('value', '40');
    });

    it('keeps the memory row waiting when the server is awaiting a user choice', () => {
        show({ hardware: HARDWARE, plan: DOWN, awaitingChoice: true });
        expect(row('Memory for models')).toHaveClass('is-waiting');
        expect(row('Memory for models')).not.toHaveTextContent('GB');
    });

    it('folds into one line once every check passed, which opens to each check', () => {
        show({ hardware: HARDWARE, plan: COLD_BIG() });
        expect(screen.getByRole('status')).toHaveTextContent('All 5 checks passed');
        expect(screen.queryByText('Memory')).toBeNull();
        const toggle = screen.getByRole('button', { name: 'All 5 checks passed' });
        expect(toggle).toHaveAttribute('aria-expanded', 'false');
        fireEvent.click(toggle);
        expect(toggle).toHaveAttribute('aria-expanded', 'true');
        expect(row('Disk space')).toHaveTextContent('400 GB free');
        expect(row('Model server')).not.toHaveTextContent('Running');
        expect(row('Model server')).toHaveTextContent("GAIA's own");
        expect(row('Models for this PC')).toHaveTextContent(/\d+ available, \d+ already here/);
    });

    it('says which Lemonade answered and whose it is, not that it is running', () => {
        const plan = (mode: 'gaia' | 'external') => ({
            ...COLD_BIG(), lemonade: { mode, url: 'http://localhost:13305/api/v1', reachable: true }, system: { lemonade_version: '2026.44.1' },
        }) as unknown as SetupPlan;
        const { unmount } = render(<SetupChecks hardware={HARDWARE} hardwareError={null} plan={plan('gaia')} serverRun={null} />);
        fireEvent.click(screen.getByRole('button', { name: 'All 5 checks passed' }));
        expect(row('Model server')).toHaveTextContent("Lemonade 2026.44.1 · GAIA's own");
        unmount();
        render(<SetupChecks hardware={HARDWARE} hardwareError={null} plan={plan('external')} serverRun={null} />);
        fireEvent.click(screen.getByRole('button', { name: 'All 5 checks passed' }));
        expect(row('Model server')).toHaveTextContent('Lemonade 2026.44.1 · Yours');
    });

    it('shows the same model capacity as the next setup screen, not the OS-visible RAM', () => {
        // 128 GB installed with 64 GB set aside for the GPU: the backend reports decimal GB (63.6 GB usable),
        // while setup chooses models from its 103.1 decimal GB model-memory capacity, shown here in binary GB.
        const plan = { ...DOWN, capacity_gb: 103.1 } as SetupPlan;
        show({ hardware: { ...HARDWARE, ram_gb: 63.6 }, plan });
        expect(row('Memory for models')).toHaveTextContent('96.0 GB');
    });

    it('shows the OS figure, like the next screen, when the server answered but could not size memory', () => {
        const plan = { ...COLD_BIG(), capacity_gb: null, memory_gb: null } as SetupPlan;
        show({ hardware: { ...HARDWARE, ram_gb: 63.6 }, plan });
        fireEvent.click(screen.getByRole('button', { name: 'All 5 checks passed' }));
        expect(row('Memory for models')).toHaveTextContent('59.2 GB');
    });

    // Product bug #9584: a dead server read as a PC short of memory.
    it('leaves memory unchecked, not failed, when only the server failed', () => {
        show({ hardware: HARDWARE, plan: DOWN, serverRun: { state: 'failed', server_only: true, steps: [] } });
        const memory = row('Memory for models');
        expect(memory).toHaveClass('is-unchecked');
        expect(memory).not.toHaveClass('is-failed');
        expect(memory).toHaveTextContent('Checked once the model server answers');
        expect(memory).not.toHaveTextContent('GB');
        expect(row('Model server')).toHaveClass('is-failed');
        expect(screen.getByText('Checks done: 2 of 5')).toBeInTheDocument();
    });

    it('does not pass the GPU and NPU check before a server could report them', () => {
        const unread = { ...HARDWARE, gpu_name: null, npu_detected: null, lemonade_running: false } as PreflightReport;
        show({ hardware: unread, plan: DOWN });
        expect(row('Processor, GPU and NPU')).toHaveClass('is-active');
        expect(row('Disk space')).toHaveClass('is-done');
        expect(screen.getByText('Checks done: 1 of 5')).toBeInTheDocument();
    });

    it('leaves the GPU and NPU unchecked, not failed, when the server failed', () => {
        const unread = { ...HARDWARE, gpu_name: null, npu_detected: null, lemonade_running: false } as PreflightReport;
        show({ hardware: unread, plan: DOWN, serverRun: { state: 'failed', server_only: true, steps: [] } });
        const device = row('Processor, GPU and NPU');
        expect(device).toHaveClass('is-unchecked');
        expect(device).toHaveTextContent('Checked once the model server answers');
        expect(row('Memory for models')).toHaveClass('is-unchecked');
        expect(screen.getByText('Checks done: 1 of 5')).toBeInTheDocument();
    });

    it('says the server did not report the GPU and NPU when it answered without them', () => {
        const unread = { ...HARDWARE, gpu_name: null, npu_detected: null, lemonade_running: false, lemonade_error: 'Lemonade system-info query failed' } as PreflightReport;
        show({ hardware: unread, plan: COLD_BIG() });
        const device = row('Processor, GPU and NPU');
        expect(device).toHaveClass('is-unchecked');
        expect(device).toHaveTextContent("The model server didn't report them");
        expect(screen.queryByText(/checks passed/)).toBeNull();
    });

    it('keeps the GPU and NPU waiting while the user chooses a server', () => {
        const unread = { ...HARDWARE, gpu_name: null, npu_detected: null, lemonade_running: false } as PreflightReport;
        show({ hardware: unread, plan: DOWN, awaitingChoice: true });
        expect(row('Processor, GPU and NPU')).toHaveClass('is-waiting');
    });

    it('marks the hardware rows failed when they could not be read, inventing no value', () => {
        show({ hardwareError: 'timed out', plan: DOWN });
        expect(row('Memory for models')).toHaveClass('is-failed');
        expect(row('Memory for models')).not.toHaveTextContent('GB');
    });

    it('marks the server failed when the server run did', () => {
        show({ hardware: HARDWARE, plan: DOWN, serverRun: { state: 'failed', server_only: true, steps: [] } });
        expect(row('Model server')).toHaveClass('is-failed');
        expect(row('Models for this PC')).toHaveClass('is-waiting');
    });

    it('names every GPU the model server found', () => {
        show({ hardware: { ...HARDWARE, gpu_name: 'AMD Radeon RX 7900 XTX', gpu_names: ['AMD Radeon RX 7900 XTX', 'AMD Radeon 780M'] } });
        expect(row('Processor, GPU and NPU')).toHaveTextContent('AMD Radeon RX 7900 XTX · AMD Radeon 780M · Ryzen AI NPU');
    });
});
