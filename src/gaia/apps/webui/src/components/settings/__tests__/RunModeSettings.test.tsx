// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Settings › Models › Model provider's run-mode cards: Local, AMD LLM Gateway and Cloud, what serves each capability, customize and reset. */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { RunModeSettings } from '../RunModeSettings';
import { useActiveAgentStore } from '../../../stores/activeAgentStore';
import { useModelStore } from '../../../stores/modelStore';
import { useChatStore } from '../../../stores/chatStore';
import * as api from '../../../services/api';
import { runModesView } from '../../../test/runModes';
import { translate } from '../../../i18n/registry';
import type { ActiveModel, ProviderInfo, ProviderModel } from '../../../types';

vi.mock('../../../services/api');

const mockedApi = vi.mocked(api);

const GEMMA = 'Gemma-4-E4B-it-GGUF';
const QWEN = 'Qwen3.6-35B-A3B-GGUF';
const DEEPSEEK = 'fireworks.deepseek-v4p1-flash';
const GLM = 'fireworks.glm-5p3-flash';

const ACTIVE: ActiveModel = { provider: 'local', model: GEMMA, label: 'Gemma', remote: false, is_default: true, downloaded: true };
const LOCAL: ProviderInfo = { id: 'local', name: 'Local', remote: false, privacy_notice: 'Runs on this PC.' };
const FIREWORKS: ProviderInfo = {
    id: 'fireworks', name: 'Fireworks AI', remote: true, models_discovered: true, privacy_notice: 'Sent to Fireworks AI.',
};

function model(id: string, over: Partial<ProviderModel> = {}): ProviderModel {
    return { id, context_length: null, downloaded: true, labels: [], rank: null, note: null, evidence: null, ...over };
}

function serve(fireworks: ProviderInfo = FIREWORKS, local: ProviderModel[] = [model(GEMMA), model(QWEN, { tight: true })]) {
    mockedApi.listProviders.mockResolvedValue({ providers: [LOCAL, fireworks], active: ACTIVE, lemonade_error: null });
    mockedApi.listProviderModels.mockImplementation(async (id) => ({
        provider: id,
        models: id === 'local' ? local : [model(DEEPSEEK, { rank: 1 }), model(GLM, { rank: 2 })],
    }));
}

beforeEach(() => {
    vi.clearAllMocks();
    useActiveAgentStore.setState({ current: null });
    useModelStore.setState({ active: ACTIVE, error: null, restoreNotice: null, queued: null, names: {} });
    useChatStore.setState({ settingsSection: 'model', settingsProvider: null, settingsJump: null, isStreaming: false });
    serve();
    mockedApi.getRunModes.mockResolvedValue(runModesView('local', { local: GEMMA, cloud: DEEPSEEK }));
    mockedApi.getActiveModel.mockResolvedValue(ACTIVE);
    mockedApi.listSessions.mockResolvedValue({ sessions: [], total: 0 });
});

const card = async (name: 'Local' | 'AMD LLM Gateway' | 'Cloud') => {
    const region = await screen.findByRole('region', { name: new RegExp(`^${name}`) });
    await waitFor(() => expect(region).not.toHaveAttribute('aria-busy'));
    return region;
};

