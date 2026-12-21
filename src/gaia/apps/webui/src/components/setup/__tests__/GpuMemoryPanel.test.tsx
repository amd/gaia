// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../../../services/api';
import type { GpuMemoryStatus } from '../../../types';
import { GpuMemoryPanel, gpuGbAtSetting } from '../GpuMemoryPanel';
import { useModelStore } from '../../../stores/modelStore';
import { gpuStatus } from './fixtures';
import coldStrixHalo from './coldStrixHalo.json';

vi.mock('../../../services/api', async (importOriginal) => {
    const real = await importOriginal<typeof api>();
    return {
        ...real,
        getGpuMemory: vi.fn(),
        applyGpuMemory: vi.fn(),
        revertGpuMemory: vi.fn(),
        recordGpuMemoryPending: vi.fn(),
        dismissGpuMemoryPending: vi.fn(),
    };
});
const mocked = vi.mocked(api);

const NAMES = { 'Qwen3.6-35B-A3B-GGUF': 'Qwen3.6-35B-A3B', 'gpt-oss-120b-mxfp4-GGUF': 'gpt-oss 120B' };

function Harness({ initial, mode = 'setup', onSkip = vi.fn(), onContinue = vi.fn(), headingId }: { initial: GpuMemoryStatus; mode?: 'setup' | 'settings'; onSkip?: () => void; onContinue?: () => void; headingId?: string }) {
    const [status, setStatus] = useState(initial);
    return <GpuMemoryPanel status={status} onStatus={setStatus} mode={mode} names={NAMES} onSkip={onSkip} onContinue={onContinue} onBack={vi.fn()} headingId={headingId} />;
}

const restartPending = (over: Partial<GpuMemoryStatus> = {}) => gpuStatus({
    pending: { setting_gb: 64, previous_setting_gb: 32, source: 'apply', recorded_at: '2026-10-31T10:00:00Z', state: 'restart_required' },
    revert: { available: true, previous_setting_gb: 32 },
    ...over,
});

beforeEach(() => {
    vi.clearAllMocks();
});

