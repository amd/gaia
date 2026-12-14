// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
// Before api: api reaches chatStore through useT, so loading api first leaves the store the real one.
import { useChatStore } from '../../../stores/chatStore';
import * as api from '../../../services/api';
import { useModelStore } from '../../../stores/modelStore';
import { resetSetupDownloads, scopedStatus, useSetupDownloads } from '../../../stores/setupDownloadsStore';
import { NO_GPU_SPLIT } from '../../../test/setupApiMocks';
import { DownloadChip } from '../../setup/DownloadChip';
import { EMBED, GEMMA, GPT_OSS, KOKORO, QWEN, SDXL, WHISPER, gpuStatus, plan, progress, runStatus } from '../../setup/__tests__/fixtures';
import { LocalModelsSections } from '../LocalModelsSections';
import { announce } from '../../../test/announcerMock';

vi.mock('../../../components/LiveAnnouncer', () => import('../../../test/announcerMock'));

vi.mock('../../../services/api', async (importOriginal) => {
    const real = await importOriginal<typeof api>();
    const mocked = Object.fromEntries(Object.entries(real).map(([k, v]) => [k, typeof v === 'function' ? vi.fn() : v]));
    return { ...mocked, ApiError: real.ApiError, setupConfirmFrom: real.setupConfirmFrom };
});
const mocked = vi.mocked(api);

const on = <T extends typeof QWEN>(e: T) => ({ ...e, downloaded: true, size_gb: 0 });
/** After setup: Qwen and the embedder on disk, Gemma skipped. */
const AFTER_SETUP = () => plan([on(QWEN), { ...GEMMA, skipped: true, selected: false }, on(EMBED), GPT_OSS]);

beforeEach(() => {
    announce.mockClear();
    vi.clearAllMocks();
    resetSetupDownloads();
    useChatStore.setState({ systemStatus: null });
    mocked.getSetupPlan.mockResolvedValue(AFTER_SETUP());
    mocked.getGpuMemory.mockResolvedValue(NO_GPU_SPLIT);
    mocked.getSetupStatus.mockResolvedValue({ state: 'idle' });
});

const row = (name: string) => screen.getByRole('checkbox', { name: new RegExp(name) });

