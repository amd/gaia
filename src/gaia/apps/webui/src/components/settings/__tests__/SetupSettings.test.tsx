// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { SetupSettings } from '../SetupSettings';
import * as api from '../../../services/api';
import { useModelStore } from '../../../stores/modelStore';
import { useChatStore } from '../../../stores/chatStore';
import type { ActiveModel, ProviderModel, SetupPlan } from '../../../types';

vi.mock('../../../services/api');
const mockedApi = vi.mocked(api);

const QWEN = 'Qwen3.6-35B-A3B-GGUF';
const plan = {
    chat_model: { id: QWEN, user_set: false, size_gb: 23.3, downloaded: false },
    lemonade: { mode: 'gaia', url: 'http://localhost:1/api/v1', reachable: true },
    catalog: [
        { id: QWEN, name: 'Qwen3.6 35B A3B', downloaded: false, full_size_gb: 23.3 },
        { id: 'user.embeddinggemma-300m-GGUF', name: 'EmbeddingGemma 300M', downloaded: true, full_size_gb: 0.3 },
    ],
} as unknown as SetupPlan;

const LOCAL = { provider: 'local', model: QWEN, display_name: 'Qwen3.6 35B A3B', remote: false, downloaded: true, is_default: true } as ActiveModel;
const CLOUD = {
    provider: 'fireworks', model: 'fireworks.deepseek-v4p1-flash', display_name: 'deepseek-v4p1-flash',
    label: 'deepseek-v4p1-flash · Fireworks AI', remote: true, is_default: false,
} as ActiveModel;

beforeEach(() => {
    vi.clearAllMocks();
    mockedApi.getSetupPlan.mockResolvedValue(plan);
    mockedApi.getOnboardingPreflight.mockResolvedValue({ gpu_name: 'Radeon', npu_detected: false, ram_gb: 64 } as never);
    mockedApi.getGpuMemory.mockResolvedValue({ applies: true } as never);
    mockedApi.listProviderModels.mockResolvedValue({ provider: 'local', models: [] } as never);
    useModelStore.setState({ active: LOCAL });
});