describe('GPU memory: what a bigger share unlocks', () => {
    it('shows the split, the target and the model it unlocks, preselecting the smallest that does', () => {
        render(<Harness initial={gpuStatus()} />);
        expect(screen.getByText(/This PC shares 119\.2 GB between the processor \(CPU\) and graphics \(GPU\)\. The GPU has 29\.8 GB now\./)).toBeInTheDocument();
        expect(screen.getByRole('img', { name: 'Memory split after the change: CPU 59.6 GB, GPU 59.6 GB (now 29.8 GB)' })).toBeInTheDocument();
        expect(screen.getByRole('radio', { name: 'GPU 59.6 GB Recommended' })).toHaveAttribute('aria-checked', 'true');
        expect(screen.getByText('With 59.6 GB for the GPU, Qwen3.6-35B-A3B fits.')).toBeInTheDocument();
        expect(screen.getByText(/GAIA keeps at least 14\.9 GB for Linux and your apps\. Changing it needs administrator permission and a restart\./)).toBeInTheDocument();
    });

    it('names at most two unlocked models, and moves between sizes with the arrow keys', () => {
        render(<Harness initial={gpuStatus()} />);
        const group = screen.getByRole('radiogroup', { name: 'GPU memory' });
        screen.getByRole('radio', { name: 'GPU 59.6 GB Recommended' }).focus();
        fireEvent.keyDown(group, { key: 'ArrowRight' });
        expect(screen.getByRole('radio', { name: 'GPU 89.4 GB' })).toHaveAttribute('aria-checked', 'true');
        expect(screen.getByRole('radio', { name: 'GPU 89.4 GB' })).toHaveFocus();
        expect(screen.getByText('With 89.4 GB for the GPU, Qwen3.6-35B-A3B and gpt-oss 120B fit.')).toBeInTheDocument();
    });

    it('marks the recommended size and the most GAIA allows, and warns what Max leaves the CPU', () => {
        const status = gpuStatus({ setting: { name: 'GPU memory limit (GTT)', current_gb: 32, min_gb: 4, max_gb: 96 } });
        render(<Harness initial={status} />);
        expect(screen.getByRole('radio', { name: 'GPU 89.4 GB Max' })).toBeInTheDocument();
        expect(screen.queryByRole('note')).toBeNull();
        fireEvent.click(screen.getByRole('radio', { name: 'GPU 89.4 GB Max' }));
        expect(screen.getByRole('note')).toHaveTextContent('Max leaves 29.8 GB for Linux and your apps. Big apps');
    });

    it('recommends keeping the split when the default model already fits', () => {
        const status = gpuStatus({
            recommended_setting_gb: null,
            models: [{ id: 'Qwen3.6-35B-A3B-GGUF', size_gb: 23.3, need_gb: 27, default: true, fits_now: true, fits_at_setting_gb: null }],
        });
        render(<Harness initial={status} />);
        expect(screen.getByText('Recommended: keep the current split. Qwen3.6-35B-A3B already fits, so more GPU memory is optional.')).toBeInTheDocument();
        expect(screen.queryByText('Recommended', { selector: '.gpu-tag' })).toBeNull();
    });

    it.each([
        ['chosen in this setup', true, false],
        ['already in use', false, true],
    ])('recommends no split for a local model when chat runs in the cloud (%s)', (_how, chosen, inUse) => {
        useModelStore.setState({ active: inUse ? { provider: 'fireworks', model: 'fireworks.glm', label: 'GLM', remote: true } as never : null });
        const fits = [{ id: 'Qwen3.6-35B-A3B-GGUF', size_gb: 23.3, need_gb: 27, default: true, fits_now: true, fits_at_setting_gb: null }];
        const { unmount } = render(<GpuMemoryPanel status={gpuStatus({ recommended_setting_gb: null, models: fits })} onStatus={vi.fn()} mode="setup" names={NAMES} cloud={chosen} />);
        expect(screen.queryByText(/Recommended: keep the current split/)).toBeNull();
        unmount();

        render(<GpuMemoryPanel status={gpuStatus()} onStatus={vi.fn()} mode="setup" names={NAMES} cloud={chosen} />);
        expect(screen.queryByText('Recommended', { selector: '.gpu-tag' })).toBeNull();
        // Nothing is picked for the user; the split stays as it is until they choose.
        expect(screen.getByRole('radio', { name: /^Keep/ })).toHaveAttribute('aria-checked', 'true');
        useModelStore.setState({ active: null });
    });

    it('picks keeping the current share when that is the advice, with Keep as is the main way on', () => {
        const onSkip = vi.fn();
        const status = gpuStatus({
            recommended_setting_gb: null,
            models: [{ id: 'Qwen3.6-35B-A3B-GGUF', size_gb: 23.3, need_gb: 27, default: true, fits_now: true, fits_at_setting_gb: null }],
        });
        render(<Harness initial={status} onSkip={onSkip} />);
        expect(screen.getByRole('radio', { name: 'Keep 29.8 GB (current)' })).toHaveAttribute('aria-checked', 'true');
        // Nothing sells a change nobody asked for.
        expect(screen.queryByText(/With .* for the GPU/)).toBeNull();
        expect(screen.queryByRole('button', { name: 'Show me how' })).toBeNull();
        const keep = screen.getByRole('button', { name: 'Keep as is' });
        expect(keep).toHaveClass('btn-primary');
        fireEvent.click(keep);
        expect(onSkip).toHaveBeenCalled();
        // Picking a size brings the ways to change it back.
        fireEvent.click(screen.getByRole('radio', { name: 'GPU 59.6 GB' }));
        expect(screen.queryByRole('button', { name: 'Keep as is' })).toBeNull();
    });

    it('still preselects the recommended size when a change is the advice, with keeping offered first', () => {
        render(<Harness initial={gpuStatus()} />);
        const radios = screen.getAllByRole('radio');
        expect(radios[0]).toHaveAccessibleName('Keep 29.8 GB (current)');
        expect(radios[0]).toHaveAttribute('aria-checked', 'false');
        expect(screen.getByRole('radio', { name: 'GPU 59.6 GB Recommended' })).toHaveAttribute('aria-checked', 'true');
    });

    it('reaches Keep with the arrow keys, wrapping both ways, and the main button follows', () => {
        render(<Harness initial={gpuStatus({ recommended_setting_gb: 48 })} onSkip={vi.fn()} />);
        const group = screen.getByRole('radiogroup', { name: 'GPU memory' });
        const keep = screen.getByRole('radio', { name: 'Keep 29.8 GB (current)' });
        screen.getByRole('radio', { name: 'GPU 44.7 GB Recommended' }).focus();
        fireEvent.keyDown(group, { key: 'ArrowLeft' });
        expect(keep).toHaveAttribute('aria-checked', 'true');
        expect(keep).toHaveFocus();
        expect(screen.getByRole('button', { name: 'Keep as is' })).toBeInTheDocument();
        fireEvent.keyDown(group, { key: 'ArrowLeft' });
        expect(screen.getByRole('radio', { name: 'GPU 89.4 GB' })).toHaveAttribute('aria-checked', 'true');
        fireEvent.keyDown(group, { key: 'ArrowRight' });
        expect(keep).toHaveAttribute('aria-checked', 'true');
        fireEvent.keyDown(group, { key: 'ArrowRight' });
        expect(screen.getByRole('radio', { name: 'GPU 44.7 GB Recommended' })).toHaveAttribute('aria-checked', 'true');
        expect(screen.queryByRole('button', { name: 'Keep as is' })).toBeNull();
    });

    it('offers no Keep when the current share is unknown', () => {
        render(<Harness initial={gpuStatus({ gpu_gb: undefined, recommended_setting_gb: null })} />);
        expect(screen.queryByRole('radio', { name: /Keep/ })).toBeNull();
        expect(screen.getAllByRole('radio')[0]).toHaveAttribute('aria-checked', 'true');
    });

    it('lets setup skip the step', () => {
        const onSkip = vi.fn();
        render(<Harness initial={gpuStatus()} onSkip={onSkip} />);
        fireEvent.click(screen.getByRole('button', { name: 'Skip for now' }));
        expect(onSkip).toHaveBeenCalled();
    });
});