describe('Settings > Models on this PC', () => {
    it('shows installed and skipped models with the same checklist as setup', async () => {
        render(<LocalModelsSections />);
        expect(await screen.findByRole('group', { name: 'Models on this PC' })).toBeInTheDocument();
        expect(row('Qwen3.6-35B-A3B')).toBeChecked();
        expect(row('Qwen3.6-35B-A3B')).toHaveAccessibleName(/On this PC/);
        expect(row('Gemma-4-E4B-it')).not.toBeChecked();
        expect(row('Gemma-4-E4B-it')).toHaveAccessibleName(/Download 6\.0 GB/);
        expect(screen.getByRole('note')).toHaveTextContent('Without Gemma-4-E4B-it, GAIA can’t read images or screenshots.');
        expect(screen.getByRole('button', { name: 'Apply changes' })).toBeDisabled();
    });

    it('stages a skipped model, shows the download in the Apply label, and downloads it after Apply', async () => {
        mocked.skipSetupModel.mockResolvedValue(plan([on(QWEN), GEMMA, on(EMBED), GPT_OSS]));
        mocked.downloadSetupModel.mockResolvedValue({ state: 'idle', models: [progress({ id: GEMMA.id, roles: ['vision'], state: 'downloading', bytes_total: 5.97e9 })] });
        render(<LocalModelsSections />);
        fireEvent.click(await screen.findByRole('checkbox', { name: /Gemma-4-E4B-it/ }));
        expect(mocked.skipSetupModel).not.toHaveBeenCalled();
        const apply = screen.getByRole('button', { name: 'Apply: download 6.0 GB' });
        fireEvent.click(apply);
        await waitFor(() => expect(mocked.skipSetupModel).toHaveBeenCalledExactlyOnceWith(GEMMA.id, false));
        await waitFor(() => expect(mocked.downloadSetupModel).toHaveBeenCalledWith(GEMMA.id, expect.objectContaining({ acknowledgeLowDisk: true })));
        expect(await screen.findByText('Saved.')).toBeInTheDocument();
    });

    it('says what the image, speech and voice models do, not that they answer chats', async () => {
        mocked.getSetupPlan.mockResolvedValue(plan([on(QWEN), on(EMBED), SDXL, WHISPER, KOKORO]));
        render(<LocalModelsSections />);
        await screen.findByRole('group', { name: 'Models on this PC' });
        const item = (name: string) => row(name).closest('li')!;
        expect(item('SDXL Turbo')).toHaveTextContent('Image creation');
        expect(item('SDXL Turbo')).toHaveTextContent('Creates pictures from a description.');
        expect(item('Whisper Large v3 Turbo')).toHaveTextContent('Speech to text');
        expect(item('Whisper Large v3 Turbo')).toHaveTextContent('Turns speech and recordings into text.');
        expect(item('Kokoro')).toHaveTextContent('Read aloud');
        expect(item('Kokoro')).toHaveTextContent('Reads answers aloud.');
        for (const name of ['SDXL Turbo', 'Whisper Large v3 Turbo', 'Kokoro']) {
            expect(item(name)).not.toHaveTextContent('Answers your chats.');
        }
    });

    it('asks before downloading a model too big for memory, as setup does', async () => {
        const big = { ...GPT_OSS, fits: false as const, need_gb: 70, capacity_gb: 16 };
        mocked.getSetupPlan.mockResolvedValue(plan([on(QWEN), on(GEMMA), on(EMBED), big]));
        render(<LocalModelsSections />);
        await screen.findByRole('group', { name: 'Models on this PC' });
        fireEvent.click(screen.getByText('More models GAIA can download (1)'));
        fireEvent.click(row('gpt-oss 20B'));
        fireEvent.click(screen.getByRole('button', { name: 'Apply: download 12.1 GB' }));
        const sheet = await screen.findByRole('alertdialog', { name: 'gpt-oss 20B may not fit this PC. Download it anyway?' });
        expect(sheet).toHaveTextContent('Needs about 65.2 GB; this PC has 14.9 GB.');
        expect(mocked.downloadSetupModel).not.toHaveBeenCalled();
    });

    it('says the tight-model warning once when every model fits but is tight, and keeps per-model lines otherwise', async () => {
        const tight = { ...on(QWEN), fits: true as const, tight: true, need_gb: 14, capacity_gb: 16 };
        mocked.getSetupPlan.mockResolvedValue(plan([tight, on(GEMMA), on(EMBED), GPT_OSS]));
        render(<LocalModelsSections />);
        await screen.findByRole('group', { name: 'Models on this PC' });
        fireEvent.click(screen.getByText('More models GAIA can download (1)'));
        fireEvent.click(row('gpt-oss 20B'));
        fireEvent.click(screen.getByRole('button', { name: 'Apply: download 12.1 GB' }));
        const sheet = await screen.findByRole('alertdialog');
        expect(sheet).toHaveTextContent('Your PC may slow down while it runs. A smaller model keeps it quick.');
        expect(sheet).not.toHaveTextContent('Qwen3.6-35B-A3B:');
    });

    it('asks before downloading past the free disk space', async () => {
        mocked.getSetupPlan.mockResolvedValue(plan([on(QWEN), on(GEMMA), on(EMBED), GPT_OSS], { disk: { path: 'C:\\hub', free_gb: 5, source: 'lemonade' } }));
        render(<LocalModelsSections />);
        await screen.findByRole('group', { name: 'Models on this PC' });
        fireEvent.click(screen.getByText('More models GAIA can download (1)'));
        fireEvent.click(row('gpt-oss 20B'));
        fireEvent.click(screen.getByRole('button', { name: 'Apply: download 12.1 GB' }));
        const sheet = await screen.findByRole('alertdialog', { name: 'Not enough free disk space' });
        expect(sheet).toHaveTextContent('Needs 12.1 GB; only 5.0 GB free on C:. Free 7.1 GB or untick gpt-oss 20B (saves 12.1 GB).');
    });

    it('deletes a model only after an explicit Remove and confirm, and never the chat model in use', async () => {
        mocked.removeSetupModel.mockResolvedValue({ ...plan([on(QWEN), { ...GEMMA, skipped: true }, on(EMBED)]), freed_gb: 6 });
        mocked.getSetupPlan.mockResolvedValue(plan([on(QWEN), on(GEMMA), on(EMBED)]));
        render(<LocalModelsSections />);
        await screen.findByRole('group', { name: 'Models on this PC' });
        expect(screen.queryByRole('button', { name: 'Remove Qwen3.6-35B-A3B' })).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('checkbox', { name: /Gemma-4-E4B-it/ }));
        expect(mocked.removeSetupModel).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Remove Gemma-4-E4B-it' }));
        const sheet = screen.getByRole('alertdialog', { name: 'Remove Gemma-4-E4B-it?' });
        expect(sheet).toHaveTextContent('This frees 6.0 GB and turns off reading images. You can download it again.');
        expect(within(sheet).getByRole('button', { name: 'Keep' })).toHaveFocus();
        fireEvent.click(within(sheet).getByRole('button', { name: 'Remove' }));
        await waitFor(() => expect(mocked.removeSetupModel).toHaveBeenCalledExactlyOnceWith(GEMMA.id));
        expect(await screen.findByText('Removed Gemma-4-E4B-it; 6.0 GB freed.')).toBeInTheDocument();
        expect(announce).toHaveBeenCalledWith('Removed Gemma-4-E4B-it; 6.0 GB freed.');
    });

    it("says it can't list models while the model server is down", async () => {
        mocked.getSetupPlan.mockResolvedValue({ ...AFTER_SETUP(), lemonade: { mode: 'gaia', url: null, reachable: false } });
        render(<LocalModelsSections />);
        expect(await screen.findByText(/The local model server isn’t answering/)).toBeInTheDocument();
        expect(screen.queryByRole('group', { name: 'Models on this PC' })).not.toBeInTheDocument();
    });

    it('shows the GPU memory section on an integrated GPU, with the restart still pending', async () => {
        mocked.getGpuMemory.mockResolvedValue(gpuStatus({
            pending: { setting_gb: 64, previous_setting_gb: 32, source: 'apply', recorded_at: null, state: 'restart_required' },
            revert: { available: true, previous_setting_gb: 32 },
        }));
        render(<LocalModelsSections />);
        const section = await screen.findByRole('region', { name: 'GPU memory' });
        expect(within(section).getByText(/Restart your PC to use 59\.6 GB\./)).toBeInTheDocument();
        expect(within(section).getByRole('button', { name: 'Undo' })).toBeInTheDocument();
    });

    it('opens the closed Manage section when its error needs reading', async () => {
        mocked.getSetupPlan.mockRejectedValue(new Error('plan unreadable'));
        render(<LocalModelsSections />);
        const error = await screen.findByText('plan unreadable');
        expect((error.closest('details') as HTMLDetailsElement).open).toBe(true);
    });

    it('hides the GPU memory section on a discrete GPU', async () => {
        render(<LocalModelsSections />);
        await screen.findByRole('group', { name: 'Models on this PC' });
        expect(screen.queryByRole('region', { name: 'GPU memory' })).not.toBeInTheDocument();
    });

    it('shows a running download with Cancel, and its row in the checklist', async () => {
        const st = runStatus([progress({ id: GEMMA.id, roles: ['vision'], state: 'downloading', bytes_done: 2e9, bytes_total: 5.97e9 })], { state: 'idle' });
        mocked.getSetupStatus.mockResolvedValue(st);
        mocked.cancelSetup.mockResolvedValue({ cancelled: true });
        render(<LocalModelsSections />);
        const section = await screen.findByRole('region', { name: 'Downloads' });
        expect(within(section).getByRole('progressbar', { name: 'Gemma-4-E4B-it, Downloading' })).toBeInTheDocument();
        expect(row('Gemma-4-E4B-it')).toHaveAccessibleName(/Downloading 2\.0 GB of 6\.0 GB/);
        fireEvent.click(within(section).getByRole('button', { name: 'Cancel' }));
        fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Stop' }));
        await waitFor(() => expect(mocked.cancelSetup).toHaveBeenCalled());
    });

    it('puts downloads in the page slot, and nowhere while that slot is still mounting', async () => {
        mocked.getSetupStatus.mockResolvedValue(runStatus([progress({ id: GEMMA.id, roles: ['vision'], state: 'downloading', bytes_done: 2e9, bytes_total: 5.97e9 })], { state: 'idle' }));
        const { rerender } = render(<LocalModelsSections downloadsSlot={null} />);
        await waitFor(() => expect(row('Gemma-4-E4B-it')).toHaveAccessibleName(/Downloading/));
        expect(screen.queryByRole('region', { name: 'Downloads' })).not.toBeInTheDocument();
        const slot = document.body.appendChild(document.createElement('div'));
        rerender(<LocalModelsSections downloadsSlot={slot} />);
        expect(within(slot).getByRole('region', { name: 'Downloads' })).toBeInTheDocument();
        expect(screen.getAllByRole('region', { name: 'Downloads' })).toHaveLength(1);
        slot.remove();
    });
});