describe('RunModeSettings', () => {
    it('shows Local and Cloud, marks the one in use, and says what serves each capability', async () => {
        render(<RunModeSettings />);
        const local = await card('Local');
        const cloud = await card('Cloud');
        expect(within(local).getByText('In use')).toBeInTheDocument();
        expect(within(cloud).queryByText('In use')).not.toBeInTheDocument();
        expect(within(local).getByText('On this PC')).toBeInTheDocument();
        expect(within(cloud).getByText('Third-party providers')).toBeInTheDocument();
        // No gateway on this network, so no gateway card.
        expect(screen.queryByRole('region', { name: /^AMD LLM Gateway/ })).not.toBeInTheDocument();

        for (const label of ['Reading images', 'Transcribing audio', 'Reading aloud', 'Creating images', 'Documents and memory']) {
            expect(within(local).getByText(label)).toBeInTheDocument();
        }
        // Cloud says why each of these stays here, and never claims Fireworks runs it.
        expect(within(cloud).getAllByText('Not offered by Fireworks AI.')).toHaveLength(3);
        expect(within(cloud).getAllByText('Not tested on Fireworks AI yet.')).toHaveLength(2);
        expect(within(local).queryByText(/Not offered by|Not tested on/)).not.toBeInTheDocument();
    });

    it('offers only models the mode can run: downloaded ones for Local, the provider’s for Cloud', async () => {
        serve(FIREWORKS, [model(GEMMA), model(QWEN, { downloaded: false }), model('NPU-FLM', { available: false })]);
        render(<RunModeSettings />);
        const local = within(await card('Local')).getByLabelText('Chat') as HTMLSelectElement;
        expect(Array.from(local.options).map((o) => o.value)).toEqual([GEMMA]);
        const cloud = within(await card('Cloud')).getByLabelText('Chat') as HTMLSelectElement;
        expect(Array.from(cloud.options).map((o) => o.value)).toEqual([DEEPSEEK, GLM]);
        expect(cloud.options[0].textContent).toContain('(recommended)');
    });

    it('switches mode with Use Cloud and re-reads the model everywhere', async () => {
        mockedApi.selectRunMode.mockResolvedValue(runModesView('cloud', { local: GEMMA, cloud: DEEPSEEK }));
        render(<RunModeSettings />);
        fireEvent.click(within(await card('Cloud')).getByRole('button', { name: 'Use Cloud' }));
        await waitFor(() => expect(mockedApi.selectRunMode).toHaveBeenCalledWith('cloud'));
        await waitFor(() => expect(mockedApi.getActiveModel).toHaveBeenCalled());
        expect(within(await card('Cloud')).getByText('In use')).toBeInTheDocument();
    });

    it('saves a new chat model for a mode', async () => {
        mockedApi.updateRunMode.mockResolvedValue(
            runModesView('local', { local: GEMMA, cloud: GLM }, { cloud: { customized: true, default_display_name: 'deepseek-v4p1-flash' } }),
        );
        render(<RunModeSettings />);
        const cloud = await card('Cloud');
        fireEvent.change(within(cloud).getByLabelText('Chat'), { target: { value: GLM } });
        await waitFor(() => expect(mockedApi.updateRunMode).toHaveBeenCalledWith('cloud', GLM));
        await waitFor(() => expect((within(cloud).getByLabelText('Chat') as HTMLSelectElement).value).toBe(GLM));
    });

    it('enables Reset to defaults only for a customized mode, and resets it', async () => {
        mockedApi.getRunModes.mockResolvedValue(
            runModesView('local', { local: GEMMA, cloud: GLM }, { cloud: { customized: true, default_display_name: 'deepseek-v4p1-flash' } }),
        );
        mockedApi.resetRunMode.mockResolvedValue(runModesView('local', { local: GEMMA, cloud: DEEPSEEK }));
        render(<RunModeSettings />);
        const localReset = within(await card('Local')).getByRole('button', { name: 'Reset to defaults' });
        expect(localReset).toBeDisabled();
        expect(localReset).toHaveAttribute('title', 'Already on its defaults');
        const cloudReset = within(await card('Cloud')).getByRole('button', { name: 'Reset to defaults' });
        expect(cloudReset).toBeEnabled();
        expect(cloudReset).toHaveAttribute('title', 'Go back to deepseek-v4p1-flash');

        fireEvent.click(cloudReset);
        await waitFor(() => expect(mockedApi.resetRunMode).toHaveBeenCalledWith('cloud'));
        await waitFor(() => expect(within(screen.getByRole('region', { name: /^Cloud/ })).getByRole('button', { name: 'Reset to defaults' })).toBeDisabled());
    });

    it('asks for a key before Cloud can be used, and opens the key field', async () => {
        serve({ ...FIREWORKS, models_discovered: false });
        render(<RunModeSettings />);
        const cloud = await card('Cloud');
        expect(within(cloud).getByText('Not connected')).toBeInTheDocument();
        expect(within(cloud).getByRole('button', { name: 'Use Cloud' })).toBeDisabled();
        expect(within(cloud).queryByLabelText('Chat', { selector: 'select' })).not.toBeInTheDocument();

        fireEvent.click(within(cloud).getByRole('button', { name: 'Connect a provider' }));
        const state = useChatStore.getState();
        expect(state.settingsSection).toBe('model');
        expect(state.settingsProvider).toBe('fireworks');
        expect(state.settingsJump?.target).toBe('[data-settings-target="cloud-key"]');
    });

    it('on a network that reaches the AMD gateway, gives it its own card that connects it', async () => {
        const gateway: ProviderInfo = {
            id: 'amd', name: 'AMD LLM Gateway', remote: true, models_discovered: false, privacy_notice: 'Sent to your gateway.',
            network: { reachable: true, detail: null },
        };
        mockedApi.listProviders.mockResolvedValue({
            providers: [LOCAL, { ...FIREWORKS, models_discovered: false }, gateway], active: ACTIVE, lemonade_error: null,
        });
        render(<RunModeSettings />);
        const own = await card('AMD LLM Gateway');
        expect(within(own).getByText("AMD's network")).toBeInTheDocument();
        fireEvent.click(within(own).getByRole('button', { name: 'Connect' }));
        expect(useChatStore.getState().settingsProvider).toBe('amd');
        // Cloud's key is a third party's, never the gateway's.
        fireEvent.click(within(await card('Cloud')).getByRole('button', { name: 'Connect a provider' }));
        expect(useChatStore.getState().settingsProvider).toBe('fireworks');
    });

    it('lists gateway models only under the gateway, and none under Cloud', async () => {
        const gateway: ProviderInfo = {
            id: 'amd', name: 'AMD LLM Gateway', remote: true, models_discovered: true, privacy_notice: 'Sent to your gateway.',
            network: { reachable: true, detail: null },
        };
        mockedApi.listProviders.mockResolvedValue({ providers: [LOCAL, FIREWORKS, gateway], active: ACTIVE, lemonade_error: null });
        mockedApi.listProviderModels.mockImplementation(async (id) => ({
            provider: id,
            models: id === 'local' ? [model(GEMMA)]
                : id === 'amd' ? [model('amd.DeepSeek-V4.1-Flash', { rank: 1 }), model('amd.Gemma-4-31B')]
                : [model(DEEPSEEK, { rank: 1 }), model(GLM)],
        }));
        render(<RunModeSettings />);
        const own = within(await card('AMD LLM Gateway')).getByLabelText('Chat') as HTMLSelectElement;
        expect(Array.from(own.options).map((o) => o.value)).toEqual(['amd.DeepSeek-V4.1-Flash', 'amd.Gemma-4-31B']);
        const cloud = within(await card('Cloud')).getByLabelText('Chat') as HTMLSelectElement;
        expect(Array.from(cloud.options).map((o) => o.value)).toEqual([DEEPSEEK, GLM]);
    });

    it('keeps the gateway card while it is in use, even off AMD’s network', async () => {
        mockedApi.getRunModes.mockResolvedValue(runModesView('gateway', { local: GEMMA, cloud: DEEPSEEK }));
        render(<RunModeSettings />);
        const own = await card('AMD LLM Gateway');
        expect(within(own).getByText('In use')).toBeInTheDocument();
    });

    it('leaves Add your key on Fireworks when the gateway is out of reach', async () => {
        const gateway: ProviderInfo = {
            id: 'amd', name: 'AMD LLM Gateway', remote: true, models_discovered: false, privacy_notice: 'Sent to your gateway.',
            network: { reachable: false, detail: "can't reach llm-api.amd.com" },
        };
        mockedApi.listProviders.mockResolvedValue({
            providers: [LOCAL, { ...FIREWORKS, models_discovered: false }, gateway], active: ACTIVE, lemonade_error: null,
        });
        render(<RunModeSettings />);
        fireEvent.click(within(await card('Cloud')).getByRole('button', { name: 'Connect a provider' }));
        expect(useChatStore.getState().settingsProvider).toBe('fireworks');
        expect(screen.queryByRole('region', { name: /^AMD LLM Gateway/ })).not.toBeInTheDocument();
    });

    it('says a saved key that found no models is not working, and opens the key field', async () => {
        serve({ ...FIREWORKS, models_discovered: false, key_source: 'environment' });
        render(<RunModeSettings />);
        const cloud = await card('Cloud');
        expect(within(cloud).getByText(/has a Fireworks AI key, but it found no models/)).toBeInTheDocument();
        expect(within(cloud).getByRole('button', { name: 'Use Cloud' })).toBeDisabled();
        fireEvent.click(within(cloud).getByRole('button', { name: 'Check your key' }));
        expect(useChatStore.getState().settingsJump?.target).toBe('[data-settings-target="cloud-key"]');
    });

    it('says Local only blocks Cloud and points at Privacy', async () => {
        serve({ ...FIREWORKS, models_discovered: false, blocked: true });
        render(<RunModeSettings />);
        const cloud = await card('Cloud');
        expect(within(cloud).getByText(/Blocked by Local only/)).toBeInTheDocument();
        expect(within(cloud).getByRole('button', { name: 'Use Cloud' })).toBeDisabled();
        fireEvent.click(within(cloud).getByRole('button', { name: 'Open Privacy' }));
        expect(useChatStore.getState().settingsSection).toBe('privacy');
    });

    it('says Local cannot be used until its model is downloaded', async () => {
        useModelStore.setState({ active: { ...ACTIVE, provider: 'fireworks', model: DEEPSEEK, remote: true } });
        serve(FIREWORKS, [model(QWEN, { downloaded: false })]);
        mockedApi.getRunModes.mockResolvedValue(runModesView('cloud', { local: QWEN, cloud: DEEPSEEK }));
        render(<RunModeSettings />);
        const local = await card('Local');
        expect(within(local).getByText(`${QWEN} isn't downloaded yet, so Local can't be used.`)).toBeInTheDocument();
        expect(within(local).getByRole('button', { name: 'Use Local' })).toBeDisabled();
        fireEvent.click(within(local).getByRole('button', { name: 'Download it' }));
        expect(useChatStore.getState().settingsSection).toBe('model');
        expect(useChatStore.getState().settingsProvider).toBe('local');
    });

    it('shows a refused change next to the mode it was for, and changes nothing', async () => {
        mockedApi.selectRunMode.mockRejectedValue(new Error("Can't switch: Fireworks AI has no working key."));
        render(<RunModeSettings />);
        const cloud = await card('Cloud');
        fireEvent.click(within(cloud).getByRole('button', { name: 'Use Cloud' }));
        expect(await within(cloud).findByRole('alert')).toHaveTextContent('Fireworks AI has no working key');
        expect(within(await card('Local')).getByText('In use')).toBeInTheDocument();
    });

    it('holds mode changes while a reply is being written', async () => {
        useChatStore.setState({ isStreaming: true });
        render(<RunModeSettings />);
        const cloud = await card('Cloud');
        expect(screen.getByText('A reply is being written. You can change modes when it finishes.')).toBeInTheDocument();
        expect(within(cloud).getByRole('button', { name: 'Use Cloud' })).toBeDisabled();
        expect(within(await card('Local')).getByLabelText('Chat')).toBeDisabled();
    });

    it('says when a capability is off on this PC instead of naming a model', async () => {
        const view = runModesView('local', { local: GEMMA, cloud: DEEPSEEK });
        for (const m of view.modes) {
            m.capabilities = m.capabilities.map((c) => (c.id === 'read_aloud' ? { ...c, model: null, display_name: null, unavailable: 'platform' } : c));
        }
        mockedApi.getRunModes.mockResolvedValue(view);
        render(<RunModeSettings />);
        const local = await card('Local');
        expect(within(local).getByText('Not offered on this operating system yet')).toBeInTheDocument();
        expect(within(local).queryByText(/kokoro/)).not.toBeInTheDocument();
    });

    it('links a capability to the setting that changes it', async () => {
        render(<RunModeSettings />);
        const local = await card('Local');
        const changes = within(local).getAllByRole('button', { name: 'Change' });
        expect(changes).toHaveLength(2);
        fireEvent.click(changes[1]);
        expect(useChatStore.getState().settingsSection).toBe('images');
    });

    it('offers no Change for a capability that is off on this PC', async () => {
        const view = runModesView('local', { local: GEMMA, cloud: DEEPSEEK });
        view.modes[0].capabilities = view.modes[0].capabilities.map((c) => (
            c.id === 'read_aloud' ? { ...c, model: null, display_name: null, unavailable: 'platform' } : c));
        mockedApi.getRunModes.mockResolvedValue(view);
        render(<RunModeSettings />);
        expect(within(await card('Local')).getAllByRole('button', { name: 'Change' })).toHaveLength(1);
    });

    it('offers Try again when the modes cannot be loaded', async () => {
        mockedApi.getRunModes.mockRejectedValueOnce(new Error('backend restarting'));
        render(<RunModeSettings />);
        expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't load the run modes: backend restarting");
        fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
        expect(await card('Local')).toBeInTheDocument();
    });

    it('reflects Fast and light (gaiacpp) capabilities without advertising Whisper or EmbeddingGemma', async () => {
        useActiveAgentStore.setState({ current: 'gaiacpp' });
        const view = runModesView('cloud', { local: GEMMA, cloud: DEEPSEEK });
        mockedApi.getRunModes.mockResolvedValue(view);

        render(<RunModeSettings />);
        const local = await card('Local');
        const cloud = await card('Cloud');
        for (const section of [local, cloud]) {
            expect(within(section).queryByText(/Whisper/i)).not.toBeInTheDocument();
            expect(within(section).queryByText(/EmbeddingGemma/i)).not.toBeInTheDocument();
            expect(within(section).getAllByText('Not available on Fast and light')).toHaveLength(1);
            expect(within(section).getByText('This PC · Word search in Fast and light chats (the search model serves Full-featured and the document library)')).toBeInTheDocument();
        }
    });
    it('offers image creation on Fast and light, which makes pictures too', async () => {
        useActiveAgentStore.setState({ current: 'gaiacpp' });
        const view = runModesView('cloud', { local: GEMMA, cloud: DEEPSEEK });
        mockedApi.getRunModes.mockResolvedValue(view);

        render(<RunModeSettings />);
        const cloud = await card('Cloud');
        const images = view.modes[1].capabilities.find((c) => c.id === 'images')!;
        const row = within(cloud).getByText('Creating images').closest('.run-mode-row') as HTMLElement;
        expect(row).toHaveTextContent(images.display_name as string);
        expect(row).not.toHaveTextContent('Not available on Fast and light');
        fireEvent.click(within(row).getByRole('button', { name: 'Change' }));
        expect(useChatStore.getState().settingsSection).toBe('images');
    });
    // #10120: the agent in use changes what this pane offers, so both run.
    it.each(['gaiapy', 'gaiacpp'] as const)(
        'marks what Fast and light cannot run, with %s in use',
        async (agent) => {
            useActiveAgentStore.setState({ current: agent });
            const view = runModesView('local', { local: GEMMA, cloud: DEEPSEEK });
            mockedApi.getRunModes.mockResolvedValue(view);
            render(<RunModeSettings />);
            const local = await card('Local');
            for (const capability of view.modes[0].capabilities) {
                const row = within(local)
                    .getByText(translate('en', `runMode.cap.${capability.id}`))
                    .closest('.run-mode-row') as HTMLElement;
                if (row.textContent?.includes('Not available on Fast and light')) {
                    expect(agent).toBe('gaiacpp');
                    expect(row).not.toHaveTextContent(capability.display_name as string);
                } else if (agent === 'gaiacpp' && capability.id === 'documents') {
                    // Fast and light searches by keyword, so it names no search model.
                    expect(row).toHaveTextContent('Word search');
                } else {
                    expect(row).toHaveTextContent(capability.display_name as string);
                }
            }
            if (agent === 'gaiacpp') {
                expect(within(local).queryAllByText('Not available on Fast and light').length).toBeGreaterThan(0);
            }
        },
    );
});