describe('GPU memory: apply', () => {
    it('asks first, naming admin rights, the restart and the saved value, with Cancel focused', () => {
        render(<Harness initial={gpuStatus()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
        const sheet = screen.getByRole('alertdialog', { name: 'Give the GPU 59.6 GB?' });
        expect(sheet).toHaveTextContent('needs administrator permission and a restart');
        expect(sheet).toHaveTextContent('The GPU has 29.8 GB now. GAIA saves this setting so you can undo.');
        // The knob's raw value (64 here) is not what the GPU gets, so the sheet never names it as a size.
        expect(sheet).toHaveTextContent('GAIA will change GPU memory limit (GTT) so the GPU has 59.6 GB.');
        expect(within(sheet).getByRole('button', { name: 'Cancel' })).toHaveFocus();
        fireEvent.click(within(sheet).getByRole('button', { name: 'Cancel' }));
        expect(mocked.applyGpuMemory).not.toHaveBeenCalled();
    });

    it('applies after consent and says to restart, never restarting itself', async () => {
        mocked.applyGpuMemory.mockResolvedValue(restartPending());
        const onContinue = vi.fn();
        render(<Harness initial={gpuStatus()} onContinue={onContinue} />);
        fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
        fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Continue' }));
        expect(mocked.applyGpuMemory).toHaveBeenCalledWith(64);
        expect(await screen.findByText(/^Done\. Restart your PC to use 59.6 GB\./)).toBeInTheDocument();
        expect(screen.getByText(/GAIA never restarts it for you; save your work first\. Downloads can start now; restart when they finish\./)).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        expect(onContinue).toHaveBeenCalled();
    });

    it('says nothing changed when admin permission is refused, with one set of ways on and focus on the step', async () => {
        mocked.applyGpuMemory.mockRejectedValue(new api.ApiError('denied', 403, 'Permission was not given', null));
        render(<><h3 id="gpu-heading" tabIndex={-1}>Give the GPU more memory</h3><Harness initial={gpuStatus()} headingId="gpu-heading" /></>);
        fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
        fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Continue' }));
        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent('Permission wasn’t given, so nothing changed.');
        expect(within(alert).queryByRole('button')).not.toBeInTheDocument();
        // One of each: Apply becomes Try again, beside Show me how and Skip.
        expect(screen.getAllByRole('button', { name: 'Try again' })).toHaveLength(1);
        expect(screen.getAllByRole('button', { name: 'Show me how' })).toHaveLength(1);
        expect(screen.getAllByRole('button', { name: 'Skip for now' })).toHaveLength(1);
        expect(screen.queryByRole('button', { name: 'Apply' })).not.toBeInTheDocument();
        expect(screen.getByRole('heading', { name: 'Give the GPU more memory' })).toHaveFocus();
    });

    it('moves focus to the step heading on entry in setup', () => {
        render(<><h3 id="gpu-heading" tabIndex={-1}>Give the GPU more memory</h3><Harness initial={gpuStatus()} headingId="gpu-heading" /></>);
        expect(screen.getByRole('heading', { name: 'Give the GPU more memory' })).toHaveFocus();
    });

    it('shows a split whose figures add up to the total', () => {
        // Backend decimal GB in, binary GB out: 17.2 GPU now and 32.6 after display as 16.0 and 30.4, so Added and CPU sum to the 128.0 total (rounded once in binary tenths).
        render(<Harness initial={gpuStatus({
            total_gb: 137.4, gpu_gb: 17.2, cpu_gb: 120.2,
            presets: [{ setting_gb: 32, gpu_gb: 32.6, unlocks: ['Qwen3.6-35B-A3B-GGUF'] }],
            recommended_setting_gb: 32,
        })} />);
        const legend = document.querySelector('.gpu-legend')!;
        expect(legend).toHaveTextContent('GPU 16.0 GB');
        expect(legend).toHaveTextContent('Added 14.4 GB');
        expect(legend).toHaveTextContent('CPU 97.6 GB');
        expect(16.0 + 14.4 + 97.6).toBeCloseTo(128.0, 5);
        expect(screen.getByRole('img', { name: 'Memory split after the change: CPU 97.6 GB, GPU 30.4 GB (now 16.0 GB)' })).toBeInTheDocument();
    });

    it("shows the backend's reason when the write fails", async () => {
        mocked.applyGpuMemory.mockRejectedValue(new api.ApiError('The administrator step failed (exit 2): no space', 500, '', null));
        render(<Harness initial={gpuStatus()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
        fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Continue' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('The administrator step failed (exit 2): no space');
    });
});

describe('GPU memory: guided', () => {
    const windows = () => gpuStatus({
        os: 'windows', method: 'guided', method_reason: 'On Windows this is set in AMD Software.',
        setting: { name: 'Variable Graphics Memory', current_gb: 32, min_gb: 4, max_gb: 96 },
    });

    it('has no Apply where GAIA cannot set it, and walks through the exact steps', async () => {
        mocked.getGpuMemory.mockResolvedValue({ ...windows(), guided_steps: ['Open AMD Software.', 'Set Variable Graphics Memory to 60 GiB.', 'Run: amd-ttm --set 60'] });
        render(<Harness initial={windows()} />);
        expect(screen.queryByRole('button', { name: 'Apply' })).not.toBeInTheDocument();
        expect(screen.getByText('On Windows this is set in AMD Software.')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Show me how' }));
        expect(await screen.findByText('Set Variable Graphics Memory to 60 GiB.')).toBeInTheDocument();
        expect(mocked.getGpuMemory).toHaveBeenCalledWith(64);
        expect(screen.getByRole('button', { name: 'Copy amd-ttm --set 60' })).toBeInTheDocument();
    });

    it("re-reads the split after I've done this instead of trusting it", async () => {
        mocked.getGpuMemory.mockResolvedValue(windows());
        mocked.recordGpuMemoryPending.mockResolvedValue({
            ...windows(),
            pending: { setting_gb: 64, previous_setting_gb: 32, source: 'guided', recorded_at: null, state: 'restart_required' },
        });
        render(<Harness initial={windows()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Show me how' }));
        fireEvent.click(await screen.findByRole('button', { name: 'I’ve done this' }));
        expect(mocked.recordGpuMemoryPending).toHaveBeenCalledWith(64);
        expect(await screen.findByText(/Restart your PC to use 59.6 GB\./)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Keep 29.8 GB' })).toBeInTheDocument();
    });
});

describe('GPU memory: after the restart', () => {
    it('confirms the new split once it took effect', async () => {
        mocked.dismissGpuMemoryPending.mockResolvedValue(gpuStatus({ gpu_gb: 64, cpu_gb: 64 }));
        render(<Harness initial={gpuStatus({
            gpu_gb: 64, cpu_gb: 64,
            pending: { setting_gb: 64, previous_setting_gb: 32, source: 'apply', recorded_at: null, state: 'took_effect' },
        })} />);
        expect(screen.getByRole('status')).toHaveTextContent('GPU memory is now 59.6 GB.');
        fireEvent.click(screen.getByRole('button', { name: 'OK' }));
        await waitFor(() => expect(mocked.dismissGpuMemoryPending).toHaveBeenCalled());
    });

    it('says honestly when the PC still reports the old split, with Try again, Show me how and Keep', async () => {
        mocked.dismissGpuMemoryPending.mockResolvedValue(gpuStatus());
        render(<Harness initial={gpuStatus({
            pending: { setting_gb: 64, previous_setting_gb: 32, source: 'apply', recorded_at: null, state: 'not_applied' },
        })} />);
        expect(screen.getByText('The PC still reports 29.8 GB. The change may not have applied. Try again, or follow the steps to set it yourself.')).toBeInTheDocument();
        expect(screen.getAllByRole('button', { name: 'Try again' })).toHaveLength(1);
        expect(screen.getAllByRole('button', { name: 'Show me how' })).toHaveLength(1);
        fireEvent.click(screen.getByRole('button', { name: 'Keep 29.8 GB' }));
        await waitFor(() => expect(mocked.dismissGpuMemoryPending).toHaveBeenCalled());
    });

    it('keeps a restart-pending notice in Settings, with Undo through the same consent', async () => {
        mocked.revertGpuMemory.mockResolvedValue(restartPending({ pending: { setting_gb: 32, previous_setting_gb: 64, source: 'revert', recorded_at: null, state: 'restart_required' } }));
        render(<Harness initial={restartPending()} mode="settings" />);
        expect(screen.getByText(/Restart your PC to use 59.6 GB\./)).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
        const sheet = screen.getByRole('alertdialog', { name: 'Undo the GPU memory change?' });
        expect(sheet).toHaveTextContent('GAIA will put GPU memory back the way it was before GAIA changed it. This needs administrator permission and a restart.');
        expect(within(sheet).getByRole('button', { name: 'Cancel' })).toHaveFocus();
        fireEvent.click(within(sheet).getByRole('button', { name: 'Continue' }));
        await waitFor(() => expect(mocked.revertGpuMemory).toHaveBeenCalled());
        expect(await screen.findByText(/Restart your PC to use 29.8 GB\./)).toBeInTheDocument();
    });
});

describe('GPU memory: one set of numbers', () => {
    // Linux: the knob is the GTT limit; the GPU's share adds the small BIOS carve-out.
    const linux = gpuStatus({
        gpu_gb: 16, cpu_gb: 112, setting: { name: 'GPU memory limit (GTT)', current_gb: 15.5, min_gb: 4, max_gb: 111.5 },
        presets: [{ setting_gb: 32, gpu_gb: 32.5, unlocks: ['Qwen3.6-35B-A3B-GGUF'] }],
    });

    it('words a setting as the GPU share the bar shows', () => {
        expect(gpuGbAtSetting(linux, 15.5)).toBe(16);
        expect(gpuGbAtSetting(linux, 32)).toBe(32.5);
        // A setting no preset names has no known GPU share: never the knob's own value.
        expect(gpuGbAtSetting(linux, 70)).toBeNull();
    });

    it('says restart without a size when the backend did not name the share', () => {
        render(<Harness initial={{ ...linux, pending: { setting_gb: 70, previous_setting_gb: 15.5, source: 'apply', recorded_at: null, state: 'restart_required' } }} />);
        expect(screen.getByText(/Restart your PC to use the new GPU memory\./)).toBeInTheDocument();
        expect(screen.queryByText(/70\.0 GB/)).not.toBeInTheDocument();
    });

    it('says "still reports" and "Keep" in the same numbers as the split', () => {
        render(<Harness initial={{ ...linux, pending: { setting_gb: 32, previous_setting_gb: 15.5, source: 'apply', recorded_at: null, state: 'not_applied' } }} />);
        expect(screen.getByText(/^The PC still reports 14\.9 GB\./)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Keep 14.9 GB' })).toBeInTheDocument();
        expect(screen.getByRole('img', { name: 'Memory split: CPU 104.3 GB, GPU 14.9 GB' })).toBeInTheDocument();
    });
});

describe('GPU memory: the value to enter', () => {
    const windows = (over: Partial<GpuMemoryStatus> = {}) => gpuStatus({
        os: 'windows', method: 'guided', method_reason: '',
        gpu_gb: 41, cpu_gb: 87, total_gb: 128,
        setting: { name: 'Variable Graphics Memory', current_gb: 32, min_gb: 4, max_gb: 96 },
        presets: [{ setting_gb: 48, gpu_gb: 59, unlocks: ['Qwen3.6-35B-A3B-GGUF'] }],
        recommended_setting_gb: 48,
        guided_value: '45',
        ...over,
    });

    it('names the target as the GPU share and leaves the value to enter to the steps', async () => {
        mocked.getGpuMemory.mockResolvedValue(windows({ guided_steps: ['Open AMD Software.', 'Set Variable Graphics Memory to 45 GB.'] }));
        render(<Harness initial={windows()} />);
        expect(screen.getByRole('radio', { name: /^GPU 54.9 GB/ })).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Show me how' }));
        expect(await screen.findByText('Set Variable Graphics Memory to 45 GB.')).toBeInTheDocument();
        expect(screen.getByText('To give the GPU 54.9 GB:')).toBeInTheDocument();
        // The preset's setting_gb (48) is neither the GPU share nor the value to enter.
        expect(document.body).not.toHaveTextContent(/\b48(\.0)? GB/);
    });

    it('offers no steps when the PC has nothing to give', () => {
        render(<Harness initial={windows({ guided_value: null, guided_steps: [] })} />);
        expect(screen.queryByRole('button', { name: 'Show me how' })).not.toBeInTheDocument();
    });

    it('shows no steps when the target turns out to have nothing to give', async () => {
        mocked.getGpuMemory.mockResolvedValue(windows({ guided_value: null, guided_steps: [] }));
        render(<Harness initial={windows()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Show me how' }));
        expect(await screen.findByText(/can’t give the GPU more memory/)).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'I’ve done this' })).not.toBeInTheDocument();
    });
});

describe('GPU memory: the real backend payload', () => {
    // /api/gpu-memory read from a real run: a Strix Halo with a 16 GB share, guided.
    const real = () => ({ ...(coldStrixHalo.gpu as unknown as GpuMemoryStatus), method: 'guided' as const });
    const at64 = () => ({ ...(coldStrixHalo.gpuAt64 as unknown as GpuMemoryStatus), method: 'guided' as const });

    it("names the target by gpu_gb and the value to enter by guided_value, never the preset's setting_gb", async () => {
        const status = real();
        mocked.getGpuMemory.mockResolvedValue(at64());
        render(<Harness initial={status} />);
        fireEvent.click(screen.getByRole('radio', { name: /^GPU 60\.1 GB/ }));
        fireEvent.click(screen.getByRole('button', { name: 'Show me how' }));
        expect(mocked.getGpuMemory).toHaveBeenCalledWith(64);
        expect(await screen.findByText('To give the GPU 60.1 GB:')).toBeInTheDocument();
        const value = at64().guided_value!;
        expect(screen.getAllByText(new RegExp(value)).length).toBeGreaterThan(0);
        expect(screen.getByRole('button', { name: 'I’ve done this' })).toBeInTheDocument();
        expect(document.body).not.toHaveTextContent(/\b64(\.0)? GB/);
    });

    it('offers the steps when an older backend sends no guided_value', async () => {
        const { guided_value: _omit, ...old } = real();
        mocked.getGpuMemory.mockResolvedValue(old);
        render(<Harness initial={old} />);
        fireEvent.click(screen.getByRole('button', { name: 'Show me how' }));
        expect(await screen.findByText(old.guided_steps![0])).toBeInTheDocument();
    });
});