describe('downloads outside setup', () => {
    it("counts only this session's downloads, not the rows a finished setup left", () => {
        const after = runStatus([
            progress({ id: EMBED.id, roles: ['embedding'], state: 'ready', bytes_done: 0.3e9, bytes_total: 0.3e9 }),
            progress({ id: GEMMA.id, roles: ['vision'], state: 'ready', bytes_done: 6e9, bytes_total: 6e9 }),
            progress({ id: QWEN.id, state: 'downloading', bytes_done: 2.33e9, bytes_total: 23.3e9 }),
        ], { state: 'ready' });
        const scoped = scopedStatus(after, [QWEN.id])!;
        expect(scoped.models!.map((m) => m.id)).toEqual([QWEN.id]);
        expect(scoped.overall!.percent).toBe(10);
        // A run still going shows all of its models.
        expect(scopedStatus({ ...after, state: 'running' }, [])!.models).toHaveLength(3);
        // A failed row from the run still needs an answer, so it stays.
        const failed = runStatus([progress({ id: GEMMA.id, state: 'failed', error_kind: 'network' })], { state: 'failed' });
        expect(scopedStatus(failed, [])!.models).toHaveLength(1);
    });
});

describe('the download chip in the app chrome', () => {
    it('shows progress while a download runs and opens Settings > Model', async () => {
        mocked.getSetupStatus.mockResolvedValue(runStatus([
            progress({ id: EMBED.id, roles: ['embedding'], state: 'ready', bytes_done: 1e9, bytes_total: 1e9 }),
            progress({ id: QWEN.id, state: 'downloading', bytes_done: 1e9, bytes_total: 3e9 }),
            progress({ id: GEMMA.id, roles: ['vision'], state: 'queued', bytes_total: 1e9 }),
        ]));
        const openSettings = vi.fn();
        useChatStore.setState({ openSettings });
        render(<DownloadChip />);
        const chip = await screen.findByRole('button', { name: 'Model downloads. Open Settings to see them.' });
        expect(chip).toHaveTextContent('Downloading 2 of 3 · 40%');
        fireEvent.click(chip);
        expect(openSettings).toHaveBeenCalledWith('model');
        act(() => resetSetupDownloads());
    });

    it('stays hidden when nothing downloads', async () => {
        render(<DownloadChip />);
        await waitFor(() => expect(mocked.getSetupStatus).toHaveBeenCalled());
        expect(screen.queryByRole('button', { name: /Model downloads/ })).not.toBeInTheDocument();
        expect(useSetupDownloads.getState().status).toEqual({ state: 'idle' });
    });

    it('follows a download Settings started, not only setup downloads', async () => {
        useChatStore.setState({
            systemStatus: {
                download_progress: {
                    state: 'downloading', model_name: 'ggml-gpt-oss-20b-MXFP4-GGUF', percent: 37,
                    file: null, file_index: 0, total_files: 1, downloaded_bytes: 0, total_bytes: 0, message: null,
                },
            } as never,
        });
        render(<DownloadChip />);
        const chip = await screen.findByRole('button', { name: 'Model downloads. Open Settings to see them.' });
        expect(chip).toHaveTextContent('Downloading 1 of 1 · 37%');
        expect(screen.queryByRole('button', { name: 'Dismiss the failed download' })).not.toBeInTheDocument();
    });

    it('keeps a failed Settings download visible after it stops', async () => {
        useChatStore.setState({
            systemStatus: {
                download_progress: {
                    state: 'error', model_name: 'ggml-gpt-oss-20b-MXFP4-GGUF', percent: 0,
                    file: null, file_index: 0, total_files: 0, downloaded_bytes: 0, total_bytes: 0,
                    message: 'Download stream interrupted: the connection to the model server closed',
                },
            } as never,
        });
        render(<DownloadChip />);
        const chip = await screen.findByRole('button', { name: 'Model downloads. Open Settings to see them.' });
        expect(chip).toHaveTextContent('A download failed');
    });

    it('dismisses a failed Settings download from the chip, without opening Settings', async () => {
        mocked.dismissDownloadFailure.mockResolvedValue({ status: 'dismissed', model: 'ggml-gpt-oss-20b-MXFP4-GGUF' });
        const openSettings = vi.fn();
        useChatStore.setState({
            openSettings,
            systemStatus: {
                download_progress: {
                    state: 'error', model_name: 'ggml-gpt-oss-20b-MXFP4-GGUF', percent: 0,
                    file: null, file_index: 0, total_files: 0, downloaded_bytes: 0, total_bytes: 0,
                    message: 'disk full',
                },
            } as never,
        });
        render(<DownloadChip />);

        fireEvent.click(await screen.findByRole('button', { name: 'Dismiss the failed download' }));

        await waitFor(() => expect(mocked.dismissDownloadFailure).toHaveBeenCalledWith('ggml-gpt-oss-20b-MXFP4-GGUF'));
        expect(openSettings).not.toHaveBeenCalled();
        await waitFor(() => expect(screen.queryByRole('button', { name: /Model downloads/ })).not.toBeInTheDocument());
        // A reload's status poll carries no failure, so the chip stays hidden.
        act(() => useChatStore.setState({ systemStatus: { download_progress: null } as never }));
        expect(screen.queryByRole('button', { name: /Model downloads/ })).not.toBeInTheDocument();
    });

    it('keeps the failed chip when the server could not forget the failure', async () => {
        mocked.dismissDownloadFailure.mockRejectedValueOnce(new Error('offline'));
        useChatStore.setState({
            systemStatus: {
                download_progress: {
                    state: 'error', model_name: 'ggml-gpt-oss-20b-MXFP4-GGUF', percent: 0,
                    file: null, file_index: 0, total_files: 0, downloaded_bytes: 0, total_bytes: 0,
                    message: 'disk full',
                },
            } as never,
        });
        render(<DownloadChip />);

        fireEvent.click(await screen.findByRole('button', { name: 'Dismiss the failed download' }));

        await waitFor(() => expect(mocked.dismissDownloadFailure).toHaveBeenCalledTimes(1));
        expect(screen.getByRole('button', { name: 'Model downloads. Open Settings to see them.' })).toHaveTextContent('A download failed');
    });

    it('stays hidden for a download that already finished', async () => {
        useChatStore.setState({
            systemStatus: {
                download_progress: {
                    state: 'complete', model_name: 'ggml-gpt-oss-20b-MXFP4-GGUF', percent: 100,
                    file: null, file_index: 1, total_files: 1, downloaded_bytes: 1, total_bytes: 1, message: null,
                },
            } as never,
        });
        render(<DownloadChip />);
        await waitFor(() => expect(mocked.getSetupStatus).toHaveBeenCalled());
        expect(screen.queryByRole('button', { name: /Model downloads/ })).not.toBeInTheDocument();
    });
});