describe('SetupSettings', () => {
    it('names the cloud model in use, not the local model setup would download', async () => {
        useModelStore.setState({ active: CLOUD });
        render(<SetupSettings />);
        expect(await screen.findByText('Running deepseek-v4p1-flash · Fireworks AI')).toBeTruthy();
        expect(screen.queryByText(/Qwen3\.6/)).toBeNull();
    });

    it('says the chat model can\'t be used, not Ready, when its saved cloud key no longer works', async () => {
        const message = "Couldn't restore your last model deepseek-v4p1-flash: Fireworks AI has no working key.";
        useModelStore.setState({ active: { ...CLOUD, restore: { status: 'failed', message, model_id: CLOUD.model! } } });
        render(<SetupSettings />);
        expect(await screen.findByText("Your chat model can't be used yet")).toBeTruthy();
        expect(screen.getByText(message, { exact: false })).toBeTruthy();
        expect(screen.queryByText('Ready')).toBeNull();
        expect(screen.queryByText(/^Running /)).toBeNull();
    });

    it('words the restore failure in the chosen language, like the banner', async () => {
        const message = "Couldn't restore your last model, deepseek-v4p1-flash: it has no working key. Pick a model to continue.";
        const restore = { status: 'failed' as const, message, model: 'deepseek-v4p1-flash', reason: 'it has no working key', reason_code: 'no_key', model_id: CLOUD.model! };
        useModelStore.setState({ active: { ...CLOUD, restore } });
        useChatStore.setState({ locale: 'ar' });
        try {
            render(<SetupSettings />);
            expect(await screen.findByText(/تعذّرت استعادة آخر نموذج استخدمته/)).toBeTruthy();
            expect(screen.getByText(/لا يوجد له مفتاح صالح/)).toBeTruthy();
        } finally {
            useChatStore.setState({ locale: 'en' });
        }
    });

    it('offers a way to pick a model next to the restore failure', async () => {
        const restore = {
            status: 'failed' as const,
            message: 'Your last model was not restored: config.json is not valid JSON. Pick a model.',
            reason: 'config.json is not valid JSON',
            reason_code: 'config_error',
            model_id: CLOUD.model!,
        };
        useModelStore.setState({ active: { ...CLOUD, restore } });
        render(<SetupSettings />);
        expect(await screen.findByText("Your chat model can't be used yet")).toBeTruthy();
        expect(screen.getByText(/Your last model was not restored: config\.json is not valid JSON\. Pick a model\./)).toBeTruthy();
        fireEvent.click(screen.getByRole('button', { name: 'Pick a model' }));
        expect(useChatStore.getState().settingsSection).toBe('model');
    });

    it('keeps saying Ready when the failed restore is about a different model than the one in use', async () => {
        const message = "Couldn't restore your last model old-model: it is not downloaded.";
        useModelStore.setState({ active: { ...LOCAL, restore: { status: 'failed', message, model_id: 'Deleted-Model-GGUF' } } });
        render(<SetupSettings />);
        expect(await screen.findByText('Running Qwen3.6 35B A3B')).toBeTruthy();
        expect(screen.queryByText("Your chat model can't be used yet")).toBeNull();
        expect(screen.queryByText(message)).toBeNull();
    });

    it('says the model server is not answering instead of Ready while it is down', async () => {
        useModelStore.setState({
            active: {
                provider: 'fireworks', model: 'fireworks.deepseek-v4p1-flash', display_name: 'deepseek-v4p1-flash',
                label: 'deepseek-v4p1-flash · Fireworks AI', remote: true, is_default: false,
            } as ActiveModel,
        });
        useChatStore.getState().setSystemStatus({ lemonade_running: false, lemonade_probe: 'down', initialized: true } as never);
        render(<SetupSettings />);
        expect(await screen.findByText("The model server isn't answering")).toBeTruthy();
        expect(screen.queryByText('Ready')).toBeNull();
        expect(screen.queryByText(/^Running /)).toBeNull();
        useChatStore.getState().setSystemStatus(null);
    });

    it('names a local model as every other screen does, not by its id', async () => {
        useModelStore.setState({ active: { ...LOCAL, label: `${QWEN} · local` } });
        render(<SetupSettings />);
        expect(await screen.findByText('Running Qwen3.6 35B A3B')).toBeTruthy();
        expect(screen.queryByText(/GGUF|· local/)).toBeNull();
    });

    it('falls back to the planned model before the active model is known', async () => {
        useModelStore.setState({ active: null });
        render(<SetupSettings />);
        expect(await screen.findByText('Running Qwen3.6 35B A3B')).toBeTruthy();
    });

    it('sends each row to the setting it names, not the top of a tab', async () => {
        render(<SetupSettings />);
        fireEvent.click(await screen.findByRole('button', { name: /Context window/ }));
        expect(useChatStore.getState().settingsSection).toBe('agent');
        expect(useChatStore.getState().settingsJump).toEqual({ section: 'agent', target: '#ctx-size', from: 'setup' });
        fireEvent.click(await screen.findByRole('button', { name: /GPU memory/ }));
        expect(useChatStore.getState().settingsJump?.target).toBe('#settings-gpu-title');
        expect(useChatStore.getState().settingsProvider).toBe('local');
    });

    it('shows the memory figures setup showed, saying what they mean', async () => {
        // The OS sees less than the PC has once the GPU's share is set aside; setup never shows that figure.
        mockedApi.getSetupPlan.mockResolvedValue({ ...plan, capacity_gb: 103.1, system: { physical_memory: '128.0 GB' } } as unknown as SetupPlan);
        mockedApi.getOnboardingPreflight.mockResolvedValue({ gpu_name: 'Radeon', npu_detected: false, ram_gb: 68.3 } as never);
        render(<SetupSettings />);
        expect(await screen.findByText(/96\.0 GB of 128\.0 GB for models/)).toBeTruthy();
        expect(screen.queryByText(/68\.3/)).toBeNull();
    });

    it('offers no row whose setting this setup does not have (#7700)', async () => {
        useModelStore.setState({ active: CLOUD });
        mockedApi.getGpuMemory.mockResolvedValue({ applies: false } as never);
        render(<SetupSettings />);
        await screen.findByRole('button', { name: /Cloud keys/ });
        // A cloud model has no context window to set, this PC no GPU split, a browser no sign-in start.
        expect(screen.queryByRole('button', { name: /Context window/ })).toBeNull();
        expect(screen.queryByRole('button', { name: /GPU memory/ })).toBeNull();
        expect(screen.queryByRole('button', { name: /sign-in/i })).toBeNull();
    });

    it('reports what was detected without sending it to the Model server setting', async () => {
        render(<SetupSettings />);
        const detected = await screen.findByText('Radeon · 59.6 GB');
        expect(detected.closest('button')).toBeNull();
        expect(screen.getAllByRole('button', { name: /Model server/ })).toHaveLength(1);
    });

    // #10948: Setup said 16 installed while the Models panel it opens said 2 downloaded.
    it('counts the chat models the Models panel lists as downloaded, and names the rest', async () => {
        mockedApi.getSetupPlan.mockResolvedValue({
            ...plan,
            catalog: [
                { id: 'Qwen4-35B-A3B-GGUF', name: 'Qwen4 35B A3B', downloaded: true, full_size_gb: 38.2 },
                { id: 'gemma4-it-e4b-FLM', name: 'Gemma 4 E4B NPU', downloaded: true, full_size_gb: 9.1 },
                { id: 'user.embeddinggemma-300m-GGUF', name: 'EmbeddingGemma 300M', downloaded: true, full_size_gb: 0.3 },
                { id: 'Whisper-Base', name: 'Whisper Base', downloaded: true, full_size_gb: 0.1 },
            ],
        } as unknown as SetupPlan);
        const models: ProviderModel[] = [
            { id: 'Qwen4-35B-A3B-GGUF', downloaded: true, size_gb: 38.2 },
            { id: 'gemma4-it-e4b-FLM', downloaded: true, size_gb: 9.1 },
            { id: 'Gemma-4-E4B-it-GGUF', downloaded: false, size_gb: 6 },
        ] as ProviderModel[];
        mockedApi.listProviderModels.mockResolvedValue({ provider: 'local', models } as never);
        render(<SetupSettings />);
        expect(await screen.findByText('Downloaded: 2, 47.3 GB')).toBeTruthy();
        expect(screen.getByText('Other downloads')).toBeTruthy();
        expect(screen.getByText('EmbeddingGemma 300M, Whisper Base · 400 MB')).toBeTruthy();
        expect(screen.queryByText(/Installed:/)).toBeNull();
    });

    it('keeps the sizes left to right in Arabic', async () => {
        mockedApi.listProviderModels.mockResolvedValue({
            provider: 'local', models: [{ id: QWEN, downloaded: true, size_gb: 23.3 }],
        } as never);
        useChatStore.setState({ locale: 'ar' });
        try {
            render(<SetupSettings />);
            // Each size is its own left-to-right isolate, so it never reads "GB 23.3".
            expect(await screen.findByText(/تم تنزيلها.*\u206623\.3 GB\u2069/)).toBeTruthy();
            expect(screen.getByText(/EmbeddingGemma 300M.*\u2066300 MB\u2069/)).toBeTruthy();
        } finally {
            useChatStore.setState({ locale: 'en' });
        }
    });

    it('leaves a downloaded model the Models panel shows as unable to run out of its count', async () => {
        mockedApi.getSetupPlan.mockResolvedValue({
            ...plan,
            catalog: [{ id: 'Big-GGUF', name: 'Big', downloaded: true, full_size_gb: 90 }],
        } as unknown as SetupPlan);
        mockedApi.listProviderModels.mockResolvedValue({
            provider: 'local', models: [{ id: 'Big-GGUF', downloaded: true, size_gb: 90, available: false }],
        } as never);
        render(<SetupSettings />);
        expect(await screen.findByText('Downloaded: 0, 0.0 GB')).toBeTruthy();
        expect(screen.getByText('Big · 90.0 GB')).toBeTruthy();
    });

    it('says why the count is missing when the model list cannot be read', async () => {
        mockedApi.listProviderModels.mockRejectedValue(new Error('Lemonade answered /models with HTTP 404.'));
        render(<SetupSettings />);
        expect(await screen.findByRole('alert')).toHaveTextContent('Lemonade answered /models with HTTP 404.');
        expect(screen.queryByText(/Downloaded:/)).toBeNull();
    });
});
