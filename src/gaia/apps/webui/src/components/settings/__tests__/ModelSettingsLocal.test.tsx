// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Settings › Models › Model provider for local models: no device switch (#5214), each model's
 * device, fit, size and speed, the models this PC cannot run (#5209), and the
 * context size (#5213).
 */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AgentSettings } from '../AgentSettings';
import { ModelSettings } from '../ModelSettings';
import { useModelStore } from '../../../stores/modelStore';
import { useChatStore } from '../../../stores/chatStore';
import * as api from '../../../services/api';
import * as thinkingApi from '../../../services/thinkingApi';
import { mockSetupApis } from '../../../test/setupApiMocks';
import type { ActiveModel, ContextChoice, ProviderInfo, ProviderModel } from '../../../types';

vi.mock('../../../services/api');
vi.mock('../../../services/thinkingApi');

const mockedApi = vi.mocked(api);
const mockedThinking = vi.mocked(thinkingApi);

const QWEN = 'Qwen3.6-35B-A3B-GGUF';
const ACTIVE: ActiveModel = {
    provider: 'local', model: QWEN, display_name: 'Qwen3.6 35B A3B', label: 'Qwen', remote: false,
    is_default: true, downloaded: true,
};
const LOCAL: ProviderInfo = { id: 'local', name: 'Local', remote: false, privacy_notice: 'Runs on this PC.' };

function local(id: string, over: Partial<ProviderModel>): ProviderModel {
    return {
        id, context_length: null, downloaded: true, labels: [], rank: null, note: null, evidence: null,
        state: 'downloaded', available: true, unavailable_reason: null, fits: true, ...over,
    };
}

const MODELS = [
    local(QWEN, {
        display_name: 'Qwen3.6 35B A3B', state: 'loaded', size_gb: 21.7, tokens_per_second: 52,
        placement: { device: 'gpu', backend: 'vulkan', label: 'GPU · Vulkan', source: 'reported', warning: null },
    }),
    local('Gemma-4-E4B-it-GGUF', {
        display_name: 'Gemma 4 E4B', size_gb: 5.6,
        placement: { device: 'gpu', backend: 'vulkan', label: 'GPU · Vulkan', source: 'expected', warning: null },
    }),
    local('gemma4-it-e2b-FLM', {
        display_name: 'Gemma 4 E2B', available: false, fits: true,
        unavailable_reason: 'needs an AMD Ryzen AI NPU and its driver (No NPU)',
        placement: { device: 'npu', backend: 'flm', label: 'NPU · FLM', source: 'expected', warning: null },
    }),
];

const CTX: ContextChoice = {
    model: QWEN, display_name: 'Qwen3.6 35B A3B', chosen: null, automatic: 262144, min: 65536,
    max_fit: 262144, options: [65536, 131072, 262144], loaded_ctx: 262144, memory_source: 'AMD iGPU', note: null,
};

beforeEach(() => {
    vi.clearAllMocks();
    mockSetupApis(mockedApi);
    useModelStore.setState({ active: ACTIVE, error: null, restoreNotice: null, names: {} });
    useChatStore.setState({ systemStatus: null });
    mockedApi.listProviders.mockResolvedValue({ providers: [LOCAL], active: ACTIVE, lemonade_error: null });
    mockedApi.listProviderModels.mockResolvedValue({
        provider: 'local', models: MODELS, memory_gb: 112, memory_source: 'AMD iGPU', capacity_error: null,
    });
    mockedApi.getContextCap.mockResolvedValue({ max_context_tokens: null, min: 8192, max: 16777216, options: [32768, 65536, 131072, 262144, 524288, 1048576], note: null });
    mockedThinking.getThinkingChoice.mockResolvedValue({ model: 'm', display_name: 'm', chosen: null, options: [] });
    mockedApi.getContextChoice.mockResolvedValue(CTX);
    mockedApi.setContextChoice.mockImplementation(async (_m, ctx) => ({
        ...CTX, chosen: ctx, reload: { started: true, reason: null },
    }));
});

const ROW_NAME = { selector: '.model-row-name' };

async function renderLocal() {
    render(<ModelSettings />);
    return screen.findByText('Gemma 4 E4B', ROW_NAME);
}

/** Settings › Models, where the model in use, its context size and thinking level live. */
async function renderAgent() {
    render(<AgentSettings />);
    const card = await screen.findByRole('region', { name: 'Model in use' });
    await within(card).findByText('Loaded');
    return card;
}

describe('ModelSettings local models', () => {
    it.each([[6.4, '6.0 GB'], [0, '0.0 GB']] as const)('shows a %s GB model budget even when the device has more memory', async (budget, display) => {
        mockedApi.listProviderModels.mockResolvedValue({
            provider: 'local', models: MODELS, memory_gb: 9.7, capacity_gb: budget,
            memory_source: 'AMD iGPU', capacity_error: null,
        });
        await renderLocal();
        expect(await screen.findByText(`Memory for models: ${display} (AMD iGPU).`)).toBeInTheDocument();
    });

    it('has no CPU/GPU/NPU switch', async () => {
        await renderLocal();
        expect(screen.queryByText('Run local models on')).not.toBeInTheDocument();
        expect(screen.queryByRole('radiogroup', { name: 'Device' })).not.toBeInTheDocument();
    });

    it('shows each model\'s device, size, speed and fit', async () => {
        await renderLocal();
        const qwen = screen.getByText('Qwen3.6 35B A3B', ROW_NAME).closest('li') as HTMLElement;
        expect(within(qwen).getByText('GPU · Vulkan · 21.7 GB on disk · 52 tok/s measured here')).toBeInTheDocument();
        expect(within(qwen).getByText('Fits this PC')).toBeInTheDocument();
        expect(within(qwen).getByText('Loaded')).toBeInTheDocument();
        const gemma = screen.getByText('Gemma 4 E4B', ROW_NAME).closest('li') as HTMLElement;
        expect(within(gemma).getByText(/GPU · Vulkan \(expected\)/)).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Show all models' })).not.toBeInTheDocument();
    });

    it('lists models this PC cannot run separately, with why', async () => {
        await renderLocal();
        const section = screen.getByText('Not available on this PC').closest('details') as HTMLElement;
        expect((section as HTMLDetailsElement).open).toBe(false);
        expect(within(section).getByText('1')).toBeInTheDocument();
        expect(within(section).getByText('Gemma 4 E2B')).toBeInTheDocument();
        expect(within(section).getByText(/needs an AMD Ryzen AI NPU/)).toBeInTheDocument();
        expect(within(section).queryByRole('button', { name: /^Use / })).not.toBeInTheDocument();
    });

    it('leads Settings › Models with the model in use, what it runs on, and its context size', async () => {
        const card = await renderAgent();
        expect(within(card).getByText('Qwen3.6 35B A3B', { selector: '.model-in-use-name' })).toBeInTheDocument();
        expect(within(card).getByText('GPU')).toBeInTheDocument();
        expect(within(card).getByText('Loaded')).toBeInTheDocument();
        expect(await within(card).findByLabelText('Context size')).toHaveValue('auto');
    });

    it('says when the model in use is one this PC cannot run yet', async () => {
        useModelStore.setState({ active: { ...ACTIVE, model: 'gemma4-it-e2b-FLM', display_name: 'Gemma 4 E2B' } });
        render(<AgentSettings />);
        const card = await screen.findByRole('region', { name: 'Model in use' });
        expect(await within(card).findByRole('alert')).toHaveTextContent('it can’t run on this PC yet');
    });

    it('marks a model in use that cannot run yet in the list of models this PC cannot run', async () => {
        useModelStore.setState({ active: { ...ACTIVE, model: 'gemma4-it-e2b-FLM', display_name: 'Gemma 4 E2B' } });
        await renderLocal();
        const section = screen.getByText('Not available on this PC').closest('details') as HTMLElement;
        expect(within(section).getByText('In use · can’t run yet')).toBeInTheDocument();
        expect(within(section).queryByText('In use')).not.toBeInTheDocument();
    });

    it('does not warn about a model in use that runs', async () => {
        const card = await renderAgent();
        expect(within(card).queryByRole('alert')).not.toBeInTheDocument();
    });

    it('asks before the provider download and confirms just that model', async () => {
        mockedApi.setupConfirmFrom.mockReturnValueOnce({
            code: 'low_disk', message: 'server text', acknowledge: 'acknowledge_low_disk',
            need_gb: 37.4, free_gb: 37.5, free_up_gb: 9.9, reserve_gb: 10, path: 'C:/hub',
        });
        mockedApi.downloadModel.mockRejectedValueOnce(new Error('conflict'));
        mockedApi.listProviderModels.mockResolvedValue({
            provider: 'local', memory_gb: 112, memory_source: 'AMD iGPU', capacity_error: null,
            models: [...MODELS, local('Big-GGUF', { display_name: 'Big Model', downloaded: false, state: 'not_downloaded' })],
        });
        await renderLocal();
        fireEvent.click(screen.getByText('Available to download'));
        fireEvent.click(screen.getByRole('button', { name: 'Download Big Model' }));
        const warning = await screen.findByRole('alertdialog', { name: 'This leaves little free disk space' });
        expect(warning).toHaveTextContent('100 MB');
        expect(warning).toHaveTextContent('9.9 GB');
        expect(within(warning).getByRole('button', { name: 'Cancel' })).toHaveFocus();
        fireEvent.click(within(warning).getByRole('button', { name: 'Download anyway' }));
        await waitFor(() => expect(mockedApi.downloadModel).toHaveBeenNthCalledWith(2, 'Big-GGUF', false, false, true));
    });

    it('groups models and keeps the download group closed until it is needed', async () => {
        mockedApi.listProviderModels.mockResolvedValue({
            provider: 'local', memory_gb: 112, memory_source: 'AMD iGPU', capacity_error: null,
            models: [...MODELS, local('Big-GGUF', { display_name: 'Big Model', downloaded: false, state: 'not_downloaded' })],
        });
        await renderLocal();
        const group = (name: string) => screen.getByText(name).closest('details') as HTMLDetailsElement;
        expect(group('Downloaded').open).toBe(true);
        expect(group('Available to download').open).toBe(false);
        expect(within(group('Available to download')).getByText('Big Model')).toBeInTheDocument();
    });

    it('opens every group a search matches, and closes them after', async () => {
        const many = Array.from({ length: 6 }, (_, i) => local(`Extra-${i}`, { display_name: `Extra ${i}`, downloaded: false, state: 'not_downloaded' }));
        mockedApi.listProviderModels.mockResolvedValue({
            provider: 'local', models: [...MODELS, ...many], memory_gb: 112, memory_source: 'AMD iGPU', capacity_error: null,
        });
        await renderLocal();
        const search = screen.getByRole('searchbox', { name: 'Search models' });
        fireEvent.change(search, { target: { value: 'extra 3' } });
        expect((screen.getByText('Available to download').closest('details') as HTMLDetailsElement).open).toBe(true);
        fireEvent.change(search, { target: { value: '' } });
        expect((screen.getByText('Available to download').closest('details') as HTMLDetailsElement).open).toBe(false);
    });

    it('holds a searched group open against a click on its header', async () => {
        const many = Array.from({ length: 6 }, (_, i) => local(`Extra-${i}`, { display_name: `Extra ${i}`, downloaded: false, state: 'not_downloaded' }));
        mockedApi.listProviderModels.mockResolvedValue({
            provider: 'local', models: [...MODELS, ...many], memory_gb: 112, memory_source: 'AMD iGPU', capacity_error: null,
        });
        await renderLocal();
        fireEvent.change(screen.getByRole('searchbox', { name: 'Search models' }), { target: { value: 'extra' } });
        const summary = screen.getByText('Available to download').closest('summary') as HTMLElement;
        expect(fireEvent.click(summary)).toBe(false);
    });

    it('keeps a running download on screen in its group', async () => {
        mockedApi.listProviderModels.mockResolvedValue({
            provider: 'local', memory_gb: 112, memory_source: 'AMD iGPU', capacity_error: null,
            models: [...MODELS, local('Big-GGUF', {
                display_name: 'Big Model', downloaded: false, state: 'not_downloaded',
                download_progress: { state: 'downloading', percent: 40 } as ProviderModel['download_progress'],
            })],
        });
        await renderLocal();
        expect((screen.getByText('Available to download').closest('details') as HTMLDetailsElement).open).toBe(true);
        expect(screen.getByRole('progressbar', { name: 'Downloading Big Model' })).toBeInTheDocument();
    });

    it("shows what a download is doing when the backend says, and the percent otherwise", async () => {
        mockedApi.listProviderModels.mockResolvedValue({
            provider: 'local', memory_gb: 112, memory_source: 'AMD iGPU', capacity_error: null,
            models: [...MODELS,
                local('Npu-FLM', {
                    display_name: 'NPU Model', downloaded: false, state: 'not_downloaded',
                    download_progress: { state: 'downloading', percent: 0, message: 'Installing the NPU backend' } as ProviderModel['download_progress'],
                }),
                local('Big-GGUF', {
                    display_name: 'Big Model', downloaded: false, state: 'not_downloaded',
                    download_progress: { state: 'downloading', percent: 40 } as ProviderModel['download_progress'],
                })],
        });
        await renderLocal();
        expect(screen.getByText('Installing the NPU backend')).toBeInTheDocument();
        expect(screen.getByText('40%')).toBeInTheDocument();
    });

    it("names a 1M window the user's server loaded as 1M under Automatic", async () => {
        mockedApi.getContextChoice.mockResolvedValue({ ...CTX, automatic: 1048576, loaded_ctx: 1048576 });
        await renderAgent();
        const select = await screen.findByLabelText('Context size');
        expect(within(select).getAllByRole('option')[0]).toHaveTextContent('Automatic (1M)');
    });

    it('offers context sizes up to what fits, with Automatic first', async () => {
        await renderAgent();
        const select = await screen.findByLabelText('Context size');
        const options = within(select).getAllByRole('option').map((o) => o.textContent);
        expect(options).toEqual(['Automatic (256K)', '64K tokens', '128K tokens', '256K tokens']);
        expect(screen.getByText(/Up to 256K, the most Qwen3.6 35B A3B can hold on this PC/)).toBeInTheDocument();
    });

    it('saves a size; the backend reloads the model through its checked path', async () => {
        await renderAgent();
        fireEvent.change(await screen.findByLabelText('Context size'), { target: { value: '131072' } });
        await waitFor(() => expect(mockedApi.setContextChoice).toHaveBeenCalledWith(QWEN, 131072));
        expect(await screen.findByText(/Reloading Qwen3.6 35B A3B at 128K/)).toBeInTheDocument();
        expect(mockedApi.loadModel).not.toHaveBeenCalled();
    });

    it('waits for a running reply instead of reloading under it', async () => {
        mockedApi.setContextChoice.mockResolvedValue({ ...CTX, chosen: 131072, reload: { started: false, reason: 'busy' } });
        await renderAgent();
        fireEvent.change(await screen.findByLabelText('Context size'), { target: { value: '131072' } });
        expect(await screen.findByText(/GAIA is answering right now/)).toBeInTheDocument();
    });

    it('waits for the new-chat warm-up too', async () => {
        mockedApi.setContextChoice.mockResolvedValue({ ...CTX, chosen: 131072, reload: { started: false, reason: 'warm_up' } });
        await renderAgent();
        fireEvent.change(await screen.findByLabelText('Context size'), { target: { value: '131072' } });
        expect(await screen.findByText(/getting the model ready for a new chat/)).toBeInTheDocument();
    });

    it('says nothing reloads when the model is already at that size', async () => {
        mockedApi.setContextChoice.mockResolvedValue({ ...CTX, chosen: null, reload: { started: false, reason: 'already_loaded' } });
        mockedApi.getContextChoice.mockResolvedValue({ ...CTX, chosen: 131072 });
        await renderAgent();
        fireEvent.change(await screen.findByLabelText('Context size'), { target: { value: 'auto' } });
        expect(await screen.findByText(/is already loaded at the automatic size, so nothing reloads/)).toBeInTheDocument();
    });

    it('keeps the new model’s choice if the previous read finishes last', async () => {
        type Choice = Awaited<ReturnType<typeof thinkingApi.getThinkingChoice>>;
        let finish!: (choice: Choice) => void;
        const pending = new Promise<Choice>((resolve) => { finish = resolve; });
        const next = 'Qwen4-35B-A3B-UD-Q4_K_XL-Loom';
        mockedThinking.getThinkingChoice.mockImplementation(async (model) =>
            model === QWEN ? pending : { model, display_name: 'Next', chosen: 'high', options: ['high', 'xhigh'] },
        );
        await renderAgent();
        expect(mockedThinking.getThinkingChoice).toHaveBeenCalledWith(QWEN);
        act(() => useModelStore.setState({ active: { ...ACTIVE, model: next } }));
        expect(await screen.findByLabelText('Thinking level')).toHaveValue('high');
        await act(async () => {
            finish({ model: QWEN, display_name: 'First', chosen: 'low', options: ['low'] });
            await pending;
        });
        expect(screen.getByLabelText('Thinking level')).toHaveValue('high');
    });

    it('offers no thinking level for a model that takes none', async () => {
        await renderAgent();
        await screen.findByLabelText('Context size');
        expect(screen.queryByLabelText('Thinking level')).not.toBeInTheDocument();
    });

    it('offers the thinking levels the model takes and saves the one chosen', async () => {
        const THINK = { model: QWEN, display_name: 'Qwen', chosen: null, options: ['low', 'xhigh'] };
        mockedThinking.getThinkingChoice.mockResolvedValue(THINK);
        mockedThinking.setThinkingChoice.mockImplementation(async (_m, level) => ({ ...THINK, chosen: level }));
        await renderAgent();
        const select = await screen.findByLabelText('Thinking level') as HTMLSelectElement;
        expect(Array.from(select.options).map((o) => o.text)).toEqual(['Automatic', 'Low', 'Extra high']);
        fireEvent.change(select, { target: { value: 'xhigh' } });
        await waitFor(() => expect(mockedThinking.setThinkingChoice).toHaveBeenCalledWith(QWEN, 'xhigh'));
        expect(await screen.findByText('Saved. It applies from your next message.')).toBeInTheDocument();
        expect(select.value).toBe('xhigh');
    });

    it('Automatic clears the saved thinking level', async () => {
        mockedThinking.getThinkingChoice.mockResolvedValue({ model: QWEN, display_name: 'Qwen', chosen: 'low', options: ['low', 'xhigh'] });
        mockedThinking.setThinkingChoice.mockResolvedValue({ model: QWEN, display_name: 'Qwen', chosen: null, options: ['low', 'xhigh'] });
        await renderAgent();
        fireEvent.change(await screen.findByLabelText('Thinking level'), { target: { value: 'auto' } });
        await waitFor(() => expect(mockedThinking.setThinkingChoice).toHaveBeenCalledWith(QWEN, null));
    });

    it('offers a reset when the model no longer takes the saved level', async () => {
        mockedThinking.getThinkingChoice.mockResolvedValue({ model: QWEN, display_name: 'Qwen', chosen: null, stale: 'medium', options: [] });
        mockedThinking.setThinkingChoice.mockResolvedValue({ model: QWEN, display_name: 'Qwen', chosen: null, stale: null, options: [] });
        await renderAgent();
        expect(await screen.findByText(/no longer takes the thinking level saved for it \(medium\)/)).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Reset to Automatic' }));
        await waitFor(() => expect(mockedThinking.setThinkingChoice).toHaveBeenCalledWith(QWEN, null));
        await waitFor(() => expect(screen.queryByRole('button', { name: 'Reset to Automatic' })).not.toBeInTheDocument());
    });

    it('shows why a thinking level could not be saved', async () => {
        mockedThinking.getThinkingChoice.mockResolvedValue({ model: QWEN, display_name: 'Qwen', chosen: null, options: ['low'] });
        mockedThinking.setThinkingChoice.mockRejectedValue(new Error("'low' is not a thinking level Qwen takes."));
        await renderAgent();
        fireEvent.change(await screen.findByLabelText('Thinking level'), { target: { value: 'low' } });
        expect(await screen.findByText("'low' is not a thinking level Qwen takes.")).toBeInTheDocument();
    });

    it('Automatic clears the saved size', async () => {
        mockedApi.getContextChoice.mockResolvedValue({ ...CTX, chosen: 131072 });
        await renderAgent();
        fireEvent.change(await screen.findByLabelText('Context size'), { target: { value: 'auto' } });
        await waitFor(() => expect(mockedApi.setContextChoice).toHaveBeenCalledWith(QWEN, null));
        expect(await screen.findByText(/Reloading Qwen3.6 35B A3B at the automatic size/)).toBeInTheDocument();
    });

    it('shows a refusal from the server', async () => {
        mockedApi.setContextChoice.mockRejectedValue(new Error('256K is not offered for this model on this PC.'));
        await renderAgent();
        fireEvent.change(await screen.findByLabelText('Context size'), { target: { value: '262144' } });
        expect(await screen.findByRole('alert')).toHaveTextContent('not offered');
    });
});