describe('Settings > default chat model', () => {
    it('makes a new default that is on this PC the model in use', async () => {
        const refresh = vi.fn().mockResolvedValue(undefined);
        const select = vi.fn().mockResolvedValue(undefined);
        useModelStore.setState({ refresh, select });
        mocked.chooseSetupChatModel.mockResolvedValue(plan([on(QWEN), { ...GEMMA, skipped: true, selected: false }, on(EMBED), GPT_OSS], {
            chat_model: { id: QWEN.id, user_set: true, size_gb: 0, downloaded: true },
        }));
        mocked.getSetupPlan.mockResolvedValue(plan([on(QWEN), { ...GEMMA, skipped: true, selected: false }, on(EMBED), on(GPT_OSS)], {
            chat_model: { id: GPT_OSS.id, user_set: true, size_gb: 0, downloaded: true },
        }));
        render(<LocalModelsSections />);
        fireEvent.change(await screen.findByRole('combobox', { name: 'Default chat model' }), { target: { value: QWEN.id } });
        fireEvent.click(screen.getByRole('button', { name: /^Apply/ }));
        await waitFor(() => expect(mocked.chooseSetupChatModel).toHaveBeenCalledWith(QWEN.id, false));
        await waitFor(() => expect(select).toHaveBeenCalledWith(QWEN.id));
    });

    it('says so, and still saves, when the switch to the new default fails', async () => {
        const refresh = vi.fn().mockResolvedValue(undefined);
        const select = vi.fn().mockRejectedValue(new Error('the model server is still starting'));
        useModelStore.setState({ refresh, select });
        mocked.chooseSetupChatModel.mockResolvedValue(plan([on(QWEN), { ...GEMMA, skipped: true, selected: false }, on(EMBED), GPT_OSS], {
            chat_model: { id: QWEN.id, user_set: true, size_gb: 0, downloaded: true },
        }));
        mocked.getSetupPlan.mockResolvedValue(plan([on(QWEN), { ...GEMMA, skipped: true, selected: false }, on(EMBED), on(GPT_OSS)], {
            chat_model: { id: GPT_OSS.id, user_set: true, size_gb: 0, downloaded: true },
        }));
        render(<LocalModelsSections />);
        fireEvent.change(await screen.findByRole('combobox', { name: 'Default chat model' }), { target: { value: QWEN.id } });
        fireEvent.click(screen.getByRole('button', { name: /^Apply/ }));
        expect(await screen.findByText(/Saved as the default, but GAIA couldn't switch to it now: the model server is still starting/)).toBeInTheDocument();
        expect(refresh).toHaveBeenCalled();
    });

    it('only refreshes when the new default still has to download', async () => {
        const refresh = vi.fn().mockResolvedValue(undefined);
        const select = vi.fn().mockResolvedValue(undefined);
        useModelStore.setState({ refresh, select });
        mocked.chooseSetupChatModel.mockResolvedValue(plan([on(QWEN), { ...GEMMA, skipped: true, selected: false }, on(EMBED), GPT_OSS], {
            chat_model: { id: QWEN.id, user_set: true, size_gb: 0, downloaded: false },
        }));
        mocked.getSetupPlan.mockResolvedValue(plan([on(QWEN), { ...GEMMA, skipped: true, selected: false }, on(EMBED), on(GPT_OSS)], {
            chat_model: { id: GPT_OSS.id, user_set: true, size_gb: 0, downloaded: true },
        }));
        render(<LocalModelsSections />);
        fireEvent.change(await screen.findByRole('combobox', { name: 'Default chat model' }), { target: { value: QWEN.id } });
        fireEvent.click(screen.getByRole('button', { name: /^Apply/ }));
        await waitFor(() => expect(refresh).toHaveBeenCalled());
        expect(select).not.toHaveBeenCalled();
    });

    it('asks for the plan of where chat runs now, never for a local setup', async () => {
        mocked.getSetupPlan.mockResolvedValue(plan([QWEN, GEMMA, on(EMBED)]));
        render(<LocalModelsSections />);
        await screen.findByRole('combobox', { name: 'Default chat model' });
        expect(mocked.getSetupPlan).toHaveBeenCalled();
        // Unset lets the server leave the local chat model out while chat runs on a cloud model.
        for (const call of mocked.getSetupPlan.mock.calls) expect(call[0]).toBeUndefined();
    });
});

describe('the download chip counts only what is downloading', () => {
    it('leaves a failed row out of "N of M"', async () => {
        mocked.getSetupStatus.mockResolvedValue(runStatus([
            progress({ id: QWEN.id, state: 'downloading', bytes_done: 1e9, bytes_total: 3e9 }),
            progress({ id: GEMMA.id, roles: ['vision'], state: 'failed', bytes_done: 0, bytes_total: 1e9, error_kind: 'network' }),
        ], { state: 'idle' }));
        useSetupDownloads.setState({ started: [QWEN.id, GEMMA.id] });
        render(<DownloadChip />);
        const chip = await screen.findByRole('button', { name: 'Model downloads. Open Settings to see them.' });
        expect(chip).toHaveTextContent(/^Downloading 1 of 1 · /);
        act(() => resetSetupDownloads());
    });
});

describe('Settings words an unticked model for Settings', () => {
    it('says a model on this PC stays there, instead of "add it later in Settings"', async () => {
        mocked.getSetupPlan.mockResolvedValue(plan([on(QWEN), on(GEMMA), on(EMBED), GPT_OSS]));
        render(<LocalModelsSections />);
        fireEvent.click(await screen.findByRole('checkbox', { name: /Gemma-4-E4B-it/ }));
        const note = screen.getByText(/Gemma-4-E4B-it stays on this PC/);
        expect(note).toHaveTextContent('Unticking it only stops setup from downloading it again; Remove deletes it.');
        expect(screen.queryByText(/later in Settings/)).not.toBeInTheDocument();
    });

    it('offers to download a missing one by ticking it', async () => {
        render(<LocalModelsSections />);
        expect(await screen.findByText('Without Gemma-4-E4B-it, GAIA can’t read images or screenshots. Tick it to download it.')).toBeInTheDocument();
    });
});
